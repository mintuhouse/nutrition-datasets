"""Gate production builds on the pinned commercial source registry."""

import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


PACKS = ("standard", "odbl")


def approved_grant(grant, pack="standard"):
    return grant.get("commercial_scope") == ("odbl" if pack == "odbl" else "source-data")


def read_registry():
    return json.loads((ROOT / "sources/licenses.json").read_bytes())["datasets"]


def check_release(source, manifest, pack="standard"):
    registry = read_registry()
    locks = json.loads((ROOT / "sources/upstream.lock.json").read_bytes())["files"]
    originals = {(key, entry["sha256"], entry["size_bytes"])
                 for entry in locks for key in entry["dataset_ids"]}
    for entry in manifest["sources"]:
        key = entry["dataset_id"]
        if key not in registry or not approved_grant(registry[key], pack):
            raise ValueError(f"Source is outside the {pack} commercial allowlist: {key}")
        official = json.loads((ROOT / "sources" / key / "source.json").read_bytes())
        metadata = source.read_json(f"data/{key}/dataset.json")
        if metadata["version"] != official["captured_release"]:
            raise ValueError(f"Edition has no pinned commercial review: {key}")
    selected = {entry["dataset_id"] for entry in manifest["sources"]}
    for original in manifest.get("embedded_original_files", []):
        identity = (original["dataset_id"], original["sha256"], original["size_bytes"])
        if original["dataset_id"] not in selected or identity not in originals:
            raise ValueError(f"Original publisher file lacks a pinned review: {original['dataset_id']}")
