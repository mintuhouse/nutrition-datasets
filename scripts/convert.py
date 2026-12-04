#!/usr/bin/env python3
"""Convert one publisher's original files to source-linked, reviewable nutrition records."""

import argparse
from contextlib import closing
import hashlib
import itertools
import json
from pathlib import Path
import shutil
import tempfile

from special_sources import EXPERIMENTAL
from export_rows import INDEX_FIELDS, TABULAR, json_bytes, safe_part, tsv, world_header
from fetch_upstream import fetch_file, load_lock, verify_file
import import_snapshot

ROOT = Path(__file__).resolve().parents[1]


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def public_artifact(item):
    fields = ("id", "filename", "size_bytes", "sha256", "origin_url", "download_url",
              "source_version", "license", "license_url")
    return {field: item[field] for field in fields if field in item}


def get_inputs(folder, descriptor, raw, stage):
    key = descriptor["dataset_id"]
    if key == EXPERIMENTAL:
        from special_sources import resolve_capture
        inputs, items = resolve_capture(key, stage or raw)
        return inputs, items
    ids = set(descriptor["artifact_ids"])
    lock = load_lock(folder.parent / "upstream.lock.json")
    items = {identity: lock[identity] for identity in sorted(ids)}
    location = raw
    if stage:
        receipt = stage if stage.is_file() else stage / "candidate.json"
        candidate = read_json(receipt)
        if candidate["dataset_id"] != key or candidate["scope"] != "dataset":
            raise ValueError("Supply a complete, same-dataset release candidate")
        proposed = [entry["proposed"] for entry in candidate["artifacts"]]
        if len(proposed) != len(ids) or {item["id"] for item in proposed} != ids:
            raise ValueError("The staged candidate does not contain every required publisher artifact")
        items = {item["id"]: item for item in proposed}
        location = receipt.parent
    if not items:
        raise ValueError(descriptor.get("access_note", "No fetchable publisher artifacts for this source"))
    inputs = {}
    for identity, item in items.items():
        # A receipt may originate in another checkout. Always re-check its path and bytes.
        safe_part(identity)
        if Path(item["filename"]).name != item["filename"] or item["filename"] in ("", ".", "..") or "\\" in item["filename"]:
            raise ValueError("Unsafe publisher filename in release receipt")
        path = (location / identity / item["filename"]).resolve()
        if not path.is_relative_to(location.resolve()) or not path.is_file() or not verify_file(path, item):
            raise ValueError(f"Missing or changed original for {identity}. Run download.py or supply a verified candidate.")
        inputs[identity] = path
    return inputs, list(items.values())


def project_rows(key, inputs, metadata):
    if key in import_snapshot.SUPPORTED:
        yield from import_snapshot.iter_rows(key, inputs, metadata)
    elif key == EXPERIMENTAL:
        from special_sources import iter_rows
        yield from iter_rows(key, inputs, metadata)
    else:
        from bulk_adapters import iter_rows
        yield from iter_rows(key, inputs, metadata)


def encode_row(fmt, idx, raw, columns):
    if set(idx) != set(INDEX_FIELDS):
        raise ValueError("Adapter did not return the ten standard index fields")
    if type(idx["source_row"]) is not int or idx["source_row"] < 1:
        raise ValueError("Expected a positive original source ordinal")
    if not idx["record_url"]:
        raise ValueError(f"Missing original link for row {idx['source_row']}")
    if fmt == "native-tsv":
        if not isinstance(raw, bytes):
            raise ValueError("Native worldwide source rows must be bytes")
        return raw
    if fmt == "escaped-tsv":
        if set(raw) != set(columns) or any(not isinstance(raw[k], str) for k in columns):
            raise ValueError("Tabular source schema changed within the release")
        return tsv([idx[name] for name in INDEX_FIELDS] + [raw[name] for name in columns])
    # Preserve the publisher's field order, nested arrays and duplicate observations.
    record = json.dumps(raw, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    return b'{"index":' + json_bytes(idx) + b',"raw":' + record + b'}\n'


def write_standard(output, metadata, rows, span=500):
    key = metadata["dataset_id"]
    fmt = "native-tsv" if key == "off_world_tsv" else "escaped-tsv" if key in TABULAR else "jsonl"
    extension = "jsonl" if fmt == "jsonl" else "tsv"
    count, previous, shards = 0, 0, []
    first = next(rows, None)
    columns = list(first[1]) if first and fmt == "escaped-tsv" else []
    if first is None and fmt == "escaped-tsv":
        columns = metadata.get("published_column_order", [])
    header = tsv([*INDEX_FIELDS, *("raw." + name for name in columns)]) if fmt == "escaped-tsv" else b""
    if fmt == "native-tsv":
        header = world_header(metadata["source_metadata"])
    stream = itertools.chain(() if first is None else [first], rows)
    for bucket, records in itertools.groupby(stream, key=lambda r: (r[0]["source_row"] - 1) // span):
        low = bucket * span + 1
        path = f"rows/{bucket // 1000:04d}/{low:010d}-{low + span - 1:010d}.{extension}"
        name = output / path
        name.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        size = n = 0
        with name.open("xb") as target:
            target.write(header)
            digest.update(header)
            size += len(header)
            for index, raw in records:
                current = index["source_row"]
                if current <= previous or (fmt == "native-tsv" and current != previous + 1):
                    raise ValueError("Source ordinals must increase in publisher order")
                previous = current
                line = encode_row(fmt, index, raw, columns)
                target.write(line)
                digest.update(line)
                size += len(line)
                n += 1
        count += n
        shards.append(dict(path=path, rows=n, bytes=size, sha256=digest.hexdigest()))
    if fmt == "escaped-tsv":
        metadata["published_column_order"] = columns
    metadata.update(format=fmt, row_count=count, shard_ordinal_span=span, shards=shards)
    (output / "dataset.json").write_bytes(json_bytes(metadata, True) + b"\n")
    return count


def install_standard(staged, destination, dataset_id, replace):
    if not destination.exists():
        staged.rename(destination)
        return
    previous = read_json(destination / "dataset.json")
    if previous.get("dataset_id") != dataset_id:
        raise ValueError("Destination belongs to another dataset")
    new = read_json(staged / "dataset.json")
    if previous == new and all(verify_file(destination / s["path"], {"size_bytes": s["bytes"], "sha256": s["sha256"]}) for s in new["shards"]):
        return
    if not replace:
        raise ValueError("Existing conversion differs. Use --output for comparison or --replace to update this dataset.")
    expected = {"dataset.json", *(s["path"] for s in previous["shards"])}
    found = {p.relative_to(destination).as_posix() for p in destination.rglob("*") if p.is_file()}
    if found != expected or any(p.is_symlink() for p in destination.rglob("*")):
        raise ValueError("Destination contains untracked or missing files. Choose a separate --output directory.")
    backup = destination.with_name(destination.name + ".previous")
    if backup.exists():
        raise ValueError(f"Previous conversion still exists at {backup}. Inspect it before another replacement.")
    destination.rename(backup)
    try:
        staged.rename(destination)
    except BaseException:
        backup.rename(destination)
        raise
    shutil.rmtree(backup)


def convert(folder, raw, output, stage=None, replace=False):
    source = read_json(folder / "source.json")
    key = source["dataset_id"]
    if key != folder.name:
        raise ValueError("Mismatched source folder identity")
    rights = read_json(folder.parent / "licenses.json")["datasets"][key]
    inputs, artifacts = get_inputs(folder, source, raw, stage)
    primary = next((a for a in artifacts if a["id"] == key), artifacts[0])
    versions = {a["source_version"] for a in artifacts}
    metadata = dict(dataset_id=key, title=source["title"], homepage_url=source["homepage_url"] or primary["origin_url"],
                    download_url=source["original_url"] or primary["download_url"], version=source["captured_release"],
                    license=rights["snapshot_license_label"], description=source.get("description", source["title"]),
                    source_metadata={}, input_urls={a["id"]: a["download_url"] for a in artifacts})
    if stage or key == EXPERIMENTAL:
        metadata.update(version=primary["source_version"] if len(versions) == 1 else " / ".join(sorted(versions)),
                        license=primary["license"], homepage_url=primary["origin_url"], download_url=primary["download_url"])
    if key in import_snapshot.SUPPORTED:
        metadata = import_snapshot.prepare_metadata(key, inputs, metadata, artifacts)
    meta = metadata["source_metadata"]
    meta["original_artifacts"] = [public_artifact(item) for item in artifacts]
    meta["publisher_rights_at_catalogued_revision"] = {"version": source["captured_release"], **rights}
    output = output.resolve()
    if output == folder or output == raw.resolve() or output.is_relative_to(raw.resolve()):
        raise ValueError("Choose a converted-data directory outside the original download directory")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".conversion-") as temp:
        staged = Path(temp) / "data"
        staged.mkdir()
        with closing(project_rows(key, inputs, metadata)) as rows:
            total = write_standard(staged, metadata, rows)
        if not stage and key != EXPERIMENTAL and total != source["captured_rows"]:
            raise ValueError(f"Pinned conversion produced {total} rows; capture contains {source['captured_rows']}")
        install_standard(staged, output, key, replace)
    return total


def prepare_pinned_source(folder):
    """Fetch the locked publisher bytes and convert them in the source directory."""
    descriptor = read_json(folder / "source.json")
    if not descriptor["artifact_ids"]:
        raise ValueError(f"{folder.name} requires its publisher-specific download command")
    lock = load_lock(folder.parent / "upstream.lock.json")
    raw = folder / "raw"
    for artifact in descriptor["artifact_ids"]:
        fetch_file(lock[artifact], raw)
    convert(folder, raw, folder / "data")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("dataset")
    p.add_argument("--raw", "--archive", type=Path, help="Verified raw cache or provider capture")
    p.add_argument("--stage", type=Path, help="A complete refresh candidate directory or its receipt")
    p.add_argument("--output", type=Path, help="Default: sources/<id>/data")
    p.add_argument("--replace", action="store_true", help="Replace the local conversion after verification")
    args = p.parse_args(argv)
    try:
        safe_part(args.dataset)
        folder = ROOT / "sources" / args.dataset
        total = convert(folder, args.raw or folder / "raw", args.output or folder / "data", args.stage, args.replace)
        print(f"Converted {total:,} original occurrences from {args.dataset}")
    except (OSError, ValueError, KeyError) as error:
        p.exit(1, f"Conversion failed: {error}\n")


if __name__ == "__main__":
    main()
