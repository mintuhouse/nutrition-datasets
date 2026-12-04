from contextlib import closing
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
import zipfile

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from export_rows import Sink, run as export
from load_sqlite import main as load
from unittest.mock import patch
from rebuild import rebuild


def save_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj))


class OriginalFiles(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.tmp = Path(self.temp.name)
        self.root = self.tmp / "catalog" / "sources"
        self.db = self.tmp / "index.sqlite"
        self.files = []

    def source(self, key, name, contents, *, declared=False, id_=None, captured=False):
        fid = id_ or key
        sha = hashlib.sha256(contents).hexdigest()
        url = f"https://publisher.example/{key}"
        item = {"id": fid, "filename": name, "dataset_ids": [key], "download_url": url, "origin_url": url,
                "source_version": "v1", "size_bytes": len(contents), "sha256": sha}
        self.files.append(item)
        folder = self.root / key
        save_json(folder / "source.json", {"dataset_id": key, "captured_release": "v1", "artifact_ids": [] if captured else [fid]})
        meta = {"original_artifacts": [item]} if declared else {}
        save_json(folder / "data/dataset.json", {"dataset_id": key, "title": key, "format": "jsonl", "row_count": 0,
                  "version": "v1", "homepage_url": url, "download_url": url, "license": "Publisher terms",
                  "description": "Original archive", "source_metadata": meta, "shards": []})
        save_json(self.root / "upstream.lock.json", {"schema_version": 1, "files": self.files})
        path = folder / "raw"
        if captured:
            path = path / "captures/v1"
        path = path / fid / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(contents)
        return path

    def originals(self):
        with closing(sqlite3.connect(self.db)) as db:
            return [(key, filename, url, sha, b"".join(v[0] for v in db.execute(
                "SELECT data FROM source_file_chunks WHERE dataset_id=? AND file_name=? ORDER BY chunk_no", (key, filename))))
                for key, filename, url, sha in db.execute("SELECT dataset_id,file_name,url,sha256 FROM source_files ORDER BY dataset_id,file_name")]

    def test_selected_lock_and_declared_archive_only_preserve_exact_bytes_and_roundtrip(self):
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as z:
            for i in range(34):
                z.writestr(f"nested/table{i}.csv", "id,name\n1,food\n")
        old = self.source("usda_all_csv", "FoodData Central.zip", archive.getvalue())
        wiki = self.source("wikifcd-archive-20261012", "original.xml.zst", b"binary\x00\xff" * 178000, declared=True)
        save_json(self.root / "licenses.json", {"datasets": {
            key: {"commercial_scope": "source-data"}
            for key in ("usda_all_csv", "wikifcd-archive-20261012")
        }})
        with patch("commercial_policy.ROOT", self.root.parent):
            load([str(self.db), "--sources", str(self.root.parent), "--include-originals", "--require-all"])
        result = self.originals()
        self.assertEqual([x[4] for x in result], [old.read_bytes(), wiki.read_bytes()])
        self.assertTrue(all(x[2].startswith("https://") and hashlib.sha256(x[4]).hexdigest() == x[3] for x in result))
        with zipfile.ZipFile(io.BytesIO(result[0][4])) as z:
            self.assertEqual(len(z.namelist()), 34)
        export_path = self.tmp / "project.zip"
        with closing(sqlite3.connect(self.db)) as db, zipfile.ZipFile(export_path, "w") as archive_zip:
            db.row_factory = sqlite3.Row
            export(db, None, Sink(archive=archive_zip))
        self.assertEqual(rebuild(export_path, self.db, replace=True, include_originals=True), 0)
        self.assertEqual(self.originals(), result)

    def test_absent_corrupt_or_unverifiable_file_preserves_previous_db(self):
        data = self.source("wiki", "source.bin", b"xx", declared=True)
        rebuild(self.root, self.db)
        before = self.db.read_bytes()
        self.assertEqual(self.originals(), [])
        data.write_bytes(b"zz")
        with self.assertRaisesRegex(ValueError, "verification"):
            rebuild(self.root, self.db, replace=True, include_originals=True)
        self.assertEqual(self.db.read_bytes(), before)
        data.unlink()
        with self.assertRaisesRegex(ValueError, "Missing original"):
            rebuild(self.root, self.db, replace=True, include_originals=True)
        self.assertEqual(self.db.read_bytes(), before)
        self.assertFalse(list(self.db.parent.glob("*.building")))

    def test_staged_candidate_and_authorized_captures_use_their_actual_releases(self):
        path = self.source("food", "upstream.tsv", b"v1", declared=True)
        src = self.root / "food/data/dataset.json"
        meta = json.loads(src.read_text())
        item = meta["source_metadata"]["original_artifacts"][0]
        item.update(size_bytes=2, sha256=hashlib.sha256(b"v2").hexdigest(), source_version="v2")
        meta["version"] = "v2"
        save_json(src, meta)
        staged = self.root / "food/raw/candidates/food/v2/dataset/food/upstream.tsv"
        staged.parent.mkdir(parents=True)
        staged.write_bytes(b"v2")
        self.source("private", "member.js", b"own", captured=True, declared=True)
        rebuild(self.root, self.db, include_originals=True)
        self.assertEqual([x[4] for x in self.originals()], [b"v2", b"own"])
        self.assertEqual(path.read_bytes(), b"v1")
        staged.unlink()
        detached = self.tmp / "detached-candidate/food/upstream.tsv"
        detached.parent.mkdir(parents=True)
        detached.write_bytes(b"v2")
        rebuild(self.root, self.db, replace=True, include_originals=True, originals_dir=detached.parent.parent)
        self.assertEqual([x[4] for x in self.originals()], [b"v2", b"own"])

    def test_no_private_paths_or_directory_traversal(self):
        self.source("source", "a.csv", b"x", declared=True)
        src = self.root / "source/data/dataset.json"
        meta = json.loads(src.read_text())
        item = meta["source_metadata"]["original_artifacts"][0]
        for field, value in (("filename", "../leak"), ("id", "../leak"), ("download_url", "/private/input")):
            with self.subTest(field=field):
                old = item[field]
                item[field] = value
                save_json(src, meta)
                with self.assertRaises(ValueError):
                    rebuild(self.root, self.db, include_originals=True)
                item[field] = old
        self.assertFalse(self.db.exists())


if __name__ == "__main__":
    unittest.main()
