import json
import tempfile
import unittest
from pathlib import Path

from careerpilot.sources import (
    AUTOMATIC_TYPES,
    apply_enabled_overrides,
    load_sources,
    source_mode,
    summarize_sources,
    validate_sources,
)


class SourceRegistryTests(unittest.TestCase):
    def test_load_sources_preserves_existing_entries_and_adds_metadata(self):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp) / "sources.json"
            config.write_text(json.dumps({
                "sources": [
                    {"name": "Old board", "type": "greenhouse", "board": "old", "company": "OldCo"},
                ]
            }), encoding="utf-8")
            sources = load_sources(config)
            self.assertEqual(sources[0]["name"], "Old board")
            self.assertEqual(sources[0]["board"], "old")
            self.assertEqual(source_mode(sources[0]), "automatic")
            self.assertTrue(sources[0]["enabled"])
            self.assertEqual(sources[0]["category"], "company")

    def test_manual_and_disabled_sources_are_recognized(self):
        sources = [
            {"name": "LinkedIn Jobs", "type": "manual", "url": "https://www.linkedin.com/jobs/",
             "category": "portal", "enabled": True},
            {"name": "Paused board", "type": "ashby", "org": "paused",
             "mode": "automatic", "enabled": False},
        ]
        self.assertEqual(source_mode(sources[0]), "manual")
        self.assertEqual(source_mode(sources[1]), "automatic")
        self.assertFalse(sources[1]["enabled"])

    def test_summarize_counts_configured_automatic_manual_and_enabled(self):
        sources = [
            {"name": "a", "type": "greenhouse", "board": "a", "enabled": True},
            {"name": "b", "type": "manual", "enabled": True, "category": "portal"},
            {"name": "c", "type": "lever", "site": "c", "enabled": False},
        ]
        summary = summarize_sources(sources)
        self.assertEqual(summary["total"], 3)
        self.assertEqual(summary["automatic"], 2)
        self.assertEqual(summary["manual"], 1)
        self.assertEqual(summary["enabled"], 2)
        self.assertEqual(summary["enabled_automatic"], 1)

    def test_enabled_overrides_do_not_mutate_config_sources(self):
        sources = [{"name": "a", "type": "greenhouse", "board": "a", "enabled": True}]
        updated = apply_enabled_overrides(sources, {"a": False})
        self.assertFalse(updated[0]["enabled"])
        self.assertTrue(sources[0]["enabled"])

    def test_validation_rejects_duplicate_names_and_feed_tokens(self):
        sources = [
            {"name": "same", "type": "greenhouse", "board": "one"},
            {"name": "same", "type": "greenhouse", "board": "two"},
            {"name": "another", "type": "greenhouse", "board": "one"},
        ]
        errors = validate_sources(sources)
        self.assertTrue(any("name" in error for error in errors))
        self.assertTrue(any("board" in error for error in errors))

    def test_all_supported_automatic_types_are_declared(self):
        for kind in ("greenhouse", "lever", "ashby", "workable", "recruitee",
                     "smartrecruiters", "rss", "teamtailor"):
            self.assertIn(kind, AUTOMATIC_TYPES)


if __name__ == "__main__":
    unittest.main()
