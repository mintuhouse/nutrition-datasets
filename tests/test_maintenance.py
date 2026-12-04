import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from check_maintenance import inspect


class PublicationDecisionsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name)
        subprocess.run(["git", "init", "--quiet", str(self.repo)], check=True)
        self.write("sources/licenses.json", json.dumps({"datasets": {"sample": {"commercial_scope": "source-data"}}}))
        self.write("sources/sample/source.json", '{"dataset_id":"sample"}')
        self.write("sources/sample/LICENSE.md", "Test data terms")
        self.stage(".")

    def write(self, path, text):
        dst = self.repo / path
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(text, encoding="utf-8")

    def stage(self, path):
        subprocess.run(
            ["git", "-C", str(self.repo), "add", "--force", "--", path], check=True
        )

    def test_forced_add_of_generated_payloads_is_rejected(self):
        paths = (
            "sources/sample/raw/publisher.csv",
            "sources/sample/data/dataset.json",
            "sources/sample/data/rows/0000/1-2.tsv",
            "local/food.sqlite",
            "release/food.zip",
        )
        for path in paths:
            self.write(path, "synthetic data")
        self.assertEqual(inspect(self.repo), [])
        for path in paths:
            self.stage(path)
        errors = "\n".join(inspect(self.repo))
        for path in paths:
            self.assertIn(path, errors)

    def test_missing_descriptor_and_unregistered_or_misplaced_paths(self):
        for path in ("sources/new/refresh.py", "sources/sample/publisher.csv"):
            self.write(path, "synthetic data")
            self.stage(path)
        self.write("sources/licenses.json", json.dumps({"datasets": {"sample": {}, "missing": {}}}))
        self.stage("sources/licenses.json")
        errors = "\n".join(inspect(self.repo))
        self.assertIn("sources/new/refresh.py", errors)
        self.assertIn("sources/sample/publisher.csv", errors)
        self.assertIn("missing", errors)
