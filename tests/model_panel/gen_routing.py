"""Regenerate fixtures/routing.json: the requests the LLM router sends for each labelled set.

Each adopter of the scope agent has a labelled set in routing/<app>.json: its starter prompts
(in-scope, as the set names), and cases the maker labelled with the route they want. This builds,
for every item no rule decides, the request `LLMRouter` sends the model, from the app's packed
blueprint (its routes as shipped) and rustic-ai's own classes, so the panel sends exactly what the
router does. An item a rule decides never reaches the router; it is kept with the rule's route.

Run it after `make pack` and `make blueprints`, when a set, an app's routes or the router change
(versions as the implementation and the apps' registry.yaml pin):

    uv run --no-project --python 3.13 --with rusticai-llm-agent==1.7.0 --with rusticai-router==0.1.0 \
        --with pyyaml python tests/model_panel/gen_routing.py
"""

import json
from pathlib import Path

import yaml

from rustic_ai.llm_agent.router import LLMRouter
from rustic_ai.router.agent import rule_matches
from rustic_ai.router.models import RouteInput, RouteOption, ScopeAgentProps, Turn

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


class _Loader(yaml.SafeLoader):
    """Reads rustic-app.yaml, leaving the packer's tags (!include, !code) as plain strings."""


_Loader.add_multi_constructor("!", lambda loader, suffix, node: None)


def starter_prompts(app: str) -> list[str]:
    manifest = yaml.load((ROOT / "apps" / app / "rustic-app.yaml").read_text(), Loader=_Loader)
    for section in manifest.values():
        if isinstance(section, dict) and section.get("starter_prompts"):
            return list(section["starter_prompts"])
    return []


def scope_props(blueprint: str, agent: str) -> ScopeAgentProps:
    spec = json.loads((ROOT / "build" / "blueprints" / f"{blueprint}.json").read_text())["spec"]
    [found] = [a for a in spec["agents"] if a["name"] == agent]
    return ScopeAgentProps.model_validate(found["properties"])


def main() -> None:
    router = LLMRouter(llm=None)  # type: ignore[arg-type]  # only builds requests
    sets = []
    for path in sorted((HERE / "routing").glob("*.json")):
        labelled = json.loads(path.read_text())
        props = scope_props(labelled["blueprint"], labelled["agent"])
        options = [RouteOption(name=r.name, description=r.description, examples=r.examples) for r in props.routes]
        items = [{"text": t, "expect": labelled["starter_prompts"], "starter": True}
                 for t in starter_prompts(labelled["app"])]
        items += labelled["cases"]
        out = []
        for item in items:
            rule = next((r.name for r in props.routes if any(rule_matches(x, item["text"], []) for x in r.rules)), None)
            entry = {"text": item["text"], "expect": item["expect"], "starter": item.get("starter", False)}
            if rule:
                entry["rule"] = rule
            else:
                history = [Turn(request=q, answer=a) for q, a in item.get("history", [])]
                request = router.prompt(RouteInput(text=item["text"], history=history, routes=options))
                entry["request"] = request.model_dump(mode="json", exclude_none=True)
            out.append(entry)
        sets.append({"app": labelled["app"], "default_route": props.default_route,
                     "min_confidence": props.min_confidence, "items": out})
    target = HERE / "fixtures" / "routing.json"
    target.write_text(json.dumps(sets, indent=1) + "\n")
    print(f"Wrote {target}")


if __name__ == "__main__":
    main()
