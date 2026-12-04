import csv
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from import_snapshot import CSV_COLUMNS, iter_rows, prepare_metadata


class PublisherAdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.dataset = {
            "homepage_url": "https://example.org/source",
            "download_url": "https://example.org/foods.csv",
        }

    def write_csv(self, columns, rows):
        path = self.folder / "foods.csv"
        with path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(columns)
            writer.writerows(rows)
        return path

    def test_barcode_zeroes_missing_nutrients_and_duplicate_observations(self):
        columns = [*CSV_COLUMNS["packsense"], "label_text"]
        raw = ["001234500001", "Milk", "100ml", "55", "", "NaN", "0", "A\nB\tC"]
        file = self.write_csv(columns, [raw, raw])
        key = "packsense_india"
        result = list(iter_rows(key, {key: file}, self.dataset))
        self.assertEqual([index["source_row"] for index, _ in result], [1, 2])
        index, payload = result[0]
        self.assertEqual(index["barcode"], "001234500001")
        self.assertTrue(index["record_url"].endswith("/001234500001"))
        self.assertEqual(index["basis"], "100ml")
        self.assertEqual(
            (index["kcal"], index["protein_g"], index["carbs_g"], index["fat_g"]),
            (55, None, None, 0),
        )
        self.assertEqual(payload, dict(zip(columns, raw, strict=True)))
        self.assertEqual(result[1][1], payload)

    def test_published_columns_with_same_name_or_wrong_width_fail(self):
        key = "katori_india"
        columns = CSV_COLUMNS["katori"]
        for header, rows in [
            (columns + ("dish",), []),
            (columns, [["short"]]),
            ([], []),
        ]:
            with self.subTest(header=header):
                path = self.write_csv(header, rows)
                with self.assertRaises(ValueError):
                    list(iter_rows(key, {key: path}, self.dataset))

    def test_keetly_preserves_unparsed_label_when_values_are_unusable(self):
        key = "keetly_core_65"
        columns = CSV_COLUMNS["keetly"]
        label = {
            "serving_size": "2 tbsp",
            "protein": "2 g",
            "total_fat": "<1 g",
            "calories": 40,
        }
        file = self.write_csv(
            columns,
            [["00008", "Sauce", json.dumps(label), "https://example.org/photo"]],
        )
        index, raw = next(iter_rows(key, {key: file}, self.dataset))
        self.assertEqual(
            (index["protein_g"], index["fat_g"], index["basis"]),
            (2, None, "serving: 2 tbsp"),
        )
        self.assertEqual(json.loads(raw["Nutrition facts"]), label)

    def test_opennosh_refresh_keeps_new_pack_licence_and_record_rights(self):
        key = "opennosh_common_fruits_foods"
        pack = "opennosh-manifest-packs--common-fruits"
        foods_file, pack_file = self.folder / "foods.yaml", self.folder / "pack.yaml"
        foods_file.write_text(
            "- slug: fruit\n  name: Fruit\n  source_license: CC0\n  nutrients: {sugars_g: 2}\n"
        )
        pack_file.write_text("id: common-fruits\nlicense: CC0-1.0\n")
        files = {key: foods_file, pack: pack_file}
        repo = "https://raw.githubusercontent.com/vendor/project/newrev/packs/common-fruits/"
        base = {
            "origin_url": "https://github.com/vendor/project",
            "source_version": "newrev",
            "license": "CC0 with upstream exceptions",
            "sha256": "a" * 64,
        }
        items = [
            base
            | {
                "id": key,
                "filename": "foods.yaml",
                "download_url": repo + "foods/foods.yaml",
            },
            base
            | {"id": pack, "filename": "pack.yaml", "download_url": repo + "pack.yaml"},
        ]
        meta = prepare_metadata(key, files, self.dataset, items)
        self.assertEqual(meta["source_metadata"]["pack_manifest"]["license"], "CC0-1.0")
        self.assertEqual(meta["license"], base["license"])
        index, raw = next(iter_rows(key, files, meta))
        self.assertEqual(raw["source_license"], "CC0")
        self.assertIn("/blob/newrev/", index["record_url"])
        items[1]["source_version"] = "oldrev"
        with self.assertRaisesRegex(ValueError, "different release"):
            prepare_metadata(key, files, self.dataset, items)

    def test_duplicate_yaml_keys_are_not_silently_lost(self):
        key = "opennosh_common_fruits_foods"
        path = self.folder / "foods.yaml"
        path.write_text("- slug: fruit\n  name: first\n  name: second\n")
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            list(iter_rows(key, {key: path}, self.dataset))


if __name__ == "__main__":
    unittest.main()
