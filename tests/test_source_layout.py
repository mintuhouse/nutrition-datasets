import csv
import json
from pathlib import Path
import subprocess
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
SOURCES = ROOT / "sources"


class SourceFoldersTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with (ROOT / "docs/datasets.tsv").open(encoding="utf-8") as handle:
            cls.catalog = {
                r["dataset_id"]: r for r in csv.DictReader(handle, delimiter="\t")
            }
        cls.lock = json.loads(
            (SOURCES / "upstream.lock.json").read_text(encoding="utf-8")
        )

    def test_catalogue_and_source_directories_agree(self):
        folders = {p.parent.name for p in SOURCES.glob("*/source.json")}
        self.assertEqual(folders, set(self.catalog))
        for folder in sorted(folders):
            with self.subTest(folder=folder):
                source_dir = SOURCES / folder
                source = json.loads(
                    (source_dir / "source.json").read_text(encoding="utf-8")
                )
                self.assertEqual(source["dataset_id"], folder)
                self.assertEqual(
                    source["captured_release"], self.catalog[folder]["version"]
                )
                self.assertEqual(
                    source["captured_rows"], int(self.catalog[folder]["rows"])
                )
                artifacts = [
                    a for a in self.lock["files"] if folder in a["dataset_ids"]
                ]
                self.assertEqual(source["artifact_ids"], [a["id"] for a in artifacts])
                for script in ("download.py", "convert.py", "refresh.py"):
                    self.assertTrue((source_dir / script).is_file())
                    self.assertFalse((source_dir / script).is_symlink())
                self.assertEqual(source["raw_directory"], "raw/")
                self.assertTrue((source_dir / source["license_notice"]).is_file())
                for key in ("homepage_url", "original_url"):
                    if source[key] is not None:
                        self.assertTrue(source[key].startswith("https://"))
                        self.assertNotIn("chatgpt.com/library", source[key])

    def test_source_licences_match_the_rights_registry(self):
        rights = json.loads((SOURCES / "licenses.json").read_text(encoding="utf-8"))[
            "datasets"
        ]
        self.assertEqual(set(rights), set(self.catalog))
        subprocess.run(
            [sys.executable, str(SOURCES / "render_notices.py"), "--check"], check=True
        )

    def test_entry_points_are_runnable_from_another_directory(self):
        folder = SOURCES / "katori_india"
        for script in ("download.py", "convert.py", "refresh.py"):
            with self.subTest(script=script):
                result = subprocess.run(
                    [sys.executable, str(folder / script), "--help"],
                    cwd=ROOT.parent,
                    capture_output=True,
                    text=True,
                    check=True,
                )
                self.assertIn("usage", result.stdout.lower())
