import contextlib
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import refresh


class RefreshTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.lock = self.root / "lock.json"
        self.original = b"rice,1\nrice,1\n"
        self.raw = self.root / "new.csv"
        self.raw.write_bytes(self.original)
        self.item = {
            "id": "fixture", "filename": "foods.csv", "dataset_ids": ["example"],
            "source_version": "v1", "license": "CC BY 4.0",
            "origin_url": "https://example.org/data", "download_url": "https://example.org/v1.csv",
            "format": "csv", "sha256": hashlib.sha256(self.original).hexdigest(),
            "size_bytes": len(self.original), "access": "https",
        }
        self.record_lock([self.item])

    def record_lock(self, files):
        self.lock.write_text(json.dumps({
            "schema_version": 1, "files": files,
            "without_public_file": [{"dataset_id": "manual_only", "reason": "Requires an authorized local export"}],
        }))

    def command(self, action, *extra):
        args = refresh.parser().parse_args([
            "example", action, "--lock", str(self.lock), "--dest", str(self.root / "cache"),
            "--local-file", str(self.raw), *extra,
        ])
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            refresh.run(args)
        return json.loads(stdout.getvalue())

    def test_pinned_verification_and_nonmutating_comparison(self):
        self.assertEqual(self.command("verify")["status"], "verified")
        self.assertEqual(self.command("check")["status"], "unchanged")
        self.raw.write_bytes(b"different")
        self.assertEqual(self.command("check", "--url", "https://example.org/v2.csv")["status"], "changed")
        with self.assertRaisesRegex(ValueError, "differs"):
            self.command("verify")
        self.assertFalse((self.root / "cache").exists())

    def test_stage_preserves_raw_rows_urls_and_both_licenses_and_retries(self):
        old_lock = self.lock.read_bytes()
        self.raw.write_bytes(b"rice,2\nrice,2\n")
        flags = ["--url", "https://example.org/v2.csv", "--release", "v2", "--license", "CC0-1.0",
                 "--license-url", "https://example.org/v2/terms"]
        manifest_path = Path(self.command("stage", *flags)["manifest"])
        manifest = json.loads(manifest_path.read_text())
        entry = manifest["artifacts"][0]
        self.assertEqual(entry["previous"], self.item)
        self.assertEqual(entry["proposed"]["license"], "CC0-1.0")
        self.assertEqual(entry["proposed"]["download_url"], "https://example.org/v2.csv")
        self.assertEqual(entry["proposed"]["license_url"], "https://example.org/v2/terms")
        self.assertEqual(entry["proposed"]["sha256"], hashlib.sha256(self.raw.read_bytes()).hexdigest())
        raw_copy = manifest_path.parent / "fixture" / "foods.csv"
        self.assertEqual(raw_copy.read_bytes(), self.raw.read_bytes())
        self.assertEqual(self.command("stage", *flags)["manifest"], str(manifest_path))
        self.raw.write_bytes(b"disputed")
        with self.assertRaisesRegex(ValueError, "differs"):
            self.command("stage", *flags)
        self.assertEqual(raw_copy.read_bytes(), b"rice,2\nrice,2\n")
        self.assertEqual(self.lock.read_bytes(), old_lock)
        self.assertEqual(list(manifest_path.parent.parent.glob(".work-*")), [])

    def test_missing_access_and_ambiguous_overrides(self):
        other = {**self.item, "id": "fixture2"}
        self.record_lock([self.item, other])
        with self.assertRaisesRegex(ValueError, "Select one"):
            self.command("check")
        self.assertEqual(self.command("check", "--artifact", "fixture2")["id"], "fixture2")
        with self.assertRaisesRegex(ValueError, "authorized local export"):
            refresh.choose(self.lock, "manual_only", None)
        with self.assertRaisesRegex(ValueError, "Unknown artifact"):
            refresh.choose(self.lock, "example", "bad")
        with self.assertRaisesRegex(ValueError, "--release"):
            self.command("stage", "--artifact", "fixture", "--release", "../../escape", "--license", "CC0")
        with self.assertRaisesRegex(ValueError, "--license"):
            self.command("stage", "--artifact", "fixture", "--release", "v2")

    def test_network_failure_rejects_entire_multi_artifact_candidate(self):
        other = {**self.item, "id": "second", "download_url": "https://example.org/2.csv"}
        args = refresh.parser().parse_args(["example", "stage", "--release", "v2", "--license", "CC0",
                                            "--dest", str(self.root / "cache")])

        class Response(io.BytesIO):
            def getcode(self):
                return 200

        class Opener:
            def open(self, request, timeout):
                if request.full_url.endswith("/2.csv"):
                    raise OSError("connection interrupted")
                return Response(b"row\nrow\n")

        with self.assertRaisesRegex(OSError, "interrupted"):
            refresh.stage([self.item, other], args, Opener())
        self.assertEqual(list((args.dest / "candidates" / "example" / "v2").iterdir()), [])

    def test_multi_file_revision_preserves_separate_files_even_with_identical_bytes(self):
        other = {**self.item, "id": "second", "license": "DbCL"}
        self.record_lock([self.item, other])
        args = refresh.parser().parse_args([
            "example", "stage", "--lock", str(self.lock), "--dest", str(self.root / "cache"),
            "--release", "v2", "--keep-license",
            "--artifact-url", "fixture=https://example.org/v2-a",
            "--artifact-url", "second=https://example.org/v2-b",
            "--artifact-file", f"fixture={self.raw}", "--artifact-file", f"second={self.raw}",
        ])
        files = refresh.choose(self.lock, "example", None)
        p = refresh.stage(files, args)
        artifacts = json.loads(p.read_text())["artifacts"]
        self.assertEqual([a["proposed"]["license"] for a in artifacts], ["CC BY 4.0", "DbCL"])
        self.assertEqual([a["proposed"]["download_url"] for a in artifacts],
                         ["https://example.org/v2-a", "https://example.org/v2-b"])
        for folder in ["fixture", "second"]:
            self.assertEqual((p.parent / folder / "foods.csv").read_bytes(), self.original)

    def test_credentialed_url_rejected(self):
        for url in ["http://example.org/a", "https://me:password@example.org/a", "https://example.org/a?api_key=key"]:
            with self.subTest(url=url), self.assertRaises(ValueError):
                self.command("check", "--url", url)


if __name__ == "__main__":
    unittest.main()
