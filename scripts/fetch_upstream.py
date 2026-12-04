#!/usr/bin/env python3
"""Fetch exact upstream files from this release's source lock. Python 3.9+."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

DEFAULT_LOCK = Path(__file__).resolve().parents[1] / "sources" / "upstream.lock.json"
READ_SIZE = 1024 * 1024


def is_https(url):
    parsed = urlsplit(url)
    return parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password


class HttpsRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, new_url):
        if not is_https(new_url):
            raise ValueError("Redirect left HTTPS")
        return super().redirect_request(request, fp, code, message, headers, new_url)


def load_lock(path):
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest["schema_version"] != 1:
        raise ValueError("Unsupported source lock schema version")
    entries = {}
    for item in manifest["files"]:
        identifier, name = item["id"], item["filename"]
        if not re.fullmatch(r"[a-z0-9_-]+", identifier) or identifier in entries:
            raise ValueError(f"Invalid or repeated source artifact ID: {identifier}")
        if Path(name).name != name or name in ("", ".", "..") or "\\" in name:
            raise ValueError(f"Invalid basename for {identifier}")
        if not is_https(item["download_url"]) or not re.fullmatch(r"[0-9a-f]{64}", item["sha256"]):
            raise ValueError(f"Missing URL or SHA-256 for {identifier}")
        if type(item["size_bytes"]) is not int or item["size_bytes"] < 0:
            raise ValueError(f"Invalid expected byte length for {identifier}")
        entries[identifier] = item
    return entries


def verify_file(path, item):
    if path.stat().st_size != item["size_bytes"]:
        return False
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(READ_SIZE), b""):
            digest.update(block)
    return digest.hexdigest() == item["sha256"]


def stream_verified_length(opener, item):
    headers = {"User-Agent": "NutritionSourceIndex/1.0", "Accept-Encoding": "identity"}
    url = item["download_url"]
    if item.get("transfer") == "ranges":
        # The publisher's worldwide export is large and is sometimes served by a range-caching proxy.
        width = item.get("range_bytes", 4 * READ_SIZE)
        def read_range(start):
            end = min(start + width, item["size_bytes"]) - 1
            range_url = url
            if item.get("range_query"):
                separator = "&" if "?" in url else "?"
                range_url += separator + "nutrition_range=" + str(start)
            request = Request(range_url, headers={**headers, "Range": f"bytes={start}-{end}"})
            with opener.open(request, timeout=120) as response:
                etag = response.headers.get("ETag")
                if item.get("etag") and etag and etag != item["etag"]:
                    raise ValueError("Publisher replaced the snapshot (ETag changed)")
                expected = f"bytes {start}-{end}/{item['size_bytes']}"
                if response.getcode() != 206 or response.headers.get("Content-Range") != expected:
                    raise ValueError(f"Server no longer serves the locked range {expected}")
                block = response.read(end-start+2)
                if len(block) != end-start+1:
                    raise ValueError("Incomplete byte range")
                return block

        # Bound the in-flight window. Network responses may arrive out of order.
        with ThreadPoolExecutor(max_workers=4) as workers:
            for batch in range(0, item["size_bytes"], width * 4):
                starts = range(batch, min(batch + width*4, item["size_bytes"]), width)
                yield from workers.map(read_range, starts)
    else:
        with opener.open(Request(url, headers=headers), timeout=120) as response:
            if response.getcode() != 200:
                raise ValueError(f"Server returned HTTP {response.getcode()}, expected a complete file")
            yield from iter(lambda: response.read(READ_SIZE), b"")


def fetch_file(item, destination, verify_only=False, opener=None):
    filename = destination / item["id"] / item["filename"]
    if filename.exists() and verify_file(filename, item):
        return filename, "verified"
    if verify_only:
        raise ValueError(f"Missing or mismatched local file: {filename}")
    if item["access"] != "https":
        raise ValueError(f"{item['access']}: {item['notes']}. Place the exact file at {filename} and run --verify-only.")
    filename.parent.mkdir(parents=True, exist_ok=True)
    opener = opener or build_opener(HttpsRedirect())
    digest = hashlib.sha256()
    size = 0
    with tempfile.NamedTemporaryFile(dir=filename.parent, prefix=".download-", delete=False) as output:
        tmp = Path(output.name)
    try:
        with tmp.open("wb") as output:
            for block in stream_verified_length(opener, item):
                size += len(block)
                if size > item["size_bytes"]:
                    raise ValueError("Source exceeds locked size; the publisher may have replaced this release")
                output.write(block)
                digest.update(block)
        if size != item["size_bytes"] or digest.hexdigest() != item["sha256"]:
            raise ValueError(f"Source changed or download incomplete. Got {size} bytes, SHA-256 {digest.hexdigest()}")
        os.replace(tmp, filename)
        return filename, "downloaded"
    finally:
        tmp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--list", action="store_true", help="List available IDs and byte sizes")
    group.add_argument("--all", action="store_true", help="Fetch all HTTPS artifacts and report manual artifacts")
    group.add_argument("--id", nargs="+", metavar="ID", help="One or more artifact IDs from --list")
    parser.add_argument("--lock", type=Path, default=DEFAULT_LOCK)
    parser.add_argument("--dest", type=Path, default=DEFAULT_LOCK.parents[1] / ".upstream")
    parser.add_argument("--verify-only", action="store_true", help="Check the local cache without network access")
    args = parser.parse_args()
    entries = load_lock(args.lock)
    if args.list:
        for identifier, item in entries.items():
            print(f"{identifier}\t{item['access']}\t{item['size_bytes']}\t{item['filename']}")
        return 0
    wanted = list(entries) if args.all else args.id
    unknown = sorted(set(wanted) - entries.keys())
    if unknown:
        parser.error("Unknown IDs: " + ", ".join(unknown))
    failed = 0
    for identifier in wanted:
        item = entries[identifier]
        if args.all and not args.verify_only and item["access"] != "https":
            print(json.dumps({"id": identifier, "status": "manual", "reason": item["notes"]}), file=sys.stderr)
            continue
        try:
            path, status = fetch_file(item, args.dest, args.verify_only)
            print(json.dumps({"id": identifier, "status": status, "bytes": item["size_bytes"], "sha256": item["sha256"], "file": str(path)}), flush=True)
        except (HTTPException, OSError, ValueError) as error:
            print(json.dumps({"id": identifier, "status": "error", "error": str(error)}), file=sys.stderr)
            failed += 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
