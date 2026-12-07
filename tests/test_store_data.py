"""Checks that the store's own data (store/_data/) covers every app.

The store's pages describe each app's agents with store/_data/agents.yml and
its keys with store/_data/secrets.yml. A class or key missing from them
would leave a gap on the page, and a wrong optional flag would tell people
a key is required when it isn't (or the reverse), so these tests fail
instead. They read each app's registry.yaml, the source its packages are
built from.
"""

from pathlib import Path
import re
import unittest

import yaml

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "store" / "_data"
PLATFORM = ("rustic_ai.core.", "rustic_ai.forge.")


def load(name):
    return yaml.safe_load((DATA / name).read_text())


def registries():
    for path in sorted((ROOT / "apps").glob("*/registry.yaml")):
        yield path.parent.name, yaml.safe_load(path.read_text()).get("entries") or []


def app_ids():
    ids = {}
    for path in sorted((ROOT / "apps").glob("*/rustic-app.yaml")):
        # The manifest uses !code tags, so read its id line rather than parse it.
        match = re.search(r"^id:\s*(\S+)\s*$", path.read_text(), re.M)
        ids[match.group(1)] = path.parent.name
    return ids


class StoreDataTest(unittest.TestCase):
    def test_every_app_agent_is_described(self):
        agents = load("agents.yml")
        for app, entries in registries():
            for entry in entries:
                class_name = entry["class_name"]
                if class_name.startswith(PLATFORM):
                    continue
                with self.subTest(app=app, agent=class_name):
                    self.assertIn(class_name, agents, "add it to store/_data/agents.yml")
                    self.assertTrue(agents[class_name].get("does"), "give it a does: line")

    def test_agent_entries_are_complete(self):
        for class_name, about in load("agents.yml").items():
            with self.subTest(agent=class_name):
                self.assertLessEqual(set(about), {"does", "model"})
                self.assertIsInstance(about.get("does"), str)
                self.assertIsInstance(about.get("model", False), bool)

    def test_every_secret_is_described_with_its_optional_flag(self):
        secrets = load("secrets.yml")
        for app, entries in registries():
            for entry in entries:
                for secret in (entry.get("requirements") or {}).get("secrets") or []:
                    label = secret.get("label") or secret["key"]
                    with self.subTest(app=app, secret=label):
                        self.assertIn(label, secrets, "add it to store/_data/secrets.yml")
                        self.assertEqual(
                            secrets[label].get("optional", False),
                            bool(secret.get("optional", False)),
                            "its optional flag differs from the app's registry.yaml",
                        )

    def test_app_extras_name_real_apps(self):
        apps = load("apps.yml")["apps"]
        known = app_ids()
        featured = []
        for app_id, extra in apps.items():
            with self.subTest(app=app_id):
                self.assertIn(app_id, known)
                self.assertLessEqual(set(extra), {"featured", "how_it_works", "model_need"})
                steps = extra.get("how_it_works") or []
                if steps:
                    self.assertEqual(len(steps), 3, "how_it_works has three steps")
                for step in steps:
                    self.assertEqual(set(step), {"title", "text"})
                if "featured" in extra:
                    self.assertIsInstance(extra["featured"], int)
                    featured.append(extra["featured"])
        self.assertEqual(len(featured), len(set(featured)), "two apps share a featured position")

    def test_storefront_has_its_words(self):
        front = load("storefront.yml")
        self.assertTrue(front["studio_url"].startswith("https://"))
        for key in ("studio_line", "signing"):
            self.assertTrue(front[key], key)
        for key in ("eyebrow", "title", "text"):
            self.assertTrue(front["hero"][key])
        for section in ("points", "steps"):
            for item in front[section]:
                self.assertEqual(set(item), {"title", "text"})
        for page, keys in (("start", ("intro", "first_apps")), ("home", ("new_text",)), ("apps_page", ("intro",)), ("categories_page", ("intro",))):
            for key in keys:
                self.assertTrue(front[page][key], f"{page}.{key}")

    def test_every_app_category_is_described(self):
        # A category's tile and page lead with this line.
        # Apps store.yaml leaves unlisted have no page, so their category needn't.
        categories = load("storefront.yml")["categories"]
        unlisted = yaml.safe_load((ROOT / "store" / "store.yaml").read_text()).get("unlisted") or {}
        for path in sorted((ROOT / "apps").glob("*/rustic-app.yaml")):
            text = path.read_text()
            if re.search(r"^id:\s*(\S+)\s*$", text, re.M).group(1) in unlisted:
                continue
            match = re.search(r"^  category:\s*(.+?)\s*$", text, re.M)
            if not match:
                continue
            category = match.group(1).strip("\"'")
            with self.subTest(app=path.parent.name, category=category):
                self.assertTrue(categories.get(category), "add it to categories in store/_data/storefront.yml")


if __name__ == "__main__":
    unittest.main()
