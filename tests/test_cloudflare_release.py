import json
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from cloudflare_release import build, digest, publish, verify_stage
from bulk_adapters.common import observation
from convert import write_standard


class S3Error(Exception):
    def __init__(self, status):
        super().__init__(f"HTTP {status}")
        self.response = {"ResponseMetadata": {"HTTPStatusCode": status}}


class TestR2:
    def __init__(self):
        self.objects = {}
        self.puts = []
        self.fail_once = None
        self.simulate_race = False

    def head_object(self, Bucket, Key):
        if Key not in self.objects:
            raise S3Error(404)
        data, metadata = self.objects[Key]
        return {"ContentLength": len(data), "Metadata": metadata}

    def put_object(self, Key, Body, Metadata, IfNoneMatch, **kwargs):
        self.puts.append(Key)
        if IfNoneMatch != "*":
            raise AssertionError("publication must use immutable conditional writes")
        if self.fail_once == Key:
            self.fail_once = None
            raise S3Error(503)
        if Key in self.objects:
            raise S3Error(412)
        self.objects[Key] = (Body.read(), Metadata)
        if self.simulate_race:
            self.simulate_race = False
            raise S3Error(412)


class CloudflareReleaseTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.repo = self.work / "repo"
        sources = self.repo / "sources"
        self.selection = ["fixture-a", "fixture-b"]
        rights = {}
        for dataset in self.selection:
            folder = sources / dataset
            data = folder / "data"
            data.mkdir(parents=True)
            origin = f"https://example.org/{dataset}"
            descriptor = dict(dataset_id=dataset, title=dataset, captured_rows=1, captured_release="v1",
                              homepage_url=origin, original_url=origin)
            (folder / "source.json").write_text(json.dumps(descriptor))
            (folder / "LICENSE.md").write_text("Synthetic test record")
            rights[dataset] = dict(commercial_scope="source-data", starter=True,
                                   original_license="CC0", license_urls=["https://example.org/terms"],
                                   attribution="Synthetic test")
            metadata = dict(dataset_id=dataset, title=dataset, version="v1",
                            homepage_url=origin, download_url=origin, license="CC0",
                            description="Synthetic test", source_metadata={})
            write_standard(data, metadata, iter([observation(1, {"name": "Oats"}, origin, name="Oats")]))
        (sources / "licenses.json").write_text(json.dumps({"datasets": rights}))
        (sources / "upstream.lock.json").write_text('{"files":[]}')

    def stage(self, folder, *, sqlite=False):
        return build(
            self.repo, folder, "v1", "https://foods.example.org", self.selection, sqlite
        )

    def test_deterministic_public_download_and_index(self):
        a, b = self.work / "a", self.work / "b"
        ca = self.stage(a, sqlite=True)
        self.assertEqual(ca, self.stage(b, sqlite=True))
        verify_stage(a, b, ca)
        for entry in ca["objects"]:
            path = a / entry["key"].split("/")[-1]
            self.assertEqual(entry["sha256"], digest(path))
            self.assertEqual(entry["bytes"], path.stat().st_size)
            if path.suffix == ".zip":
                with zipfile.ZipFile(path) as z:
                    self.assertIn("LICENSE.md", z.namelist())
                    self.assertTrue(
                        json.loads(z.read("rights.json"))["original_license"]
                    )
            else:
                with sqlite3.connect(path) as connection:
                    ids = {
                        r[0]
                        for r in connection.execute("SELECT dataset_id FROM datasets")
                    }
                    credits = {
                        r[0]
                        for r in connection.execute(
                            "SELECT dataset_id FROM release_rights"
                        )
                    }
                    self.assertEqual(ids, set(self.selection))
                    self.assertEqual(credits, ids)
                    self.assertEqual(
                        connection.execute("SELECT count(*) FROM records").fetchone()[
                            0
                        ],
                        2,
                    )
        (a / "Nutrition.sqlite").write_text("private research archive")
        with self.assertRaisesRegex(ValueError, "Staged files differ"):
            verify_stage(a, b, ca)

    def test_rejects_ineligible_source_and_tampered_staged_bytes(self):
        with self.assertRaisesRegex(ValueError, "rights-reviewed"):
            build(
                self.repo,
                self.work / "bad",
                "v1",
                "https://foods.example.org",
                ["foodledger_india"],
            )
        canonical = self.work / "canonical"
        catalog = self.stage(canonical)
        stage = self.work / "stage"
        shutil.copytree(canonical, stage)
        path = stage / catalog["objects"][0]["key"].split("/")[-1]
        path.write_bytes(b"private material")
        with self.assertRaisesRegex(ValueError, "differs"):
            verify_stage(stage, canonical, catalog)

    def test_retry_after_partial_upload_and_concurrent_write(self):
        canonical = self.work / "canonical"
        catalog = self.stage(canonical)
        first, second = [item["key"] for item in catalog["objects"]]
        remote = TestR2()
        remote.simulate_race = True
        remote.fail_once = second
        with self.assertRaises(S3Error):
            publish(remote, "foods", canonical, catalog)
        self.assertEqual(set(remote.objects), {first})
        publish(remote, "foods", canonical, catalog)
        manifest_key = "releases/v1/catalog.json"
        self.assertEqual(remote.puts, [first, second, second, manifest_key])
        self.assertEqual(
            remote.objects[manifest_key][0], (canonical / "catalog.json").read_bytes()
        )
        publish(remote, "foods", canonical, catalog)
        self.assertEqual(len(remote.puts), 4)
        data, _ = remote.objects[manifest_key]
        remote.objects[manifest_key] = (data, {"sha256": "another catalogue"})
        with self.assertRaisesRegex(ValueError, "Immutable"):
            publish(remote, "foods", canonical, catalog)
        self.assertEqual(len(remote.puts), 4)
