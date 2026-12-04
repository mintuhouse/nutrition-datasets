#!/usr/bin/env python3
"""Fetch, verify, compare or stage one publisher's dataset release without changing tracked files."""

import argparse
from contextlib import nullcontext
import hashlib
from http.client import HTTPException
import json
from pathlib import Path
import re
import sys
import tempfile
from urllib.parse import parse_qsl, urlsplit
from urllib.request import Request, build_opener

from fetch_upstream import (
    DEFAULT_LOCK,
    READ_SIZE,
    HttpsRedirect,
    fetch_file,
    is_https,
    load_lock,
    stream_verified_length,
    verify_file,
)


def release_url(value):
    if not is_https(value) or urlsplit(value).fragment:
        raise ValueError("Supply a public HTTPS source URL without a fragment or credentials")
    for key, _ in parse_qsl(urlsplit(value).query):
        if key.lower() in {"api_key", "apikey", "token", "access_token", "signature", "x-amz-signature"}:
            raise ValueError("Use a public source URL without credentials or signed download parameters")
    return value


def choose(lock_path, dataset, artifact):
    entries = load_lock(lock_path)
    files = [item for item in entries.values() if dataset in item["dataset_ids"]]
    if not files:
        manifest = json.loads(lock_path.read_text(encoding="utf-8"))
        unavailable = {item["dataset_id"]: item["reason"] for item in manifest["without_public_file"]}
        if dataset in unavailable:
            raise ValueError(f"{dataset}: {unavailable[dataset]}")
        raise ValueError(f"Unknown dataset ID: {dataset}")
    if artifact:
        files = [item for item in files if item["id"] == artifact]
        if not files:
            raise ValueError(f"Unknown artifact {artifact!r} for dataset {dataset!r}")
    return files


def current_ranges(opener, item):
    # A rolling source may have changed length since the pinned release.
    url = item["download_url"]
    if item.get("range_query"):
        url += ("&" if "?" in url else "?") + "nutrition_probe=0"
    req = Request(url, headers={"Range": "bytes=0-0", "Accept-Encoding": "identity"})
    with opener.open(req, timeout=120) as response:
        header = response.headers.get("Content-Range", "")
        match = re.fullmatch(r"bytes 0-0/([1-9][0-9]*)", header)
        if response.getcode() != 206 or not match or len(response.read(2)) != 1:
            raise ValueError("Publisher did not confirm the current file size for ranged transfer")
        item["size_bytes"] = int(match[1])
        if response.headers.get("ETag"):
            item["etag"] = response.headers["ETag"]


def publisher_bytes(item, local, opener):
    if local:
        with local.open("rb") as src:
            yield from iter(lambda: src.read(READ_SIZE), b"")
        return
    if item["access"] != "https":
        raise ValueError(f"Supply the publisher export with --local-file for {item['id']}")
    if item.get("transfer") == "ranges":
        current_ranges(opener, item)
    yield from stream_verified_length(opener, item)


def measure(item, local, output, opener):
    digest = hashlib.sha256()
    size = 0
    with output.open("xb") if output else nullcontext() as sink:
        for block in publisher_bytes(item, local, opener):
            size += len(block)
            digest.update(block)
            if sink:
                sink.write(block)
    if item.get("transfer") == "ranges" and not local and size != item["size_bytes"]:
        raise ValueError(f"Incomplete ranged transfer for {item['id']}")
    return size, digest.hexdigest()


def artifact_overrides(values, selected, convert):
    result = {}
    for value in values:
        key, separator, raw = value.partition("=")
        if not separator or not raw or key not in selected or key in result:
            raise ValueError(f"Expected a distinct selected ARTIFACT=VALUE, received {value!r}")
        result[key] = convert(raw)
    return result


def observe(files, args, directory=None, opener=None):
    artifacts = []
    opener = opener or build_opener(HttpsRedirect())
    selected = {item["id"] for item in files}
    urls = artifact_overrides(args.artifact_url, selected, release_url)
    locals_by_id = artifact_overrides(args.artifact_file, selected, Path)
    if (urls and args.url) or (locals_by_id and args.local_file):
        raise ValueError("Choose either one input override or the per-artifact form")
    for original in files:
        local = locals_by_id.get(original["id"], args.local_file)
        proposed = original.copy()
        proposed.pop("etag", None)
        if args.url:
            proposed["download_url"] = release_url(args.url)
        if original["id"] in urls:
            proposed["download_url"] = urls[original["id"]]
        if args.origin_url:
            proposed["origin_url"] = release_url(args.origin_url)
        path = None
        if directory:
            folder = directory / original["id"]
            folder.mkdir()
            path = folder / original["filename"]
        size, digest = measure(proposed, local, path, opener)
        proposed.update(sha256=digest, size_bytes=size)
        if args.release:
            proposed["source_version"] = args.release
        if args.license:
            proposed["license"] = args.license
        if args.license_url:
            proposed["license_url"] = release_url(args.license_url)
        artifacts.append({
            "id": original["id"],
            "status": "unchanged" if size == original["size_bytes"] and digest == original["sha256"] else "changed",
            "previous": original,
            "proposed": proposed,
        })
    return artifacts


def existing_candidate_matches(directory, manifest):
    if not (directory / "candidate.json").is_file():
        return False
    if json.loads((directory / "candidate.json").read_text(encoding="utf-8")) != manifest:
        return False
    for entry in manifest["artifacts"]:
        item = entry["proposed"]
        path = directory / item["id"] / item["filename"]
        if not path.is_file() or not verify_file(path, item):
            return False
    return True


def stage(files, args, opener=None):
    if not args.release or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,119}", args.release):
        raise ValueError("Use --release with a publisher version or date, such as 2026-11-29")
    if not args.keep_license and not (args.license and args.license.strip()):
        raise ValueError("Use --license or --keep-license to confirm the publisher terms for this release")
    # Even partial multi-file reviews have their own path and declare exactly which artifacts they cover.
    root = args.dest / "candidates" / args.dataset / args.release
    root.mkdir(parents=True, exist_ok=True)
    target = root / (f"artifact-{args.artifact}" if args.artifact else "dataset")
    with tempfile.TemporaryDirectory(prefix=".work-", dir=root) as temp:
        directory = Path(temp) / "candidate"
        directory.mkdir()
        manifest = {
            "schema_version": 1, "dataset_id": args.dataset, "release": args.release,
            "scope": "single_artifact" if args.artifact else "dataset",
            "artifacts": observe(files, args, directory, opener),
        }
        (directory / "candidate.json").write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        try:
            # A non-empty directory is never replaced. Competing writers can safely retry.
            directory.rename(target)
        except OSError:
            if not target.is_dir():
                raise
            if not existing_candidate_matches(target, manifest):
                raise ValueError(f"Candidate differs or its files changed: {target}. Choose a new release label.") from None
    return target / "candidate.json"


def run(args):
    files = choose(args.lock, args.dataset, args.artifact)
    if (args.url or args.local_file) and len(files) != 1:
        raise ValueError("Select one --artifact before supplying --url or --local-file for a multi-file dataset")
    if args.action in ("fetch", "verify"):
        if any((args.url, args.origin_url, args.release, args.license, args.license_url, args.keep_license,
                args.artifact_url, args.artifact_file)):
            raise ValueError("Pinned operations use the source lock; use check or stage for new release details")
        for item in files:
            if args.local_file:
                if args.action != "verify":
                    raise ValueError("Use verify --local-file to validate a downloaded publisher export")
                if not verify_file(args.local_file, item):
                    raise ValueError(f"Local file differs from the locked {item['id']} release")
                path, status = args.local_file, "verified"
            else:
                path, status = fetch_file(item, args.dest, verify_only=args.action == "verify")
            print(json.dumps({"id": item["id"], "status": status, "sha256": item["sha256"], "file": str(path)}))
    elif args.action == "check":
        for entry in observe(files, args):
            print(json.dumps({"id": entry["id"], "status": entry["status"],
                              "sha256": entry["proposed"]["sha256"], "bytes": entry["proposed"]["size_bytes"]}))
    else:
        manifest = stage(files, args)
        print(json.dumps({"status": "staged", "manifest": str(manifest)}))


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("dataset", help="Exact dataset ID from the source inventory")
    p.add_argument("action", choices=["fetch", "verify", "check", "stage"], nargs="?", default="fetch",
                   help="fetch the pin, verify locally, compare upstream bytes, or stage a candidate")
    p.add_argument("--artifact", help="Select one publisher file within a multi-file dataset")
    p.add_argument("--lock", type=Path, default=DEFAULT_LOCK)
    p.add_argument("--dest", type=Path, default=DEFAULT_LOCK.parents[1] / ".upstream", help="Local, untracked cache")
    p.add_argument("--url", help="New publisher file URL for check/stage; defaults to the URL in the current pin")
    p.add_argument("--artifact-url", metavar="ARTIFACT=URL", action="append", default=[],
                   help="Override one file URL in a multi-artifact check/stage; repeat for additional files")
    p.add_argument("--artifact-file", metavar="ARTIFACT=PATH", action="append", default=[],
                   help="Read a local export for one file in a multi-artifact check/stage")
    p.add_argument("--origin-url", help="Publisher landing page for this revision")
    p.add_argument("--release", help="New publisher version or date, required for stage")
    licenses = p.add_mutually_exclusive_group()
    licenses.add_argument("--license", help="Original publisher licence for the candidate")
    licenses.add_argument("--keep-license", action="store_true",
                          help="Confirm that each file retains its specific publisher licence from the lock")
    p.add_argument("--license-url", help="Publisher's licence evidence for this version")
    p.add_argument("--local-file", type=Path, help="Use bytes from an already downloaded publisher file")
    return p


def main(argv=None):
    try:
        run(parser().parse_args(argv))
    except (ValueError, OSError, HTTPException) as error:
        print(f"Refresh failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
