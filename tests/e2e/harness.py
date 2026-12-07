"""Runs a Forge server the way Rustic Studio does, for the end-to-end test:
its HTTP API, a chat socket, and a static server for a local app store.

Nothing here talks to anything but 127.0.0.1, except the package index uv
installs agent environments from.
"""

from __future__ import annotations

import functools
import json
import os
import signal
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from websockets.sync.client import connect

USER_ID = "e2e-user"
USER_NAME = "e2e"
ORG_ID = "e2e-org"
ORG_NAME = "E2E Organization"
NODE_ID = "e2e-single-node"


def free_port() -> int:
    """A port that was free a moment ago. Another process may take it before
    the caller binds it, so a caller that can't bind port 0 itself retries
    (Forge.start does)."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _ps_table() -> dict[int, tuple[int, str]]:
    """Every process, as {pid: (parent pid, command line)}."""
    out = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,args="], capture_output=True, text=True, check=False).stdout
    table = {}
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            table[int(parts[0])] = (int(parts[1]), parts[2] if len(parts) > 2 else "")
    return table


def _pgrep(*args: str) -> set[int]:
    out = subprocess.run(["pgrep", *args], capture_output=True, text=True, check=False).stdout
    return {int(pid) for pid in out.split() if pid.isdigit()}


def process_tree(root: int, home: Path) -> set[int]:
    """The processes a Forge server started: its descendants, the members of
    its session (it is the leader of its own, and the supervisor puts each
    agent in a process group of its own, which killpg on the server's group
    misses), and any process whose command line names its FORGE_HOME (agent
    environments live there). Never this process or its ancestors."""
    table = _ps_table()
    found = {root}
    changed = True
    while changed:
        changed = False
        for pid, (ppid, _) in table.items():
            if ppid in found and pid not in found:
                found.add(pid)
                changed = True
    found |= _pgrep("-s", str(root))
    home_text = str(home)
    found |= {pid for pid, (_, args) in table.items() if home_text in args}
    ours = set()
    pid = os.getpid()
    while pid > 1 and pid not in ours:
        ours.add(pid)
        pid = table.get(pid, (1, ""))[0]
    return found - ours


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _signal_all(pids: set[int], sig: int) -> None:
    for pid in pids:
        try:
            os.kill(pid, sig)
        except (ProcessLookupError, PermissionError):
            pass


def wait_until(check: Callable[[], Any], timeout: float, what: str, interval: float = 0.5) -> Any:
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            result = check()
            if result:
                return result
        except Exception as error:  # noqa: BLE001 - retried until the deadline
            last_error = error
        time.sleep(interval)
    raise TimeoutError(f"timed out after {timeout:.0f}s waiting for {what}" + (f": {last_error}" if last_error else ""))


class _PortTaken(Exception):
    """The server exited because its port was taken."""


class HTTPError(AssertionError):
    def __init__(self, method: str, url: str, status: int, body: Any) -> None:
        super().__init__(f"{method} {url} returned {status}: {body}")
        self.status = status
        self.body = body


class StaticSite:
    """Serves a folder on 127.0.0.1, as GitHub Pages serves the store."""

    def __init__(self, folder: Path, port: int = 0) -> None:
        # Bound here, on port 0 unless one is given, so the port is known
        # (self.url) and held before the folder is written or served.
        handler = functools.partial(_QuietHandler, directory=str(folder))
        self._server = ThreadingHTTPServer(("127.0.0.1", port), handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self.port = self._server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/"

    def start(self) -> "StaticSite":
        self._thread.start()
        return self

    def stop(self) -> None:
        # shutdown() waits for serve_forever, so only once it has started.
        if self._thread.is_alive():
            self._server.shutdown()
        self._server.server_close()


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *_args) -> None:
        pass


class Forge:
    """A `forge server` process with Studio's flags and environment."""

    def __init__(
        self,
        binary: Path,
        home: Path,
        studio_conf: Path,
        implementations_dir: Path,
        forge_python: Path | None,
        log_path: Path,
        trust_mode: str,
    ) -> None:
        self.binary = binary
        self.home = home
        self.implementations_dir = implementations_dir
        self.trust_mode = trust_mode
        self.log_path = log_path
        self._use_port(free_port())
        # Studio's environment (getForgeEnvironment), with secrets and OAuth
        # tokens in memory instead of the keychain, and no default store: the
        # test adds its local one.
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("FORGE_") and key not in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY")
        }
        env.update(
            {
                "FORGE_HOME": str(home),
                "FORGE_AGENT_REGISTRY": str(studio_conf / "forge-agent-registry.yaml"),
                "FORGE_OAUTH_PROVIDERS_CONFIG": str(studio_conf / "oauth-providers.yaml"),
                # Studio's publishers; the test key is added to
                # FORGE_HOME/trusted-publishers.yaml, as a person would.
                "FORGE_TRUSTED_PUBLISHERS": str(studio_conf / "trusted-publishers.yaml"),
                "FORGE_DEFAULT_STORES": "",
                "FORGE_APP_STORE_ALLOW_LOCAL": "1",
                "FORGE_SECRET_STORE": "memory",
                "FORGE_OAUTH_TOKEN_STORE": "memory",
                "FORGE_OAUTH_CLIENT_STORE": "memory",
                "FORGE_LOCAL_USER_ID": USER_ID,
                "FORGE_LOCAL_USER_NAME": USER_NAME,
                "FORGE_LOCAL_ORGANIZATION_ID": ORG_ID,
                "FORGE_LOCAL_ORGANIZATION_NAME": ORG_NAME,
                "UV_NO_PROGRESS": "1",
                "PYTHONUNBUFFERED": "1",
            }
        )
        if forge_python is not None:
            # The Python half of the Forge being tested (rusticai-forge), from
            # the same checkout as the binary.
            env["FORGE_PYTHON_PKG"] = str(forge_python)
        self.env = env
        self.process: subprocess.Popen | None = None
        self._log = None

    def _use_port(self, port: int) -> None:
        self.port = port
        self.base = f"http://127.0.0.1:{self.port}"
        self.rustic = self.base + "/rustic"
        # Studio's arguments (rustic-ui src/electron-main.ts, getForgeServerArgs),
        # with a test folder of implementations. --client-attach-process-tree
        # runs the agents as children of the server, but the supervisor puts
        # each in a process group of its own, so stopping the server's group
        # does not stop them: stop() stops the whole tree.
        self.args = [
            str(self.binary),
            "server",
            "--forge-home", str(self.home),
            "--backend", "nats",
            "--listen", f"127.0.0.1:{self.port}",
            "--with-client",
            "--client-default-agent-transport", "supervisor-zmq",
            "--client-node-id", NODE_ID,
            "--client-metrics-addr", "127.0.0.1:0",
            "--client-attach-process-tree",
            "--manager-api-base-url", self.base,
            "--implementations-dir", str(self.implementations_dir),
            "--uv-python", "3.13",
            "--client-dependency-prewarm", "guild",
            "--state-store", "diskcache",
            # Studio reads the keychain; the test needs no secrets at all.
            "--secret-providers", "env",
            "--app-trust-mode", self.trust_mode,
        ]

    # -- process ---------------------------------------------------------

    def start(self, timeout: float = 60, attempts: int = 3) -> "Forge":
        """Starts the server. Forge takes its port as a number, not a bound
        socket, so another process can take the free port first; then the
        server exits at once and it is started again on another port."""
        for attempt in range(attempts):
            try:
                return self._start(timeout)
            except _PortTaken:
                self._reap()
                if attempt == attempts - 1:
                    raise RuntimeError(f"forge server could not bind a port; see {self.log_path}") from None
                self._use_port(free_port())
        return self

    def _start(self, timeout: float) -> "Forge":
        self.home.mkdir(parents=True, exist_ok=True)
        if self._log is None:
            self._log = open(self.log_path, "ab")
        log_start = self._log.tell()
        self.process = subprocess.Popen(
            self.args,
            env=self.env,
            cwd=str(self.home),
            stdout=self._log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        # run.sh stops the server's process group from this file if the test
        # itself is killed before it can.
        if os.environ.get("E2E_PIDFILE"):
            Path(os.environ["E2E_PIDFILE"]).write_text(str(self.process.pid))

        def exited() -> None:
            if self.process.poll() is None:
                return
            self._log.flush()
            with open(self.log_path, "rb") as log:
                log.seek(log_start)
                output = log.read().decode(errors="replace").lower()
            if "address already in use" in output:
                raise _PortTaken()
            raise RuntimeError(f"forge server exited with {self.process.returncode}; see {self.log_path}")

        def ready() -> bool:
            exited()
            status, nodes = self.request("GET", "/nodes", check=False, timeout=5)
            return status == 200 and NODE_ID in json.dumps(nodes)

        deadline = time.monotonic() + timeout
        while True:
            exited()  # a server that has exited fails at once, not at the deadline
            try:
                if ready():
                    return self
            except (_PortTaken, RuntimeError):
                raise
            except Exception:  # noqa: BLE001 - not listening yet
                pass
            if time.monotonic() > deadline:
                raise TimeoutError(f"timed out after {timeout:.0f}s waiting for Forge to start and its "
                                   f"in-process node to register; see {self.log_path}")
            time.sleep(0.5)

    def stop(self) -> None:
        """Stops the server and every process it started (agents, their uv
        launchers, NATS), then reaps the server. Nothing may outlive the test."""
        if self.process is None:
            return
        # Record the tree first: once the server exits, its agents are
        # reparented and no longer its descendants.
        tree = process_tree(self.process.pid, self.home)
        try:
            os.killpg(self.process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            self.process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            pass
        # Whatever the server did not stop itself, plus anything started
        # while it was stopping.
        tree = {pid for pid in tree | process_tree(self.process.pid, self.home) if _alive(pid)}
        _signal_all(tree, signal.SIGTERM)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and any(_alive(pid) for pid in tree):
            time.sleep(0.2)
        _signal_all({pid for pid in tree if _alive(pid)}, signal.SIGKILL)
        try:
            os.killpg(self.process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        self._reap()
        if self._log:
            self._log.close()
            self._log = None

    def _reap(self) -> None:
        """Waits for the server process, so it leaves no zombie."""
        if self.process is None:
            return
        try:
            self.process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.process = None

    def log_tail(self, lines: int = 80) -> str:
        try:
            return "\n".join(self.log_path.read_text(errors="replace").splitlines()[-lines:])
        except OSError:
            return ""

    # -- HTTP ------------------------------------------------------------

    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        params: dict | None = None,
        check: bool = True,
        timeout: float = 300,
    ) -> tuple[int, Any]:
        url = (path if path.startswith("http") else self.base + path)
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(url, data=data, method=method)
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                status, raw = response.status, response.read()
        except urllib.error.HTTPError as error:
            status, raw = error.code, error.read()
        try:
            parsed: Any = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            parsed = raw.decode(errors="replace")
        if check and status >= 400:
            raise HTTPError(method, url, status, parsed)
        return status, parsed

    def get(self, path: str, **kwargs) -> Any:
        return self.request("GET", path, **kwargs)[1]

    def post(self, path: str, body: Any = None, **kwargs) -> Any:
        return self.request("POST", path, body if body is not None else {}, **kwargs)[1]

    def put(self, path: str, body: Any, **kwargs) -> Any:
        return self.request("PUT", path, body, **kwargs)[1]

    def org(self, extra: dict | None = None) -> dict:
        return {"organization_id": ORG_ID, **(extra or {})}

    # -- launching -------------------------------------------------------

    def launch_body(self, guild_name: str, configuration: dict | None = None) -> dict:
        body = {
            "guild_id": f"e2e-{uuid.uuid4().hex[:12]}",
            "guild_name": guild_name,
            "user_id": USER_ID,
            "org_id": ORG_ID,
        }
        if configuration:
            body["configuration"] = configuration
        return body

    def preflight(self, blueprint_id: str, body: dict) -> dict:
        return self.post(f"/catalog/blueprints/{blueprint_id}/guilds/preflight", body)

    def launch(self, blueprint_id: str, body: dict, timeout: float = 600) -> str:
        """Launches as Studio does: preflight, prepare (install the agents'
        environments), then create the guild. Returns the guild id."""
        endpoint = f"/catalog/blueprints/{blueprint_id}/guilds"
        preflight = self.preflight(blueprint_id, body)
        assert preflight["ready"], f"preflight not ready: {json.dumps(preflight, indent=1)}"
        body = {**body, "preflight_id": preflight["id"], "fingerprint": preflight["fingerprint"]}
        preparation = self.post(endpoint + "/preparations", body)

        def prepared():
            nonlocal preparation
            if preparation["status"] in ("queued", "preparing"):
                preparation = self.get(f"/catalog/launch-preparations/{preparation['id']}")
                return False
            return True

        wait_until(prepared, timeout, "the launch preparation (agent environments)", interval=1)
        assert preparation["status"] == "ready", f"launch preparation failed: {json.dumps(preparation, indent=1)}"
        created = self.post(endpoint, {**body, "preparation_id": preparation["id"]})
        return created["id"]

    def wait_running(self, guild_id: str, timeout: float = 300) -> dict:
        def running():
            guild = self.get(f"/api/guilds/{guild_id}")
            if guild.get("status") in ("error", "failed", "stopped"):
                raise AssertionError(f"guild {guild_id} is {guild.get('status')}: {json.dumps(guild)[:2000]}")
            return guild if guild.get("status") == "running" else None

        return wait_until(running, timeout, f"guild {guild_id} to run", interval=1)

    def chat(self, guild_id: str) -> "Chat":
        ws_id = self.get(f"/rustic/guilds/{guild_id}/ws", params={"user": USER_NAME})["wsId"]
        return Chat(f"ws://127.0.0.1:{self.port}/rustic/ws/{ws_id}")


class Chat:
    """The chat sockets Studio opens for a guild: usercomms for messages,
    syscomms for health and participants."""

    def __init__(self, ws_base: str) -> None:
        self.messages: list[dict] = []
        self.system: list[dict] = []
        self._lock = threading.Lock()
        self._sys = connect(ws_base + "/syscomms", open_timeout=30, max_size=None)
        self._user = connect(ws_base + "/usercomms", open_timeout=30, max_size=None)
        self._closed = False
        threading.Thread(target=self._read, args=(self._user, self.messages), daemon=True).start()
        threading.Thread(target=self._read, args=(self._sys, self.system), daemon=True).start()

    def _read(self, conn, sink: list) -> None:
        while not self._closed:
            try:
                raw = conn.recv()
            except Exception:  # noqa: BLE001 - the socket closed
                return
            try:
                message = json.loads(raw)
            except (TypeError, json.JSONDecodeError):
                continue
            with self._lock:
                sink.append(message)

    def close(self) -> None:
        self._closed = True
        for conn in (self._user, self._sys):
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass

    def _send(self, conn, message: dict) -> None:
        conn.send(json.dumps(message))

    def wait_healthy(self, timeout: float = 180) -> None:
        def healthy():
            self._send(
                self._sys,
                {
                    "id": uuid.uuid4().hex,
                    "format": "healthcheck",
                    "data": {"dummy": 1},
                    "conversationId": "default",
                    "sender": {"id": USER_ID},
                    "topic": "guild_status_topic",
                },
            )
            time.sleep(1)
            with self._lock:
                return any(
                    m.get("format") == "healthReport" and (m.get("data") or {}).get("guild_health") == "ok"
                    for m in self.system
                )

        wait_until(healthy, timeout, "the guild's health report to say ok", interval=0)

    def participants(self) -> list[dict]:
        with self._lock:
            found = [m for m in self.system if m.get("format") == "participants"]
        data = found[-1].get("data") if found else None
        return data if isinstance(data, list) else []

    def wait_ready(self, timeout: float = 240) -> list[dict]:
        """Waits until the guild is healthy and the user's proxy, which opening
        the chat creates, has joined: messages sent before then are lost."""
        self.wait_healthy(timeout)
        return wait_until(
            lambda: [p for p in self.participants() if p.get("type") == "human"] and self.participants(),
            timeout,
            "the user's proxy to join the chat",
        )

    def send_text(self, text: str, recipients: list[dict] | None = None) -> None:
        message: dict = {
            "id": uuid.uuid4().hex,
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "conversationId": "default",
            "format": "chatCompletionRequest",
            "data": {
                "messages": [
                    {"role": "user", "name": USER_ID, "content": [{"type": "text", "text": text}]}
                ]
            },
        }
        if recipients:
            message["recipientList"] = recipients
        self._send(self._user, message)

    def send_form(self, data: dict, in_reply_to: str | None = None) -> None:
        # As Studio's form component (ui-components dynamicForm) sends it.
        self._send(
            self._user,
            {
                "id": uuid.uuid4().hex,
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "conversationId": "default",
                "format": "formResponse",
                "data": {"data": data, "inReplyTo": in_reply_to},
            },
        )

    def wait_for(self, predicate: Callable[[dict], bool], timeout: float, what: str) -> dict:
        def found():
            with self._lock:
                for message in self.messages:
                    if predicate(message):
                        return message
            return None

        try:
            return wait_until(found, timeout, what, interval=0.25)
        except TimeoutError as error:
            with self._lock:
                seen = [json.dumps(m)[:400] for m in self.messages[-15:]]
            raise TimeoutError(f"{error}\nlast messages on usercomms:\n" + "\n".join(seen)) from None

    def wait_for_text(self, needle: str, timeout: float = 180) -> dict:
        return self.wait_for(lambda m: needle in json.dumps(m), timeout, f"a chat message containing {needle!r}")
