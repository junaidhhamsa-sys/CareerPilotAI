import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from careerpilot.verify import verify_sources


class VerifySourcesTests(unittest.TestCase):
    def test_verifies_automatic_feeds_and_records_manual_portals(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = root / "sources.json"
            config.write_text(json.dumps({"sources": [
                {"name": "board", "type": "greenhouse", "board": "board", "company": "Acme"},
                {"name": "broken", "type": "lever", "site": "broken", "company": "Broken"},
                {"name": "LinkedIn Jobs", "type": "manual",
                 "url": "https://www.linkedin.com/jobs/", "category": "portal"},
            ]}), encoding="utf-8")
            with patch("careerpilot.verify.fetch_source", side_effect=[[{"title": "x"}], ValueError("offline")]):
                result = verify_sources(config, root / "verification.json")
            self.assertEqual(result["summary"]["verified"], 1)
            self.assertEqual(result["summary"]["failed"], 1)
            self.assertEqual(result["summary"]["manual"], 1)
            by_name = {item["name"]: item for item in result["sources"]}
            self.assertEqual(by_name["board"]["status"], "verified")
            self.assertEqual(by_name["board"]["records"], 1)
            self.assertIn("offline", by_name["broken"]["reason"])
            self.assertEqual(by_name["LinkedIn Jobs"]["status"], "manual")
            self.assertTrue((root / "verification.json").is_file())

    def test_portal_without_public_feed_stays_manual(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = root / "sources.json"
            config.write_text(json.dumps({"sources": [
                {"name": "NaukriGulf", "type": "manual", "url": "https://www.naukrigulf.com/"},
            ]}), encoding="utf-8")
            result = verify_sources(config, root / "verification.json")
            self.assertEqual(result["sources"][0]["status"], "manual")
            self.assertEqual(result["sources"][0]["records"], 0)


if __name__ == "__main__":
    unittest.main()
