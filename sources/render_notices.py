#!/usr/bin/env python3
"""Render the source-local licence notices from the reviewed rights registry."""

import argparse
import json
from pathlib import Path


def render(source, rights):
    """Format one publisher's attribution and licence evidence for GitHub readers."""
    blocks = [
        f"# Data rights for {source['title']}",
        f"Captured edition: {source['captured_release']}",
        f"**Original licence or rights statement**\n\n{rights['original_license']}",
        f"**Attribution**\n\n{rights['attribution']}",
        rights["scope"],
    ]
    if rights["components"]:
        terms = []
        for component in rights["components"]:
            line = f"- {component['source']} — {component['license']}"
            if component["url"]:
                line += f". <{component['url']}>"
            terms.append(line)
        blocks.extend(["## Component terms", "\n".join(terms)])
    for title, urls in (
        ("Licence terms", rights["license_urls"]),
        ("Publisher evidence", rights["evidence_urls"]),
    ):
        if urls:
            blocks.extend([f"## {title}", "\n".join(f"- <{url}>" for url in urls)])
    blocks.append(
        "The repository’s [MIT licence](../../LICENSE) covers its project code. "
        "Review upstream terms again when staging a new edition."
    )
    return "\n\n".join(blocks) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check", action="store_true", help="verify notices without editing"
    )
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    rights = json.loads((root / "licenses.json").read_text(encoding="utf-8"))[
        "datasets"
    ]
    stale = []
    for dataset_id, record in sorted(rights.items()):
        folder = root / dataset_id
        source = json.loads((folder / "source.json").read_text(encoding="utf-8"))
        path = folder / "LICENSE.md"
        notice = render(source, record)
        if args.check:
            if not path.is_file() or path.read_text(encoding="utf-8") != notice:
                stale.append(dataset_id)
        else:
            path.write_text(notice, encoding="utf-8")
    if stale:
        parser.exit(1, "Stale data licence notices: " + ", ".join(stale) + "\n")


if __name__ == "__main__":
    main()
