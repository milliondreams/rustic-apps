"""Tests for tools/store_agents.py, which lists each released app version's
agents for the store site's app pages."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import store_agents  # noqa: E402


def package(folder, app_id, version, spec):
    path = Path(folder) / f"{app_id}-{version}.rustic"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps({"id": app_id, "version": version}))
        archive.writestr("blueprint.json", json.dumps({"spec": spec}))


class StoreAgentsTest(unittest.TestCase):
    def test_names_from_the_launch_form_show_their_defaults(self):
        spec = {
            "configuration": {"member_name": "Analyst", "blank": " "},
            "agents": [
                {"name": "{{member_name}}", "description": " Answers first. "},
                {"name": "The Chair"},
                {"name": "{{blank}}"},
                {"name": "{{missing}} helper"},
            ],
        }
        self.assertEqual(
            store_agents.agents(spec),
            [{"name": "Analyst", "description": "Answers first."}, {"name": "The Chair"}],
        )

    def test_every_version_is_kept_apart(self):
        with tempfile.TemporaryDirectory() as folder:
            package(folder, "ai.example.app", "1.0.0", {"agents": [{"name": "Old"}]})
            package(folder, "ai.example.app", "2.0.0", {"agents": [{"name": "New"}]})
            out = Path(folder) / "app_agents.json"
            store_agents.main(folder, str(out))
            self.assertEqual(
                json.loads(out.read_text()),
                {"ai.example.app": {"1.0.0": [{"name": "Old"}], "2.0.0": [{"name": "New"}]}},
            )


if __name__ == "__main__":
    unittest.main()
