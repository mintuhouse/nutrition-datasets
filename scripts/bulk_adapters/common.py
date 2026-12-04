"""Helpers shared by the readers for published nutrition collections."""

from contextlib import contextmanager
import csv
import io
import math
from pathlib import Path
import shutil
import sqlite3
import tempfile
import zipfile


def number(value):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def observation(
    ordinal,
    raw,
    url,
    source_id=None,
    name=None,
    barcode=None,
    basis=None,
    kcal=None,
    protein_g=None,
    carbs_g=None,
    fat_g=None,
):
    if not url:
        raise ValueError("A publisher record or download URL is required")
    return {
        "source_row": ordinal,
        "source_id": str(source_id) if source_id is not None else None,
        "name": str(name) if name is not None else None,
        "barcode": str(barcode) if barcode is not None else None,
        "record_url": url,
        "basis": basis,
        "kcal": number(kcal),
        "protein_g": number(protein_g),
        "carbs_g": number(carbs_g),
        "fat_g": number(fat_g),
    }, raw


@contextmanager
def csv_rows(path, delimiter=","):
    with path.open(encoding="utf-8-sig", newline="") as file:
        yield csv.DictReader(file, delimiter=delimiter)


def member(archive, name):
    matches = [entry for entry in archive.namelist() if Path(entry).name == name]
    if len(matches) != 1:
        raise ValueError(
            f"Expected exactly one archive member named {name}, found {len(matches)}"
        )
    return matches[0]


@contextmanager
def archived_csv(archive, name):
    with (
        archive.open(member(archive, name)) as buf,
        io.TextIOWrapper(buf, encoding="utf-8-sig", newline="") as f,
    ):
        yield csv.DictReader(f)


@contextmanager
def sqlite_zip(path):
    with zipfile.ZipFile(path) as archive, tempfile.TemporaryDirectory() as folder:
        files = [entry for entry in archive.infolist() if not entry.is_dir()]
        if len(files) != 1:
            raise ValueError(f"Expected one SQLite file in {path}")
        target = Path(folder) / "source.sqlite"
        with target.open("wb") as dst, archive.open(files[0]) as src:
            shutil.copyfileobj(src, dst)
        db = sqlite3.connect(f"{target.as_uri()}?mode=ro&immutable=1", uri=True)
        try:
            db.execute("PRAGMA trusted_schema=OFF")
            yield db
        finally:
            db.close()
