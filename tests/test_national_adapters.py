import csv
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

from openpyxl import Workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from bulk_adapters import national


def xlsx(sheets):
    book = Workbook()
    book.remove(book.active)
    for title, rows in sheets.items():
        sheet = book.create_sheet(title)
        for row in rows:
            sheet.append(row)
    output = io.BytesIO()
    book.save(output)
    return output.getvalue()


class NationalSourceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.metadata = {
            "homepage_url": "https://example.org/foods",
            "download_url": "https://example.org/bulk",
        }

    def save(self, name, content):
        path = self.folder / name
        path.write_bytes(content)
        return path

    def test_ciqual_xml_keeps_repeated_measurements_and_flags_orphans(self):
        key = "ciqual_2025_xml"

        def xml(name, items):
            return self.save(name, ("<ROOT>" + "".join(items) + "</ROOT>").encode())

        food = "<FOOD><alim_code>001</alim_code><alim_nom_fr>Milk</alim_nom_fr></FOOD>"
        first = "<COMPO><alim_code>001</alim_code><const_code>328</const_code><teneur>45,1</teneur><label xml:lang='fr'>trace</label></COMPO>"
        second = first.replace("45,1", "45,2")
        inputs = {
            key: xml("compo", [first, second]),
            "ciqual-2025-alim": xml("foods", [food, food]),
        }
        for tag in ("alim_grp", "sources", "const"):
            inputs["ciqual-2025-" + tag] = xml(tag, ["<d><ref>1</ref></d>"])
        self.metadata["input_urls"] = {
            "ciqual-2025-alim": "https://example.org/master.xml"
        }
        rows = list(national.read(key, inputs, self.metadata))
        self.assertEqual([index["source_row"] for index, _ in rows], [1, 2])
        index, raw = rows[0]
        self.assertEqual(
            (index["source_id"], index["kcal"], index["record_url"]),
            ("001", 45.2, "https://example.org/master.xml"),
        )
        self.assertEqual(
            [row["teneur"] for row in raw["nutrient_observations"]], ["45,1", "45,2"]
        )
        self.assertEqual(raw["nutrient_observations"][0]["label"]["text"], "trace")
        self.assertEqual(
            self.metadata["source_metadata"]["dictionaries"]["const"], [{"ref": "1"}]
        )
        inputs[key] = xml("compo", [first.replace("001", "404")])
        with self.assertRaisesRegex(ValueError, "missing food"):
            list(national.read(key, inputs, self.metadata))

    def test_swiss_crosswalk_duplicate_food_and_source_fallback(self):
        key = "swiss_71_en"
        headers = ["ID", *national.SWISS_COLUMNS["en"]]
        first = [1, "Apple", "per 100g", 39, None, "<1", 0]
        second = [2, "Juice", "per 100ml", 42, 0, 10, 0]
        parts = [["Title"], [], headers]
        sheet = xlsx(
            {
                "Generic": [*parts, first],
                "Branded": [*parts, first, second],
                "References": [["Title"], [], ["ref"], [23]],
            }
        )
        inputs = {
            key: self.save("food.xls_raw", sheet),
            "swiss-food-api-crosswalk": self.save(
                "api.json", b'[{"foodid":1,"id":77}]'
            ),
        }
        rows = list(national.read(key, inputs, self.metadata))
        self.assertEqual([r[0]["source_id"] for r in rows], ["1", "1", "2"])
        self.assertEqual([r[0]["basis"] for r in rows], ["100g", "100g", "100mL"])
        self.assertTrue(rows[0][0]["record_url"].endswith("/77?lang=en"))
        self.assertEqual(rows[2][0]["record_url"], self.metadata["download_url"])
        self.assertIsNone(rows[0][0]["carbs_g"])
        self.assertEqual(rows[0][1]["cells"][5], "<1")
        self.assertEqual(
            self.metadata["source_metadata"]["dictionaries"]["References"], [[23]]
        )

    def test_german_components_and_nutrient_codes_follow_header_names(self):
        key = "german_bls_4_0"
        members = {
            "tab/BLS_Components_DE.xlsx": xlsx({"Codes": [["Code"], ["FAT"]]}),
            "tab/BLS_Daten_DE.xlsx": xlsx(
                {
                    "Data": [
                        [
                            "BLS Code",
                            "Lebensmittelbezeichnung",
                            "FAT [g/100g]",
                            "CHO [g/100g]",
                            "PROT625 [g/100g]",
                            "ENERCC [kcal/100g]",
                        ],
                        ["001", "Birne", 0.1, 10, 0.3, 60.2],
                    ]
                }
            ),
        }
        path = self.folder / "german.zip"
        with zipfile.ZipFile(path, "w") as archive:
            for name, data in members.items():
                archive.writestr(name, data)
        ((index, raw),) = national.read(key, {key: path}, self.metadata)
        self.assertEqual(
            (index["source_id"], index["kcal"], index["fat_g"], raw["excel_row"]),
            ("001", 60.2, 0.1, 2),
        )
        self.assertEqual(
            self.metadata["source_metadata"]["components_with_header"],
            [["Code"], ["FAT"]],
        )

    def test_canadian_measures_and_raw_missing_nutrient(self):
        key = "canadian_nutrient_file_2026"
        path = self.folder / "canada.zip"
        files = {
            "Food_Name": [["Food_Code", "Food_Description_EN"], ["022", "Rice"]],
            "Nutrient_Amount": [
                ["Food_Code", "Nutrient_Code", "Nutrient_Amount"],
                ["022", "208", "58"],
                ["022", "203", ""],
            ],
            "Measure_Weight_Conversion": [["Food_Code", "Measure_ID"], ["022", "1"]],
        }
        for name in (
            "Food_Source",
            "Measure_Name",
            "Measure_Type",
            "Nutrient_Name",
            "Nutrient_Source",
            "CNF_Food_Group",
        ):
            files[name] = [["code"], ["1"]]
        with zipfile.ZipFile(path, "w") as archive:
            for name, rows in files.items():
                stream = io.StringIO()
                csv.writer(stream).writerows(rows)
                archive.writestr("source/" + name + ".csv", stream.getvalue())
        ((index, raw),) = national.read(key, {key: path}, self.metadata)
        self.assertEqual(
            (index["source_id"], index["protein_g"], index["kcal"]), ("022", None, 58.0)
        )
        self.assertEqual(
            raw["measure_weight_conversion"], [{"Food_Code": "022", "Measure_ID": "1"}]
        )
        self.assertEqual(raw["nutrient_amount"][-1]["Nutrient_Amount"], "")

    def test_swedish_workbook_and_api_join(self):
        key = "swedish_food_agency_20260701_en"
        headers = list(national.SWEDISH_COLUMNS["en"])
        table = xlsx(
            {
                "Foods": [
                    ["Swedish food"],
                    ["per 100g"],
                    headers,
                    [12, "Oats", 70, 4, 8, 2],
                ]
            }
        )
        inputs = {
            key: self.save("table", table),
            key + "-api": self.save(
                "api", json.dumps({"livsmedel": [{"nummer": 12}]}).encode()
            ),
        }
        ((index, raw),) = national.read(key, inputs, self.metadata)
        self.assertEqual(raw["api_food"], {"nummer": 12})
        self.assertEqual(index["record_url"], national.SWEDISH_API + "/12?sprak=2")
        inputs[key + "-api"] = self.save("api", b'{"livsmedel":[]}')
        with self.assertRaisesRegex(ValueError, "Missing Swedish API"):
            list(national.read(key, inputs, self.metadata))
