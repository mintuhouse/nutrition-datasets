"""Regression fixtures for published data with joins, sparse rows and revisions."""

import csv
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from bulk_adapters import iter_rows
from bulk_adapters.common import observation

URL = "https://publisher.example/releases/v1"


class PublisherReaders(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)
        self.meta = {"download_url": URL, "homepage_url": URL, "version": "v1"}

    def test_codejet_relations_and_repeated_barcode(self):
        file = self.dir / "pack.sqlite"
        with sqlite3.connect(file) as db:
            db.executescript("""
                CREATE TABLE foods(id INTEGER,barcode,name,brand,source,source_id,serving_size,
                                   serving_unit,serving_desc,n1008,n1003,n1005,n1004);
                CREATE TABLE meta(k,v);
                CREATE TABLE food_nutrients_extra(food_id,nutrient,per100);
                CREATE TABLE portions(food_id,description,grams);
                INSERT INTO foods VALUES(1,'001','Milk','a','off','001',null,null,null,40,2,3,4),
                                        (2,'001','Milk','a','off','001',null,null,null,42,3,4,5);
                INSERT INTO food_nutrients_extra VALUES(1,'Sodium',20),(1,'Sodium',21);
                INSERT INTO portions VALUES(2,'glass',200);
            """)
        pack = self.dir / "pack.zip"
        with zipfile.ZipFile(pack, "w") as z:
            z.write(file, "db/foods.sqlite")
        rows = list(iter_rows("codejet-us", {"codejet-us": pack}, self.meta))
        self.assertEqual(
            [(i["barcode"], i["kcal"]) for i, _ in rows], [("001", 40), ("001", 42)]
        )
        self.assertEqual(
            rows[0][1]["extra_nutrients"], [("Sodium", 20), ("Sodium", 21)]
        )
        self.assertEqual(rows[1][1]["portions"], [("glass", 200)])
        self.assertIn("n1008", self.meta["source_metadata"]["payload_columns"]["food"])

    def test_foodinfo_units_and_original_child_ordinals(self):
        pack = self.dir / "fi.zip"
        with zipfile.ZipFile(pack, "w") as z:
            z.writestr(
                "packed/foods.csv",
                "food_id,food_name,source_database\nx,Pear,UK\ny,Apple,USDA FoodData Central\n",
            )
            z.writestr(
                "packed/food_nutrients.csv",
                "food_id,nutrient_name,unit,amount_per_100g\ny,Energy,KCAL,0\nx,Protein,G,NA\nx,Energy,KJ,434\n",
            )
        rows = list(
            iter_rows(
                "foodinfo-harmonized-v1", {"foodinfo-harmonized-v1": pack}, self.meta
            )
        )
        self.assertEqual([r[0] for r in rows[0][1]["food_nutrients_csv"]], [2, 3])
        self.assertIsNone(rows[0][0]["kcal"])
        self.assertIsNone(rows[0][0]["protein_g"])
        self.assertEqual(rows[1][0]["kcal"], 0)
        self.assertTrue(rows[1][0]["record_url"].endswith("/y/nutrients"))

    def test_foodrepo_roundtrip_under_unknown_basis(self):
        record = {
            "data": {
                "id": "0007",
                "attributes": {
                    "name": "A",
                    "barcode": "000012",
                    "unit": "piece",
                    "nutrients": [
                        {"name": "Protein", "unit": "mg", "per-hundred": "15"}
                    ],
                    "images": [{"alt": "source"}],
                },
            }
        }
        food = self.dir / "foodrepo.json"
        food.write_text(json.dumps([record, record]))
        rows = list(iter_rows("foodrepo-2017", {"foodrepo-2017": food}, self.meta))
        self.assertEqual([r[0]["source_row"] for r in rows], [1, 2])
        self.assertEqual(rows[0][1], record)
        self.assertIsNone(rows[0][0]["basis"])
        self.assertIsNone(rows[0][0]["protein_g"])

    def test_nutrition5k_whole_dish_and_ingredient_basis(self):
        dish = self.dir / "dish.csv"
        dish.write_text("d1,50,30,1,7,4,i1,lentil,30,50,1,7,4\n")
        rows = list(
            iter_rows("nutrition5k-cafe2", {"nutrition5k-cafe2": dish}, self.meta)
        )
        self.assertEqual(rows[0][0]["basis"], "whole dish")
        self.assertEqual(rows[0][1]["ingredients"][0]["carbs_g"], "7")
        item = self.dir / "i.csv"
        with item.open("w", newline="") as f:
            csv.writer(f).writerows(
                [
                    ["id", "ingr", "cal/g", "protein(g)", "carb(g)", "fat(g)"],
                    ["1", "water", "0", "", "0", "0"],
                ]
            )
        row = next(
            iter_rows(
                "nutrition5k-ingredients", {"nutrition5k-ingredients": item}, self.meta
            )
        )[0]
        self.assertEqual(row["kcal"], 0)
        self.assertIsNone(row["protein_g"])
        self.assertEqual(row["basis"], "1 g")

    def test_index_keeps_leading_zeroes(self):
        index, raw = observation(1, {"barcode": "006"}, URL, 7, "F", "006", None, 0)
        self.assertEqual(index["source_id"], "7")
        self.assertEqual(index["barcode"], "006")
        self.assertIsNone(index["protein_g"])
        self.assertEqual(raw, {"barcode": "006"})
