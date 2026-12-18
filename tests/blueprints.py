"""Resolved blueprints of the apps, for the route tests.

`make blueprints` writes them to build/blueprints/<app id>.json from the
packages in dist/ (`make pack`); the tests read them from there.
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BLUEPRINT_DIR = ROOT / "build" / "blueprints"


def blueprint_path(app_id):
    path = BLUEPRINT_DIR / f"{app_id}.json"
    if not path.exists():
        raise FileNotFoundError(f"{path} not found: run make pack blueprints first")
    return path


def load_blueprint(app_id):
    return json.loads(blueprint_path(app_id).read_text())


def all_blueprints():
    paths = sorted(BLUEPRINT_DIR.glob("*.json"))
    if not paths:
        raise FileNotFoundError(f"no blueprints in {BLUEPRINT_DIR}: run make pack blueprints first")
    return [json.loads(path.read_text()) for path in paths]


# What tools/blueprints.py writes beside the blueprints: each package's
# manifest.json and agents.json, by app id.
PACKAGE_DIR = ROOT / "build" / "packages"


def app_ids():
    ids = sorted(path.stem for path in BLUEPRINT_DIR.glob("*.json"))
    if not ids:
        raise FileNotFoundError(f"no blueprints in {BLUEPRINT_DIR}: run make pack blueprints first")
    return ids


def load_package_file(app_id, name):
    path = PACKAGE_DIR / app_id / name
    if not path.exists():
        raise FileNotFoundError(f"{path} not found: run make pack blueprints first")
    return json.loads(path.read_text())


def load_yaml(path):
    import yaml

    return yaml.safe_load(Path(path).read_text())


CHAT_REQUEST = "rustic_ai.core.guild.agent_ext.depends.llm.models.ChatCompletionRequest"
PROXY_FORWARD_ID = 999
"""The id the route tests give the user proxy's forward of a request."""


def route_decision(content, *, route, request_id, asker, topic=None, reply=None, source="router", confidence=1.0):
    """A Request Sorter's RouteDecision payload on a request whose last user message has `content`."""
    return {"route": route, "router_route": None, "confidence": confidence, "source": source, "reply": reply,
            "topic": topic, "asker": asker, "request_id": request_id,
            "request": {"messages": [{"role": "user", "content": content}]}, "request_format": CHAT_REQUEST}
