"""Capture pinned USDA FoodData Central Experimental API responses."""

import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from bulk_adapters.common import observation


EXPERIMENTAL = "usda_experimental_api"
API = "https://api.nal.usda.gov/fdc/v1/foods"
GUIDE = "https://fdc.nal.usda.gov/Experimental_Foods_Documentation/"
ROOT = Path(__file__).resolve().parents[1]


def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def valid_label(value):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,110}", value):
        raise ValueError(
            "Use a release label made of letters, numbers, dots, underscores or hyphens"
        )
    return value


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def usda_client(secret):
    opener = build_opener(NoRedirect())

    def call(url):
        # Keep the key out of saved request URLs, error messages and redirects.
        request = Request(
            url + "&" + urlencode({"api_key": secret}),
            headers={"Accept": "application/json"},
        )
        try:
            with opener.open(request, timeout=60) as response:
                payload = response.read()
        except HTTPError as error:
            raise ValueError(
                f"USDA API returned HTTP {error.code}; the capture was not published"
            ) from None
        except (URLError, OSError):
            raise ValueError(
                "USDA API request failed; the capture was not published"
            ) from None
        if secret.encode() in payload:
            raise ValueError("USDA response echoed the API credential; capture aborted")
        return payload

    return call


def store_file(folder, items, key, filename, source, *, content=None, stream=None):
    subdir = folder / key
    subdir.mkdir()
    path = subdir / filename
    with path.open("xb") as target:
        if content is None:
            shutil.copyfileobj(stream, target)
        else:
            target.write(content)
    sha = digest(path)
    items.append(
        {
            "id": key,
            "filename": filename,
            "sha256": sha,
            "size_bytes": path.stat().st_size,
            "download_url": source or "urn:sha256:" + sha,
        }
    )
    return path


def experimental_capture(folder, call, page_size=200, batch_size=20):
    items = []
    identifiers = []
    page_fingerprints = set()
    page = 1
    while True:
        url = (
            API
            + "/list?"
            + urlencode(
                {"dataType": "Experimental", "pageSize": page_size, "pageNumber": page}
            )
        )
        body = call(url)
        rows = json.loads(body)
        if not isinstance(rows, list) or any(
            row.get("dataType") != "Experimental" for row in rows
        ):
            raise ValueError("USDA returned an invalid Experimental foods listing")
        ids = [row["fdcId"] for row in rows]
        if any(type(value) is not int for value in ids):
            raise ValueError("USDA listing is missing a numeric fdcId")
        if len(rows) > page_size:
            raise ValueError("USDA page exceeded its requested size")
        if len(rows) == page_size:
            if tuple(ids) in page_fingerprints:
                raise ValueError("USDA repeated a full page; retry a stable snapshot")
            page_fingerprints.add(tuple(ids))
        store_file(folder, items, f"list-{page:06}", "response.json", url, content=body)
        identifiers.extend(ids)
        if len(rows) < page_size:
            break
        page += 1
    # Fetch each distinct detail once; preserve each occurrence in list order below.
    ordered_foods = folder / "ordered.jsonl"
    with ordered_foods.open("xb") as output:
        for start in range(0, len(identifiers), batch_size):
            wanted = identifiers[start : start + batch_size]
            distinct = list(dict.fromkeys(wanted))
            url = (
                API
                + "?"
                + urlencode({"fdcIds": ",".join(map(str, distinct)), "format": "full"})
            )
            body = call(url)
            details = json.loads(body)
            if not isinstance(details, list) or any(
                row.get("dataType") != "Experimental" for row in details
            ):
                raise ValueError("USDA detail batch contained a different data type")
            by_id = {row["fdcId"]: row for row in details}
            if len(by_id) != len(details) or set(by_id) != set(distinct):
                raise ValueError("USDA detail batch does not match the requested foods")
            store_file(
                folder,
                items,
                f"detail-{start // batch_size + 1:06}",
                "response.json",
                url,
                content=body,
            )
            for identifier in wanted:
                output.write(
                    json.dumps(
                        by_id[identifier],
                        ensure_ascii=False,
                        allow_nan=False,
                        separators=(",", ":"),
                    ).encode()
                    + b"\n"
                )
    with ordered_foods.open("rb") as data:
        store_file(
            folder,
            items,
            EXPERIMENTAL,
            "foods.jsonl",
            API + "/list?dataType=Experimental",
            stream=data,
        )
    ordered_foods.unlink()
    return items, len(identifiers)


def resolve_capture(dataset_id, raw_or_capture_path):
    """Return verified input paths and artifact metadata for one authorized local or API capture."""
    path = Path(raw_or_capture_path)
    if path.is_dir():
        if (path / "capture.json").is_file():
            path = path / "capture.json"
        else:
            receipts = sorted(path.glob("captures/*/capture.json"))
            if len(receipts) != 1:
                raise ValueError(
                    "Supply a capture.json or its release folder when multiple or no captures exist"
                )
            path = receipts[0]
    meta = json.loads(path.read_bytes())
    if (
        meta.get("schema_version") != 1
        or meta.get("dataset_id") != dataset_id
        or not meta["artifacts"]
    ):
        raise ValueError("Capture receipt has the wrong dataset or schema")
    files = {}
    for item in meta["artifacts"]:
        key, name = valid_label(item["id"]), item["filename"]
        if (
            name in {".", "..", ""}
            or Path(name).name != name
            or "\\" in name
            or key in files
        ):
            raise ValueError("Invalid or duplicate captured artifact")
        file = path.parent / key / name
        if (
            not file.resolve().is_relative_to(path.parent.resolve())
            or not file.is_file()
        ):
            raise ValueError("Missing or invalid captured artifact")
        if file.stat().st_size != item["size_bytes"] or digest(file) != item["sha256"]:
            raise ValueError(f"Capture checksum or size mismatch for {key}")
        files[key] = file
    if dataset_id not in files:
        raise ValueError("Capture lacks the primary input")
    return files, meta["artifacts"]


def capture(
    dataset_id, dest, release, license_text, *, client=None
):
    release = valid_label(release)
    if dataset_id != EXPERIMENTAL:
        raise ValueError("Only USDA Experimental is supported by this capture tool")
    if not license_text.strip():
        raise ValueError("The capture requires the publisher's original licence")
    dest = Path(dest) / "captures"
    dest.mkdir(parents=True, exist_ok=True)
    target = dest / release
    if target.exists():
        raise FileExistsError(
            "This release already exists. Choose a distinct label for a fresh capture."
        )
    with tempfile.TemporaryDirectory(dir=dest) as temp:
        folder = Path(temp) / "capture"
        folder.mkdir()
        if client is None:
            key = os.getenv("FDC_API_KEY")
            if not key:
                raise ValueError("Set FDC_API_KEY to your FoodData Central API key")
            client = usda_client(key)
        items, count = experimental_capture(folder, client)
        items.sort(key=lambda item: item["id"] != dataset_id)
        for item in items:
            item.update(
                dataset_ids=[dataset_id],
                source_version=release,
                license=license_text,
                origin_url=GUIDE,
                access="api-capture",
            )
        receipt = {
            "schema_version": 1,
            "dataset_id": dataset_id,
            "release": release,
            "artifacts": items,
            "listing_occurrences": count,
        }
        (folder / "capture.json").write_text(
            json.dumps(receipt, ensure_ascii=False, indent=2) + "\n"
        )
        resolve_capture(dataset_id, folder)
        folder.rename(target)
    return target / "capture.json"


def iter_rows(dataset_id, inputs, dataset):
    from bulk_adapters.usda_off import FDC_DETAIL, json_macros

    with inputs[dataset_id].open(encoding="utf-8") as source:
        for ordinal, line in enumerate(source, 1):
            row = json.loads(line)
            yield observation(
                ordinal, row, FDC_DETAIL.format(row["fdcId"]),
                row["fdcId"], row.get("description"), None, None, *json_macros(row),
            )


def download_main(script, refresh=False, argv=None):
    folder = Path(script).resolve().parent
    source = folder.name
    parser = argparse.ArgumentParser(description=__doc__)
    if refresh:
        parser.add_argument(
            "action",
            choices=["fetch", "stage", "verify"],
            default="fetch",
            nargs="?",
            help="Capture a new named release or reverify its existing receipt",
        )
        parser.add_argument(
            "--capture", type=Path, help="An existing release receipt to verify"
        )
    parser.add_argument("--dest", type=Path, default=folder / "raw")
    parser.add_argument(
        "--release", default=datetime.datetime.now(datetime.UTC).date().isoformat()
    )
    parser.add_argument(
        "--license", help="Original terms if your capture uses a different licence"
    )
    args = parser.parse_args(argv)
    if getattr(args, "action", None) == "verify":
        if args.capture:
            selected = args.capture
        else:
            named = args.dest / "captures" / args.release / "capture.json"
            selected = named if named.exists() else args.dest
        try:
            _, items = resolve_capture(source, selected)
        except (OSError, ValueError, KeyError) as error:
            parser.exit(1, f"Verification failed: {error}\n")
        print(f"Verified {len(items)} artifacts for {source}")
        return 0
    rights = json.loads((ROOT / "sources" / "licenses.json").read_text())["datasets"][
        source
    ]["original_license"]
    try:
        receipt = capture(
            source,
            args.dest,
            args.release,
            args.license or rights,
        )
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"Capture failed: {error}\n")
    print(receipt)
    return 0
