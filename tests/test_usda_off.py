import csv
import gzip
import hashlib
import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from bulk_adapters.usda_off import read


class PublisherBulkReaders(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "input"
        self.meta = {"download_url": "https://example.org/data"}

    def collect(self, key):
        return list(read(key, {key: self.path}, self.meta))

    def write_json(self, raw):
        with zipfile.ZipFile(self.path, "w") as z:
            z.writestr("release/food.json", json.dumps(raw, indent=2))

    def write_csv(self, entries):
        with zipfile.ZipFile(self.path, "w") as z:
            for name, rows in entries.items():
                with io.StringIO(newline="") as out:
                    csv.writer(out).writerows(rows)
                    z.writestr("release/" + name, out.getvalue())

    def test_world_retains_exact_header_and_rows(self):
        header = b"code\turl\tproduct_name\tenergy-kcal_100g\tproteins_100g\tcarbohydrates_100g\tfat_100g\textra\r\n"
        lines = [b"0007\t\tMilk\t0\t2.50\t\t4\tx\r\n", b"0007\thttps://example.org/item\t\t\t\t\t\ty"]
        self.path.write_bytes(gzip.compress(header + b"".join(lines)))
        observations = self.collect("off_world_tsv")
        self.assertEqual([raw for _, raw in observations], lines)
        i, j = (idx for idx, _ in observations)
        self.assertEqual((i["source_row"], i["barcode"], i["kcal"], i["protein_g"], i["carbs_g"]),
                         (1, "0007", 0.0, 2.5, None))
        self.assertEqual(i["record_url"], "https://world.openfoodfacts.org/product/0007")
        self.assertEqual((j["source_row"], j["source_id"], j["record_url"], j["basis"]), (2, "0007", "https://example.org/item", None))
        m = self.meta["source_metadata"]
        self.assertEqual(m["header_terminator"], "CRLF")
        self.assertEqual(m["sha256_decompressed"], hashlib.sha256(header + b"".join(lines)).hexdigest())
        self.assertEqual((m["columns"][-1], m["data_rows"]), ("extra", 2))

    def test_world_rejects_width_changes(self):
        self.path.write_bytes(gzip.compress(b"code\turl\tproduct_name\tenergy-kcal_100g\tproteins_100g\tcarbohydrates_100g\tfat_100g\nshort\n"))
        with self.assertRaisesRegex(ValueError, "row 1"):
            self.collect("off_world_tsv")

    def test_nested_multiline_json_empty_arrays_and_four_releases(self):
        n = lambda key, amount: {"nutrient": {"id": key}, "amount": amount}
        a = {"fdcId": 14, "description": "Soup", "dataType": "Branded", "foodNutrients":
             [n(2048, 31), n(1003, None), n(2047, 30), n(1008, 0), n(1004, 7), n(1005, 9)],
             "portions": [{"detail": [1, 2, None]}], "gtinUpc": "003001", "servingSizeUnit": "mL"}
        b = {"fdcId": 14, "dataType": "Survey (FNDDS)", "foodNutrients":
             [{"nutrient": {"number": "203", "unitName": "g"}, "amount": 2.5},
              {"nutrient": {"number": "208", "unitName": "kJ"}, "amount": 418}]}
        for key in ("usda_branded_json", "usda_sr_json", "usda_foundation_json", "usda_fndds_json"):
            with self.subTest(key=key):
                self.write_json({"Foods": [a, b]})
                (first, raw), (second, other) = self.collect(key)
                self.assertEqual((raw, other), (a, b))
                self.assertEqual((first["barcode"], first["basis"], first["kcal"], first["fat_g"]), ("003001", "per 100 mL", 0, 7))
                self.assertEqual((second["source_row"], second["source_id"], second["protein_g"], second["kcal"]), (2, "14", 2.5, None))
                self.assertEqual(self.meta["source_metadata"]["member"], "release/food.json")
                self.write_json({"Foods": []})
                self.assertEqual(self.collect(key), [])

    def test_unfamiliar_json_wrapper_and_missing_ids_raise(self):
        for raw in ({"metadata": {}, "Foods": []}, {"Foods": [], "OtherFoods": []}, {"Foods": [{"description": "orphan"}]}):
            with self.subTest(raw=raw):
                self.write_json(raw)
                with self.assertRaises(ValueError):
                    self.collect("usda_sr_json")

    def test_combined_csv_relations_reordered_headers_and_repeated_ids(self):
        files = {
            "food.csv": [["description", "data_type", "fdc_id"], ["Apples\r\nred", "branded_food", "42"],
                         ["Soup", "survey_fndds_food", "9"], ["Copy", "branded_food", "42"]],
            "branded_food.csv": [["gtin_upc", "serving_size_unit", "fdc_id"], ["000012", "mL", "42"],
                                 ["1234", "oz", "8"], ["000013", "g", "42"]],
            "food_nutrient.csv": [["amount", "fdc_id", "nutrient_id"], ["8", "42", "2047"], ["0", "42", "1003"],
                                  ["17.25", "9", "208"], ["6.5", "42", "1008"], ["8.0", "42", "1008"]],
            "other.csv": [["any"], ["separately retained in original ZIP"]]}
        self.write_csv(files)
        (i, a), (j, _), (k, c) = self.collect("usda_all_csv")
        self.assertEqual((i["source_id"], i["name"], i["kcal"], i["protein_g"], i["barcode"], i["basis"]),
                         ("42", "Apples\r\nred", 6.5, 0.0, "000012", "per 100 mL"))
        self.assertEqual((j["source_id"], j["basis"], j["kcal"]), ("9", "per 100 g", 17.25))
        self.assertEqual((k["source_row"], k["source_id"]), (3, "42"))
        self.assertEqual(a["food_nutrient.csv"], [[1, files["food_nutrient.csv"][1:3]], [4, files["food_nutrient.csv"][4:]]])
        self.assertEqual(a["branded_food.csv"], [[1, [files["branded_food.csv"][1]]], [3, [files["branded_food.csv"][3]]]])
        self.assertEqual(c["food_nutrient.csv"], a["food_nutrient.csv"])
        m = self.meta["source_metadata"]
        self.assertEqual(m["indexed_children"]["food_nutrient.csv"]["columns"], files["food_nutrient.csv"][0])
        self.assertIn("release/other.csv", m["files"])
        self.assertEqual(m["expected_food_classes"], {"branded_food": 2, "survey_fndds_food": 1})


if __name__ == "__main__":
    unittest.main()
