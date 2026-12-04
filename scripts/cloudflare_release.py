#!/usr/bin/env python3
"""Stage eligible nutrition sources locally and publish an immutable Cloudflare R2 release."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
from urllib.parse import urlsplit
import zipfile

from commercial_policy import PACKS, approved_grant
from rebuild import rebuild

ROOT = Path(__file__).resolve().parents[1]
SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,100}")
SHARD = re.compile(r"rows/[0-9]+/[0-9]+-[0-9]+\.(?:tsv|jsonl)")
CACHE = "public, max-age=31536000, immutable"


def encoded(value):
    return (
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode()


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def read_json(path):
    return json.loads(path.read_bytes())


def put_zip_member(archive, name, data):
    # Fixed timestamps and permissions keep the public files reproducible across checkouts.
    info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
    info.create_system = 3
    info.external_attr = 0o100644 << 16
    archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)


def checked_read(root, name):
    path = root / name
    if path.resolve() != path or not path.is_file():
        raise ValueError(f"Expected an ordinary source file at {path}")
    return path.read_bytes()


def pack_source(repo, dataset, rights, destination):
    source_dir = repo / "sources" / dataset
    source_data = checked_read(source_dir, "source.json")
    source = json.loads(source_data)
    data_dir = source_dir / "data"
    if not (data_dir / "dataset.json").is_file():
        raise ValueError(f"Prepare {dataset} with its download and conversion commands before staging")
    manifest_data = checked_read(data_dir, "dataset.json")
    manifest = json.loads(manifest_data)
    if (
        manifest["dataset_id"] != dataset
        or source["dataset_id"] != dataset
        or manifest["row_count"] != source["captured_rows"]
        or manifest["version"] != source["captured_release"]
    ):
        raise ValueError(
            f"Source identity, row count or release changed: {dataset}"
        )
    paths = set()
    count = 0
    with zipfile.ZipFile(destination, "x") as archive:
        put_zip_member(archive, "LICENSE.md", checked_read(source_dir, "LICENSE.md"))
        put_zip_member(archive, "source.json", source_data)
        put_zip_member(archive, "rights.json", encoded(rights))
        prefix = f"data/{dataset}/"
        put_zip_member(archive, prefix + "dataset.json", manifest_data)
        for item in manifest["shards"]:
            path = item["path"]
            if not SHARD.fullmatch(path) or path in paths:
                raise ValueError(f"Unexpected or repeated shard path: {path}")
            paths.add(path)
            data = checked_read(data_dir, path)
            rows = (
                data.count(b"\n")
                + bool(data and not data.endswith(b"\n"))
                - path.endswith(".tsv")
            )
            if (
                len(data) != item["bytes"]
                or rows != item["rows"]
                or hashlib.sha256(data).hexdigest() != item["sha256"]
            ):
                raise ValueError(f"Shard verification failed for {dataset}/{path}")
            count += rows
            put_zip_member(archive, prefix + path, data)
        if count != source["captured_rows"]:
            raise ValueError(f"Total shard count differs for {dataset}")
        export = {
            "format_version": 1,
            "rows": count,
            "embedded_original_files": [],
            "sources": [
                {"dataset_id": dataset, "rows": count, "format": manifest["format"]}
            ],
        }
        put_zip_member(archive, "export-manifest.json", encoded(export))
    return dict(
        dataset_id=dataset,
        title=source["title"],
        release=source["captured_release"],
        rows=count,
        publisher_url=source["homepage_url"],
        source_url=source["original_url"],
        rights=rights,
    )


def build(repo, destination, version, base_url, selection=None, with_sqlite=False, *, pack="standard"):
    if not SLUG.fullmatch(version):
        raise ValueError(
            "Use a release tag containing letters, digits, dots, hyphens or underscores"
        )
    parsed = urlsplit(base_url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.path not in ("", "/")
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(
            "Supply an HTTPS custom-domain origin, e.g. https://data.example.org"
        )
    base_url = base_url.rstrip("/")
    repo = repo.resolve()
    records = read_json(repo / "sources/licenses.json")["datasets"]
    approved = {ds for ds, rights in records.items() if approved_grant(rights, pack)}
    defaults = {ds for ds in approved if records[ds].get("starter")}
    datasets = sorted(set(selection) if selection else defaults)
    if not datasets or any(
        ds not in approved or not SLUG.fullmatch(ds) for ds in datasets
    ):
        raise ValueError(
            "Selection must contain only rights-reviewed sources in the selected pack"
        )
    destination.mkdir(parents=True, exist_ok=True)
    release_notices = [
        "Publisher data were reformatted into sharded text and indexed while retaining original observations and source links. Each component retains the terms and attribution listed in this catalogue."
    ]
    if pack == "odbl":
        release_notices.append("Open Food Facts derived data. Keep ODbL and applicable individual contents notices with each source package.")
    objects = []
    entries = []
    counts = {}

    def finish_object(path, stem, ext, media_type, members):
        file_hash = digest(path)
        name = f"{stem}-{file_hash}.{ext}"
        key = f"releases/{version}/objects/{name}"
        path.rename(destination / name)
        objects.append(
            dict(
                key=key,
                url=f"{base_url}/{key}",
                bytes=(destination / name).stat().st_size,
                sha256=file_hash,
                content_type=media_type,
                dataset_ids=members,
            )
        )

    for ds in datasets:
        tmp = destination / f"{ds}.building"
        entry = pack_source(repo, ds, records[ds], tmp)
        counts[ds] = entry["rows"]
        entries.append(entry)
        finish_object(tmp, ds, "zip", "application/zip", [ds])
    if with_sqlite:
        tmp = destination / "public-index.building"
        rebuild(repo / "sources", tmp, selection=datasets, pack=pack)
        with sqlite3.connect(tmp) as connection:
            actual = dict(
                connection.execute("SELECT dataset_id, rows FROM dataset_inventory")
            )
            if actual != counts or connection.execute(
                "SELECT COUNT(*) FROM records r LEFT JOIN datasets d USING(dataset_id) WHERE d.dataset_id IS NULL"
            ).fetchone() != (0,):
                raise ValueError(
                    "Public SQLite source identities or row counts differ from the eligible selection"
                )
            connection.execute(
                "CREATE TABLE release_rights(dataset_id TEXT PRIMARY KEY, rights_json TEXT NOT NULL)"
            )
            connection.execute(
                "INSERT INTO archive_info(key,value) VALUES ('public_release_notices',?)",
                (encoded(release_notices).decode(),),
            )
            connection.executemany(
                "INSERT INTO release_rights VALUES (?,?)",
                [(ds, encoded(records[ds]).decode()) for ds in datasets],
            )
        finish_object(tmp, "nutrition", "sqlite", "application/vnd.sqlite3", datasets)
    catalog = dict(
        format_version=1,
        release=version,
        public_base_url=base_url,
        total_rows=sum(counts.values()),
        sources=entries,
        notices=release_notices,
        objects=objects,
    )
    (destination / "catalog.json").write_bytes(encoded(catalog))
    return catalog


def verify_stage(folder, expected, catalog):
    allowed = {"catalog.json"} | {
        item["key"].rsplit("/", 1)[1] for item in catalog["objects"]
    }
    if (
        folder.is_symlink()
        or not folder.is_dir()
        or {p.name for p in folder.iterdir()} != allowed
    ):
        raise ValueError(f"Staged files differ from this public release: {folder}")
    for name in sorted(allowed):
        path = folder / name
        if (
            path.is_symlink()
            or not path.is_file()
            or digest(path) != digest(expected / name)
        ):
            raise ValueError(
                f"Staged object differs from the locally rebuilt public file: {name}"
            )


def http_status(error):
    return (
        getattr(error, "response", {}).get("ResponseMetadata", {}).get("HTTPStatusCode")
    )


def stored(client, bucket, key, length, sha):
    try:
        head = client.head_object(Bucket=bucket, Key=key)
    except Exception as exc:
        if http_status(exc) == 404:
            return False
        raise
    if head["ContentLength"] != length or head.get("Metadata", {}).get("sha256") != sha:
        raise ValueError(
            f"Immutable R2 key already exists with different content: {key}"
        )
    return True


def publish(client, bucket, canonical, catalog):
    # Upload only the independently rebuilt canonical bytes, never paths from a staged catalogue.
    catalog_path = canonical / "catalog.json"
    handle = dict(
        key=f"releases/{catalog['release']}/catalog.json",
        sha256=digest(catalog_path),
        bytes=catalog_path.stat().st_size,
        content_type="application/json",
    )
    stored(client, bucket, handle["key"], handle["bytes"], handle["sha256"])
    for item in [*catalog["objects"], handle]:
        key, sha, size = item["key"], item["sha256"], item["bytes"]
        if stored(client, bucket, key, size, sha):
            continue
        if size >= 5 * 1024**3:
            raise ValueError(f"Object exceeds the single-request upload limit: {key}")
        path = canonical / key.rsplit("/", 1)[1]
        with path.open("rb") as stream:
            try:
                client.put_object(
                    Bucket=bucket,
                    Key=key,
                    Body=stream,
                    ContentLength=size,
                    ContentType=item["content_type"],
                    CacheControl=CACHE,
                    IfNoneMatch="*",
                    Metadata={"sha256": sha},
                )
            except Exception as exc:
                if http_status(exc) != 412:
                    raise
        if not stored(client, bucket, key, size, sha):
            raise ValueError(f"R2 could not confirm the new object: {key}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("stage", "publish"))
    parser.add_argument("--version", required=True)
    parser.add_argument("--base-url", required=True, help="Public custom-domain origin")
    parser.add_argument(
        "--dest", type=Path, default=ROOT / "release/r2", help="Local staging parent"
    )
    parser.add_argument(
        "--dataset",
        action="append",
        help="Select a rights-reviewed public dataset (repeatable)",
    )
    parser.add_argument(
        "--sqlite",
        action="store_true",
        help="Include a fresh combined index of the selected sources",
    )
    parser.add_argument("--bucket", help="Destination R2 bucket (publish only)")
    parser.add_argument("--pack", choices=PACKS, default="standard")
    args = parser.parse_args(argv)
    parent = args.dest.resolve()
    if args.action == "publish" and not args.bucket:
        parser.error("publish requires --bucket")
    parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=parent) as work:
        staging = Path(work) / "verified"
        catalog = build(
            ROOT, staging, args.version, args.base_url, args.dataset, args.sqlite, pack=args.pack
        )
        output = parent / args.version
        if args.action == "stage":
            if output.exists():
                verify_stage(output, staging, catalog)
            else:
                staging.rename(output)
            print(output / "catalog.json")
        else:
            verify_stage(output, staging, catalog)
            account = os.environ.get("R2_ACCOUNT_ID", "")
            if not re.fullmatch(r"[a-fA-F0-9]{32}", account):
                parser.error(
                    "Set R2_ACCOUNT_ID to your 32-character Cloudflare account ID"
                )
            import boto3
            from botocore.config import Config

            client = boto3.client(
                "s3",
                endpoint_url=f"https://{account}.r2.cloudflarestorage.com",
                region_name="auto",
                config=Config(request_checksum_calculation="when_required"),
            )
            publish(client, args.bucket, staging, catalog)
            print(f"{catalog['public_base_url']}/releases/{args.version}/catalog.json")


if __name__ == "__main__":
    try:
        main()
    except (
        ImportError,
        OSError,
        ValueError,
        KeyError,
        sqlite3.Error,
        zipfile.BadZipFile,
    ) as error:
        sys.exit(str(error))
