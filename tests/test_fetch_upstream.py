import hashlib
import io
from pathlib import Path
import tempfile
import unittest
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import fetch_upstream as fetch


class Response(io.BytesIO):
    def getcode(self):
        return 200


class FixtureOpener:
    def __init__(self, data):
        self.data = data
        self.opens = 0

    def open(self, request, timeout):
        self.opens += 1
        return Response(self.data)


class UpstreamTests(unittest.TestCase):
    def test_verified_download_and_changed_upstream_preserves_local_file(self):
        good = b"name,kcal\nrice,125\n"
        item = dict(id="example", filename="foods.csv", download_url="https://example.org/foods.csv",
                    sha256=hashlib.sha256(good).hexdigest(), size_bytes=len(good), access="https")
        with tempfile.TemporaryDirectory() as work:
            directory = Path(work)
            src = FixtureOpener(good)
            output, status = fetch.fetch_file(item, directory, opener=src)
            self.assertEqual(status, "downloaded")
            self.assertEqual(output.read_bytes(), good)
            self.assertEqual(fetch.fetch_file(item, directory, verify_only=True, opener=src)[1], "verified")
            self.assertEqual(src.opens, 1)
            output.write_bytes(b"previous user copy")
            with self.assertRaisesRegex(ValueError, "changed"):
                fetch.fetch_file(item, directory, opener=FixtureOpener(good.replace(b"125", b"200")))
            self.assertEqual(output.read_bytes(), b"previous user copy")
            self.assertEqual(list(output.parent.glob(".download-*")), [])

    def test_distinct_published_files_with_identical_bytes(self):
        files = fetch.load_lock(fetch.DEFAULT_LOCK)
        a, b = files["mendeley_india_packaged_1"], files["mendeley_india_packaged_2"]
        self.assertNotEqual(a["download_url"], b["download_url"])
        self.assertNotEqual(a["id"], b["id"])
        self.assertEqual(a["sha256"], b["sha256"])
        self.assertEqual(a["size_bytes"], b["size_bytes"])


if __name__ == "__main__":
    unittest.main()
