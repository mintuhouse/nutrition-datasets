#!/usr/bin/env python3
"""Build one local SQLite from converted source folders. Keeps every source occurrence."""

import argparse
import json
from pathlib import Path
import sqlite3
import sys

from commercial_policy import PACKS, approved_grant, read_registry
from rebuild import rebuild

ROOT = Path(__file__).resolve().parents[1]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--sources", type=Path, default=ROOT / "sources",
                        help="Parent of the per-source directories, or the repository root")
    parser.add_argument("--dataset", action="append", default=[], help="Include a specific dataset. Repeatable.")
    parser.add_argument("--fetch", action="store_true", help="Download and convert missing pinned inputs. Defaults to the starter sources.")
    parser.add_argument("--require-all", action="store_true", help="Fail if a registered source has no converted data")
    parser.add_argument("--community", type=Path, help="Include original community observations from this directory")
    parser.add_argument("--replace", action="store_true", help="Atomically replace an existing, closed database")
    parser.add_argument("--include-originals", action="store_true", help="Embed byte-exact, verified publisher files from each selected source's raw/ cache")
    parser.add_argument("--originals-dir", type=Path, help="Optional raw cache or staged candidate directory containing the artifact-ID folders")
    parser.add_argument("--compact", action="store_true", help="Use lossless Zstandard payloads and 8 KiB SQLite pages")
    parser.add_argument("--pack", choices=PACKS, default="standard")
    args = parser.parse_args(argv)
    root = args.sources.resolve()
    if (root / "sources/upstream.lock.json").is_file():
        root = root / "sources"
    try:
        if not (root / "upstream.lock.json").is_file():
            raise ValueError(f"No source catalogue at {root}")
        catalog = {p.parent.name for p in root.glob("*/source.json")}
        if args.pack == "odbl" and args.community:
            raise ValueError("Build community observations separately from the ODbL pack")
        registry = read_registry()
        allowed = {key for key in catalog if key in registry and approved_grant(registry[key], args.pack)}
        selected = set(args.dataset) if args.dataset else allowed
        if args.fetch and not args.dataset and not args.require_all:
            selected = {key for key in selected if registry[key].get("starter")}
        unknown = selected - catalog
        if unknown:
            raise ValueError(f"Unknown source IDs: {', '.join(sorted(unknown))}")
        if selected - allowed:
            raise ValueError(f"Sources outside the {args.pack} pack: {', '.join(sorted(selected - allowed))}")
        present = {p.parent.parent.name for p in root.glob("*/data/dataset.json")}
        missing = selected - present
        if args.fetch and missing:
            from convert import prepare_pinned_source

            for key in sorted(missing):
                print(f"Downloading and converting {key}", file=sys.stderr)
                prepare_pinned_source(root / key)
            present.update(missing)
            missing.clear()
        if (args.require_all or args.dataset) and missing:
            raise ValueError(f"Convert these sources first: {', '.join(sorted(missing))}")
        ready = selected & present
        if not ready:
            raise ValueError("No converted sources. Run again with --fetch or convert a source first.")
        if missing:
            print(f"Skipping {len(missing)} unconverted sources: {', '.join(sorted(missing))}", file=sys.stderr)
        total = rebuild(root, args.output, args.replace, args.community, ready,
                        include_originals=args.include_originals, originals_dir=args.originals_dir, compact=args.compact, commercial=True, pack=args.pack)
        print(json.dumps({"database": str(args.output), "rows": total, "sources_loaded": len(ready),
                          "unconverted_sources": sorted(missing)}))
    except (OSError, ValueError, KeyError, sqlite3.Error) as error:
        parser.exit(1, f"Load failed: {error}\n")


if __name__ == "__main__":
    main()
