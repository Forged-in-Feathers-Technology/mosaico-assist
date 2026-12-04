#!/usr/bin/env python3
"""Checks mosaico-ideas.json and docs/ideas/README.md against the pinned schema, stdlib only.

The pinned schema is the one that `mosaico.py project package` validates with (jsonschema);
this test re-checks the rules that matter for the listing without that package: schema
const, required keys, enums, length limits, files that exist and are tracked, no upstream
title left over, and no relative Markdown link (the Ideas validator rejects a link to a file
that is not declared in the ZIP).
"""
import json
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LISTING = ROOT / "mosaico-ideas.json"
SCHEMA = ROOT / "third-party/esp-mosaico-utils/mosaico-tools/mosaico-ideas.schema.json"
README = ROOT / "docs/ideas/README.md"
ROOT_README = ROOT / "README.md"


def tracked(path):
    out = subprocess.run(["git", "-C", str(ROOT), "ls-files", "--error-unmatch", str(path)],
                         capture_output=True, text=True)
    return out.returncode == 0


class IdeasListing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = json.loads(LISTING.read_text(encoding="utf-8"))
        cls.schema = json.loads(SCHEMA.read_text(encoding="utf-8"))

    def test_schema_const_and_required_keys(self):
        self.assertEqual(self.doc["schema"], self.schema["properties"]["schema"]["const"])
        for key in self.schema["required"]:
            self.assertIn(key, self.doc)
        self.assertEqual(set(self.doc) - set(self.schema["properties"]), set())
        project = self.schema["properties"]["project"]
        for key in project["required"]:
            self.assertIn(key, self.doc["project"])
        self.assertEqual(set(self.doc["project"]) - set(project["properties"]), set())

    def test_title_and_enums(self):
        project = self.doc["project"]
        props = self.schema["properties"]["project"]["properties"]
        self.assertEqual(project["title"], "mosaico-assist")
        self.assertLessEqual(len(project["title"]), props["title"]["maxLength"])
        cats = props["categories"]
        self.assertTrue(cats["minItems"] <= len(project["categories"]) <= cats["maxItems"])
        self.assertEqual(len(set(project["categories"])), len(project["categories"]))
        for c in project["categories"]:
            self.assertIn(c, cats["items"]["enum"])
        boards = props["boards"]
        for b in project.get("boards", []):
            self.assertIn(b, boards["items"]["enum"])
        self.assertLessEqual(len(project.get("boards", [])), boards["maxItems"])
        tags = props["tags"]
        self.assertLessEqual(len(project.get("tags", [])), tags["maxItems"])
        for t in project.get("tags", []):
            self.assertTrue(1 <= len(t) <= tags["items"]["maxLength"])
        self.assertLessEqual(len(project.get("license", "")), props["license"]["maxLength"])

    def test_no_upstream_title_anywhere(self):
        text = LISTING.read_text(encoding="utf-8") + README.read_text(encoding="utf-8")
        self.assertNotIn("ESP-MOSAICO-CLAW", text)

    def test_website_readme_is_ours_and_tracked(self):
        self.assertEqual(self.doc["website"]["readme"], "docs/ideas/README.md")
        self.assertTrue(README.is_file())
        self.assertTrue(tracked(README), "docs/ideas/README.md is not tracked")

    def test_presentations_fit_and_fonts_exist(self):
        device = self.doc["device"]
        self.assertEqual(device["default_locale"], "en")
        self.assertEqual(set(device["presentations"]), {"en", "zh-CN"})
        generate = self.schema["properties"]["device"]["properties"]["presentations"][
            "properties"]["en"]["oneOf"][0]["properties"]
        for locale, p in device["presentations"].items():
            self.assertEqual(set(p) - set(generate), set(), locale)
            self.assertTrue(1 <= len(p["name"]) <= generate["name"]["maxLength"], locale)
            self.assertLessEqual(len(p["description"]), generate["description"]["maxLength"], locale)
            font = ROOT / p["font"]
            self.assertTrue(font.is_file(), "%s font missing: %s" % (locale, p["font"]))
            self.assertTrue(tracked(font), "%s font not tracked" % locale)

    def test_english_text_matches_readme_claims(self):
        desc = self.doc["device"]["presentations"]["en"]["description"]
        readme = README.read_text(encoding="utf-8")
        top = ROOT_README.read_text(encoding="utf-8")
        for needle in ("replaces Mosaico Claw", "Vibe Mode"):
            self.assertIn(needle, desc)
            self.assertIn(needle, readme)
            self.assertIn(needle, top)
        for needle in ("push-to-talk", "Home Assistant"):
            self.assertIn(needle.lower(), readme.lower())
        self.assertIn("no wake word", readme)
        self.assertIn("no microphone audio is sent anywhere", readme)

    def test_zh_cn_is_marked_machine_assisted(self):
        self.assertIn("machine-assisted", README.read_text(encoding="utf-8").lower())

    def test_readme_has_no_relative_links(self):
        text = README.read_text(encoding="utf-8")
        for target in re.findall(r"\]\(([^)\s]+)", text):
            self.assertRegex(target, r"^(https?://|#)", "relative link in Ideas README: " + target)
        self.assertNotRegex(text, r"<(img|a|source|video)\b")
        self.assertFalse(text.startswith("﻿"))
        self.assertTrue(0 < len(text) <= 100000)


if __name__ == "__main__":
    unittest.main()
