"""Locate byte-exact publisher files declared by a conversion or its pinned source lock."""

from pathlib import Path
import re
from urllib.parse import parse_qsl, urlsplit

from fetch_upstream import load_lock


def publisher_filename(name):
    """Publisher basenames may contain spaces and non-ASCII, but cannot redirect a write."""
    if (not isinstance(name, str) or not name or name in {".", ".."}
            or "/" in name or "\\" in name or ":" in name or any(ord(ch) < 32 or ord(ch) == 127 for ch in name)):
        raise ValueError(f"Unsafe publisher filename {name!r}")
    return name


def public_source_url(url, sha):
    if url == "urn:sha256:" + sha:
        return url
    parts = urlsplit(url)
    sensitive = {"api_key", "apikey", "token", "access_token", "signature", "x-amz-signature"}
    if (parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password
            or any(key.lower() in sensitive for key, _ in parse_qsl(parts.query))):
        raise ValueError("Original file requires a public source URL or its SHA-256 URN")
    return url


def artifact_record(key, item):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", item["id"]):
        raise ValueError(f"Invalid original artifact ID for {key}")
    name = publisher_filename(item["filename"])
    sha = item["sha256"]
    if not re.fullmatch(r"[0-9a-f]{64}", sha) or type(item["size_bytes"]) is not int or item["size_bytes"] < 0:
        raise ValueError(f"Invalid original fingerprint for {key}/{name}")
    return {"dataset_id": key, "file_name": name, "url": public_source_url(item["download_url"], sha),
            "sha256": sha, "size_bytes": item["size_bytes"], "description": f"Original publisher artifact {item['id']}."}


def find_cached_file(folder, dataset_id, item, override):
    identity, name = item["id"], item["filename"]
    # A receipt's release label supplies an exact path for retained candidates and API captures.
    version = item.get("source_version", "")
    candidates = [Path(identity) / name]
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,119}", version):
        release = Path("candidates") / dataset_id / version / "dataset"
        candidates = [release / identity / name, Path("captures") / version / identity / name, *candidates]
    roots = [folder / "raw"]
    if override:
        cache = Path(override).resolve()
        roots = [cache / dataset_id / "raw", cache, *roots]
    for root in roots:
        base = root.resolve()
        for relative in candidates:
            candidate = (base / relative).resolve()
            if not candidate.is_relative_to(base):
                raise ValueError(f"Original cache path escapes its directory for {identity}")
            if candidate.is_file():
                return candidate
    raise ValueError(f"Missing original {dataset_id}/{identity}/{name}. Download the source or supply --originals-dir.")


def verify_embedded(key, items, already):
    for item in items:
        rec = artifact_record(key, item)
        identity = (key, rec["file_name"])
        if already.get(identity) != (rec["sha256"], rec["size_bytes"]):
            raise ValueError(f"Export lacks the declared original {key}/{rec['file_name']}")


def originals_for_build(src, manifest, override=None):
    """Return extra files to embed; legacy exports retain their advertised embedded originals."""
    advertised = manifest.get("embedded_original_files", [])
    already = {(rec["dataset_id"], rec["file_name"]): (rec["sha256"], rec["size_bytes"]) for rec in advertised}
    if len(already) != len(advertised):
        raise ValueError("Export contains duplicate original entries")
    if not src.folder_root and override:
        raise ValueError("--originals-dir applies to a repository or per-source folder catalogue")
    lock = None
    extra = []
    for collection in manifest["sources"]:
        key = collection["dataset_id"]
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", key):
            raise ValueError(f"Invalid dataset ID {key!r}")
        meta = src.read_json(f"data/{key}/dataset.json")
        items = meta["source_metadata"].get("original_artifacts")
        if not src.folder_root:
            if items is not None:
                verify_embedded(key, items, already)
            continue
        folder = src.folder_root / key
        descriptor = src.read_json((folder / "source.json").relative_to(src.path).as_posix())
        if descriptor.get("dataset_id") != key:
            raise ValueError(f"Source descriptor does not match {key}")
        required = set(descriptor.get("artifact_ids", []))
        if items is None:
            if not required or meta["version"] != descriptor["captured_release"]:
                raise ValueError(f"No verified original manifest for {key}. Convert the exact inputs first.")
            if lock is None:
                lock = load_lock(src.folder_root / "upstream.lock.json")
            items = [lock[artifact] for artifact in sorted(required)]
            if any(key not in item["dataset_ids"] for item in items):
                raise ValueError(f"Source lock does not assign all original artifacts to {key}")
        ids = [item["id"] for item in items]
        if not ids or len(set(ids)) != len(ids) or (required and set(ids) != required):
            raise ValueError(f"Incomplete or repeated original artifacts for {key}")
        seen = set()
        for item in items:
            rec = artifact_record(key, item)
            identity = (key, rec["file_name"])
            if identity in seen:
                raise ValueError(f"Conflicting original filenames for {key}/{rec['file_name']}")
            seen.add(identity)
            if identity in already:
                verify_embedded(key, [item], already)
            else:
                path = find_cached_file(folder, key, item, override)
                if path.stat().st_size != rec["size_bytes"]:
                    raise ValueError(f"Original size mismatch for {key}/{rec['file_name']}")
                extra.append((rec, path))
    if not src.folder_root and not advertised:
        raise ValueError("No original files are embedded in this text export")
    return extra
