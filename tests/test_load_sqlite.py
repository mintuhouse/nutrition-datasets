import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from bulk_adapters.common import observation
from convert import write_standard


class CompositeLoadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.sources = self.root / "sources"
        self.sources.mkdir()
        (self.sources / "upstream.lock.json").write_text(
            '{"schema_version":1,"files":[]}'
        )
        for key in ("first", "second", "pending"):
            folder = self.sources / key
            folder.mkdir()
            (folder / "source.json").write_text(json.dumps({"dataset_id": key, "captured_release": "2026-test"}))
        (self.sources / "licenses.json").write_text(json.dumps({"datasets": {
            key: {"commercial_scope": "source-data"} for key in ("first", "second", "pending")
        }}))
        self.converted("first", 2)
        self.converted("second", 1)
        self.output = self.root / "index.sqlite"

    def converted(self, key, count):
        folder = self.sources / key / "data"
        folder.mkdir()
        url = f"https://example.org/{key}"
        metadata = dict(
            dataset_id=key,
            title=key,
            homepage_url=url,
            download_url=url,
            version="2026-test",
            license="Original",
            description="Test",
            source_metadata={},
        )
        rows = (
            observation(n, {"n": n}, url, "same-id", "Pear", "001234")
            for n in range(1, count + 1)
        )
        write_standard(folder, metadata, rows, span=1)

    def run_cli(self, root, *args, check=True):
        return subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys; from pathlib import Path; "
                "sys.path.insert(0, sys.argv.pop(1)); "
                "import commercial_policy, load_sqlite; "
                "commercial_policy.ROOT = Path(sys.argv.pop(1)); load_sqlite.main()",
                str(SCRIPTS),
                str(self.root),
                str(self.output),
                "--sources",
                str(root),
                *args,
            ],
            text=True,
            capture_output=True,
            check=check,
        )

    def counts(self):
        with sqlite3.connect(self.output) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
            return db.execute("""SELECT dataset_id,group_concat(source_row),group_concat(barcode),min(record_url)
                FROM (SELECT * FROM records ORDER BY dataset_id,source_row) GROUP BY dataset_id ORDER BY dataset_id""").fetchall()

    def test_populated_sources_include_all_duplicates_and_report_omissions(self):
        result = self.run_cli(self.root)
        summary = json.loads(result.stdout.splitlines()[-1])
        self.assertEqual(
            (
                summary["sources_loaded"],
                summary["rows"],
                summary["unconverted_sources"],
            ),
            (2, 3, ["pending"]),
        )
        self.assertIn("pending", result.stderr)
        self.assertEqual(
            self.counts(),
            [
                ("first", "1,2", "001234,001234", "https://example.org/first"),
                ("second", "1", "001234", "https://example.org/second"),
            ],
        )

    def test_selective_load_and_require_all_preserve_existing_index_on_error(self):
        result = self.run_cli(self.sources, "--dataset", "first", "--require-all")
        self.assertEqual(
            json.loads(result.stdout.splitlines()[-1])["sources_loaded"], 1
        )
        before = self.output.read_bytes()
        for flags, message in (
            (["--require-all"], "pending"),
            (["--dataset", "pending"], "Convert"),
            (["--dataset", "unknown"], "Unknown"),
        ):
            result = self.run_cli(self.sources, "--replace", *flags, check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(message, result.stderr)
            self.assertEqual(self.output.read_bytes(), before)
        self.converted("pending", 0)
        result = self.run_cli(self.root, "--replace", "--require-all")
        self.assertEqual(
            json.loads(result.stdout.splitlines()[-1])["sources_loaded"], 3
        )
        self.assertEqual(len(self.counts()), 2)
