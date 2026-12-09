"""Regenerate fixtures/tools.json: the tool schemas the apps send to the model.

The schemas come from rustic-ai's own classes, built the way the apps build them
(`ToolSpec(...).chat_tool`), so the panel offers the model exactly what an app does.
Run it when the pinned packages change (versions as in the apps' registry.yaml):

    uv run --no-project --python 3.13 --with rusticai-core==1.5.4 \
        --with rusticai-playwright==1.5.1 --with rusticai-pandas-analyst==0.3.1 \
        python tests/model_panel/gen_tools.py
"""

import json
from pathlib import Path

from rustic_ai.core.guild.agent_ext.depends.llm.tools_manager import ToolSpec
from rustic_ai.pandas_analyst.react_toolset import DataAnalystReActToolset
from rustic_ai.playwright.agent import WebScrapingRequest


def dump(spec: ToolSpec) -> dict:
    return spec.chat_tool.model_dump(mode="json", exclude_none=True)


def main() -> None:
    tools = {
        # Rustic Assistant (rustic_ai.showcase.semantic_memory)
        "web_scrape": dump(
            ToolSpec(
                name="web_scrape",
                description="Fetch web pages requested by the user. Prefer text/markdown.",
                parameter_class=WebScrapingRequest,
            )
        ),
        # Data Desk (rustic_ai.pandas_analyst.react_toolset)
        "data_analyst": [dump(spec) for spec in DataAnalystReActToolset().get_toolspecs()],
    }
    out = Path(__file__).resolve().parent / "fixtures" / "tools.json"
    out.write_text(json.dumps(tools, indent=1) + "\n")
    print(f"Wrote {out}")


if __name__ == "__main__":
    main()
