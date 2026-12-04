import json
from pathlib import Path
import sys
import tempfile
import unittest
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import special_sources as sources


class SpecialSourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)

    def test_pagination_occurrence_order_and_raw_response_files(self):
        values = {
            i: {"fdcId": i, "dataType": "Experimental", "description": str(i)}
            for i in (9, 7, 8)
        }

        def api(url):
            query = parse_qs(urlsplit(url).query)
            if "pageNumber" in query:
                listed = [[9, 7], [7, 8], []][int(query["pageNumber"][0]) - 1]
            else:
                listed = list(reversed([int(v) for v in query["fdcIds"][0].split(",")]))
            return json.dumps([values[identifier] for identifier in listed]).encode()

        items, count = sources.experimental_capture(
            self.folder, api, page_size=2, batch_size=2
        )
        self.assertEqual(count, 4)
        self.assertEqual(
            [x["id"] for x in items[:3]], ["list-000001", "list-000002", "list-000003"]
        )
        primary = self.folder / sources.EXPERIMENTAL / "foods.jsonl"
        rows = list(
            sources.iter_rows(sources.EXPERIMENTAL, {sources.EXPERIMENTAL: primary}, {})
        )
        self.assertEqual([raw["fdcId"] for _, raw in rows], [9, 7, 7, 8])
        self.assertEqual(
            rows[1][0]["record_url"],
            "https://fdc.nal.usda.gov/fdc-app.html#/food-details/7/nutrients",
        )
        self.assertTrue(all("api_key" not in item["download_url"] for item in items))

    def test_incomplete_api_batch_leaves_no_visible_release(self):
        def api(url):
            return (
                b'[{"dataType":"Experimental","fdcId":17}]'
                if "/list?" in url
                else b"[]"
            )

        with self.assertRaisesRegex(ValueError, "does not match"):
            sources.capture(
                sources.EXPERIMENTAL, self.folder, "test", "CC0", client=api
            )
        self.assertFalse((self.folder / "captures" / "test").exists())

if __name__ == "__main__":
    unittest.main()
