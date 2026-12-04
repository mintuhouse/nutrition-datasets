"""Shared entry point for source-local download, refresh and conversion scripts."""

from pathlib import Path
import sys


def main(entry_point, args):
    entry = Path(entry_point).resolve()
    source = entry.parent
    sys.path.insert(0, str(source.parents[1] / "scripts"))

    if entry.stem == "convert":
        from convert import main as convert
        return convert([source.name, *args])

    if source.name == "usda_experimental_api":
        from special_sources import download_main
        return download_main(entry, refresh=entry.stem == "refresh", argv=args)

    from refresh import main as refresh
    request = [source.name]
    if entry.stem == "download":
        request.append("fetch")
    request.extend(args)
    if not any(arg == "--dest" or arg.startswith("--dest=") for arg in args):
        request.extend(("--dest", str(source / "raw")))
    return refresh(request)
