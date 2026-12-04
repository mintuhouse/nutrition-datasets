#!/usr/bin/env python3
"""Check the Git index for source data that is ineligible for the public repository."""

import argparse
import json
import os
from pathlib import Path, PurePosixPath
import subprocess


ROOT = Path(__file__).resolve().parents[1]
RIGHTS = "sources/licenses.json"
LOCAL_DIRS = {"local", "release", "downloads", "upstream-cache", ".upstream"}
GENERATED_SUFFIXES = {".sqlite", ".sqlite3", ".sqlite-wal", ".sqlite-shm", ".sqlite-journal", ".sqlite3-wal", ".sqlite3-shm", ".sqlite3-journal", ".bundle", ".zip"}


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args])


def indexed_json(repo, path):
    # Read the staged policy and inventory, even if the working copy differs.
    return json.loads(git(repo, "show", ":" + path))


def inspect(repo):
    registry = indexed_json(repo, RIGHTS)["datasets"]
    issues = []
    registered = set()
    raw_files = git(repo, "ls-files", "--stage", "-z")
    for line in raw_files.split(b"\0"):
        if not line:
            continue
        metadata, raw_path = line.split(b"\t", 1)
        mode, _, stage = metadata.split(b" ")
        path = PurePosixPath(os.fsdecode(raw_path))
        parts = path.parts
        if (
            parts[0] in LOCAL_DIRS
            or path.suffix in GENERATED_SUFFIXES
            or (parts[0] == "sources" and len(parts) >= 3 and parts[2] in {"raw", "data", "data.previous"})
        ):
            issues.append(f"{path}: generated data belongs in the local workspace")
            continue
        if parts[0] != "sources":
            continue
        if len(parts) < 3:
            if path.suffix not in {".md", ".py"} and str(path) not in {
                RIGHTS,
                "sources/upstream.lock.json",
            }:
                issues.append(
                    f"{path}: source files belong in a registered source directory"
                )
            continue
        dataset, category, *rest = parts[1:]
        if dataset not in registry:
            issues.append(f"{path}: unregistered source directory")
            continue
        if mode not in {b"100644", b"100755"} or stage != b"0":
            issues.append(f"{path}: source files must be regular, resolved Git entries")
        if category == "source.json" and not rest:
            registered.add(dataset)
        else:
            source_document = path.suffix in {
                ".py",
                ".md",
            } or path.name.upper().startswith(("LICENSE", "LICENCE", "NOTICE"))
            if rest or not source_document:
                issues.append(
                    f"{path}: place publisher downloads in raw/ and converted records in data/"
                )

    if registered != set(registry):
        issues.append(
            f"Tracked source registrations differ from rights registry: {sorted(registered ^ set(registry))}"
        )
    return issues


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=ROOT)
    args = parser.parse_args()
    try:
        issues = inspect(args.repo)
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"Cannot check staged publication decisions: {exc}\n")
    if issues:
        parser.exit(1, "\n".join(issues) + "\n")
    print("Source registrations match the rights registry. No generated payloads are staged.")


if __name__ == "__main__":
    main()
