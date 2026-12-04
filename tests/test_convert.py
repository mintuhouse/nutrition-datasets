from pathlib import Path
import json
import tempfile
import unittest
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from convert import encode_row, install_standard, write_standard
from export_rows import INDEX_FIELDS


def index(ordinal):
    fields = dict.fromkeys(INDEX_FIELDS)
    fields.update(source_row=ordinal, barcode="001", source_id="same", record_url="https://example.org/1")
    return fields


class ConversionTests(unittest.TestCase):
    def test_duplicate_foods_cross_shard_and_same_source_versions(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            meta = {"dataset_id":"sample", "source_metadata":{}}
            raw = {"nutrients":[{"value": None}, {"value": 0}], "label":"sauce\tjar"}
            records = iter([(index(1), raw), (index(501), raw)])
            self.assertEqual(write_standard(folder, meta, records), 2)
            shards = meta["shards"]
            self.assertEqual([item["rows"] for item in shards], [1,1])
            self.assertEqual(json.loads((folder/shards[1]["path"]).read_bytes())["raw"], raw)
            with self.assertRaisesRegex(ValueError,"Source ordinals"):
                other = folder / "test"
                other.mkdir()
                write_standard(other, meta, iter([(index(3), raw), (index(3), raw)]))

    def test_no_source_link_or_replacing_foreign_directory(self):
        row = index(1)
        row["record_url"] = None
        with self.assertRaisesRegex(ValueError,"Missing original link"):
            encode_row("jsonl", row, {}, [])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            old, new = path/"old",path/"new"
            old.mkdir()
            new.mkdir()
            (old/"dataset.json").write_text('{"dataset_id":"other"}')
            with self.assertRaisesRegex(ValueError,"another dataset"):
                install_standard(new, old, "ours", True)
            self.assertTrue((old/"dataset.json").is_file())
