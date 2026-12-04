"""Stream the official Open Food Facts TSV and USDA FoodData Central distributions."""

import csv
import gzip
import hashlib
import io
import itertools
import json
import sqlite3
import tempfile
import zipfile
import zlib
from collections import Counter
from contextlib import closing
from pathlib import Path
from urllib.parse import quote

import ijson

from .common import member, number, observation


FDC_DETAIL = "https://fdc.nal.usda.gov/fdc-app.html#/food-details/{}/nutrients"
FDC_TERMS = "https://fdc.nal.usda.gov/api-guide/"
ENERGY_IDS = ("1008", "2047", "2048")
MACRO_IDS = {*ENERGY_IDS, "1003", "1005", "1004"}
LEGACY_IDS = {"208": "1008", "203": "1003", "204": "1004", "205": "1005"}
METRIC_BASIS = {"g": "per 100 g", "ml": "per 100 mL"}
NONBRANDED_CSV = {"foundation_food", "sr_legacy_food", "survey_fndds_food"}
JSON_COLLECTIONS = {"usda_branded_json", "usda_sr_json", "usda_foundation_json", "usda_fndds_json"}


def sha256(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def off_world(path, metadata):
    source = metadata.setdefault("source_metadata", {})
    keys = ("code", "url", "product_name", "energy-kcal_100g", "proteins_100g", "carbohydrates_100g", "fat_100g")
    count = 0
    with gzip.open(path, "rb") as stream:
        header = stream.readline()
        if not header.endswith(b"\n"):
            raise ValueError("Open Food Facts TSV requires a header ending in LF or CRLF")
        columns = header.removesuffix(b"\n").removesuffix(b"\r").decode("utf-8").split("\t")
        if len(columns) != len(set(columns)):
            raise ValueError("Open Food Facts TSV repeats a column name")
        positions = [columns.index(key) for key in keys]
        source.update(columns=columns, columns_count=len(columns), encoding="UTF-8", delimiter="tab",
                      header_terminator="CRLF" if header.endswith(b"\r\n") else "LF")
        digest = hashlib.sha256(header)
        byte_count = len(header)
        for count, line in enumerate(stream, 1):
            digest.update(line)
            byte_count += len(line)
            cells = line.removesuffix(b"\n").removesuffix(b"\r").split(b"\t")
            if len(cells) != len(columns):
                raise ValueError(f"Open Food Facts row {count} has {len(cells)} fields; expected {len(columns)}")
            code, url, name, *values = [cells[index].decode("utf-8", errors="replace") or None for index in positions]
            if not url:
                url = "https://world.openfoodfacts.org/product/" + quote(code, safe="") if code else metadata["download_url"]
            yield observation(count, line, url, code, name, code, "100g_or_100ml" if any(values) else None, *values)
        source.update(sha256_decompressed=digest.hexdigest(), decompressed_bytes=byte_count, data_rows=count,
                      sha256_gzip=sha256(path), downloaded_gzip_bytes=path.stat().st_size, irregular_width_rows=0)


def macros(values):
    kcal = next((values[key] for key in ENERGY_IDS if key in values), None)
    return kcal, values.get("1003"), values.get("1005"), values.get("1004")


def json_macros(food):
    values = {}
    for entry in food.get("foodNutrients", []):
        nutrient = entry.get("nutrient", {})
        key = str(nutrient.get("id", ""))
        if key not in MACRO_IDS:
            legacy = str(nutrient.get("number", ""))
            unit = str(nutrient.get("unitName", "")).lower()
            if legacy not in LEGACY_IDS or unit != ("kcal" if legacy == "208" else "g"):
                continue
            key = LEGACY_IDS[legacy]
        amount = number(entry.get("amount"))
        if amount is not None:
            values[key] = amount
    return macros(values)


def food_objects(stream):
    """Enumerate one named USDA array, including multiline objects and any JSON whitespace."""
    events = iter(ijson.parse(stream, use_float=True))
    if next(events, None) != ("", "start_map", None):
        raise ValueError("Expected a USDA JSON object containing a food array")
    field = next(events, None)
    if not field or field[:2] != ("", "map_key"):
        raise ValueError("Missing USDA food collection")
    key = field[2]
    if next(events, None) != (key, "start_array", None):
        raise ValueError(f"USDA collection {key} is not an array")

    def one_collection():
        for prefix, event, value in events:
            if (prefix, event) == ("", "map_key"):
                raise ValueError("Unexpected additional USDA collection in the JSON wrapper")
            yield prefix, event, value

    yield from ijson.items(one_collection(), f"{key}.item")


def usda_json(path, metadata):
    source = metadata.setdefault("source_metadata", {})
    with zipfile.ZipFile(path) as archive:
        members = [m for m in archive.infolist() if not m.is_dir() and m.filename.lower().endswith(".json")]
        if len(members) != 1:
            raise ValueError("Expected exactly one USDA JSON member")
        entry = members[0]
        source.update(member=entry.filename, member_uncompressed_bytes=entry.file_size,
                      member_crc32=f"{entry.CRC:08x}", archive_sha256=sha256(path), license_url=FDC_TERMS)
        with archive.open(entry) as stream:
            for ordinal, food in enumerate(food_objects(stream), 1):
                if not isinstance(food, dict) or food.get("fdcId") in (None, ""):
                    raise ValueError(f"USDA JSON food {ordinal} is missing its FDC ID")
                food_type = food.get("dataType")
                basis = None if food_type == "Experimental" else "per 100 g"
                if food_type == "Branded":
                    basis = METRIC_BASIS.get(str(food.get("servingSizeUnit", "")).lower())
                fid = str(food["fdcId"])
                yield observation(ordinal, food, FDC_DETAIL.format(fid), fid, food.get("description"),
                                  food.get("gtinUpc"), basis, *json_macros(food))


def csv_stream(archive, member_name):
    return io.TextIOWrapper(archive.open(member_name), encoding="utf-8-sig", newline="")


def csv_header(reader, required, entry):
    header = next(reader, None)
    if not header or len(header) != len(set(header)) or not set(required).issubset(header):
        raise ValueError(f"Missing or ambiguous USDA columns in {entry}")
    return header


def checked_rows(reader, header, entry):
    for ordinal, cells in enumerate(reader, 1):
        if len(cells) != len(header):
            raise ValueError(f"{entry} row {ordinal} has {len(cells)} fields; expected {len(header)}")
        yield cells


def index_relations(archive, db, relation, required):
    csv_name = f"{relation}.csv"
    entry = member(archive, csv_name)
    row_count = groups = 0
    with csv_stream(archive, entry) as stream:
        reader = csv.reader(stream)
        header = csv_header(reader, required, entry)
        id_pos = header.index("fdc_id")
        for fid, run in itertools.groupby(checked_rows(reader, header, entry), key=lambda row: row[id_pos]):
            if not fid:
                raise ValueError(f"USDA {csv_name} has an empty fdc_id")
            group = list(run)
            blob = zlib.compress(json.dumps(group, ensure_ascii=False, separators=(",", ":")).encode(), 1)
            db.execute("INSERT INTO child_groups VALUES (?, ?, ?, ?)", (relation, fid, row_count + 1, blob))
            groups += 1
            row_count += len(group)
    return {"columns": header, "source_member": entry, "rows": row_count, "groups": groups}


def matching_groups(db, relation, fid):
    sql = "SELECT ordinal, packed FROM child_groups WHERE relation=? AND fdc_id=? ORDER BY ordinal"
    return [[ordinal, json.loads(zlib.decompress(blob))] for ordinal, blob in db.execute(sql, (relation, fid))]


def csv_macros(groups, columns, data_type):
    nutrient, value = columns.index("nutrient_id"), columns.index("amount")
    values = {}
    for _, rows in groups:
        for cells in rows:
            key = cells[nutrient]
            if data_type == "survey_fndds_food":
                key = LEGACY_IDS.get(key, key)
            if key in MACRO_IDS and key not in values:
                amount = number(cells[value])
                if amount is not None:
                    values[key] = amount
    return macros(values)


def usda_csv(path, metadata):
    source = metadata.setdefault("source_metadata", {})
    # Tables need not be ordered by FDC ID. A temporary disk index retains separated runs,
    # duplicate child rows, and the original ordinal of every run without retaining the ZIP in RAM.
    with zipfile.ZipFile(path) as archive, tempfile.TemporaryDirectory() as tmp:
        with closing(sqlite3.connect(str(Path(tmp) / "relations.sqlite"))) as cache:
            cache.executescript("""
                PRAGMA journal_mode=OFF;
                PRAGMA synchronous=OFF;
                CREATE TABLE child_groups (
                    relation TEXT, fdc_id TEXT, ordinal INTEGER, packed BLOB,
                    PRIMARY KEY (relation, fdc_id, ordinal)
                ) WITHOUT ROWID;
            """)
            brand = index_relations(archive, cache, "branded_food", ("fdc_id", "gtin_upc", "serving_size_unit"))
            nutrient = index_relations(archive, cache, "food_nutrient", ("fdc_id", "nutrient_id", "amount"))
            cache.commit()
            entry = member(archive, "food.csv")
            source.update(archive_file=path.name, archive_sha256=sha256(path), master_source_file=entry,
                          indexed_children={"branded_food.csv": brand, "food_nutrient.csv": nutrient},
                          files={m.filename: {"bytes": m.file_size, "crc32": f"{m.CRC:08x}"} for m in archive.infolist()},
                          license_url=FDC_TERMS)
            food_classes = Counter()
            with csv_stream(archive, entry) as stream:
                reader = csv.reader(stream)
                header = csv_header(reader, ("fdc_id", "data_type", "description"), entry)
                for ordinal, cells in enumerate(checked_rows(reader, header, entry), 1):
                    food = dict(zip(header, cells, strict=True))
                    fid, data_type = food["fdc_id"], food["data_type"]
                    if not fid:
                        raise ValueError(f"USDA master row {ordinal} is missing its FDC ID")
                    food_classes[data_type] += 1
                    raw = {"food.csv": food}
                    brands = matching_groups(cache, "branded_food", fid)
                    barcode = None
                    basis = "per 100 g" if data_type in NONBRANDED_CSV else None
                    if brands:
                        raw["branded_food.csv"] = brands
                        first = dict(zip(brand["columns"], brands[0][1][0], strict=True))
                        barcode = first["gtin_upc"] or None
                        basis = METRIC_BASIS.get(first["serving_size_unit"].lower())
                    nutrients = matching_groups(cache, "food_nutrient", fid)
                    if nutrients:
                        raw["food_nutrient.csv"] = nutrients
                    yield observation(ordinal, raw, FDC_DETAIL.format(fid), fid, food["description"] or None,
                                      barcode, basis, *csv_macros(nutrients, nutrient["columns"], data_type))
            source["expected_food_classes"] = dict(food_classes)


def read(dataset_id, inputs, metadata):
    path = inputs[dataset_id]
    if dataset_id == "off_world_tsv":
        yield from off_world(path, metadata)
    elif dataset_id == "usda_all_csv":
        yield from usda_csv(path, metadata)
    elif dataset_id in JSON_COLLECTIONS:
        yield from usda_json(path, metadata)
    else:
        raise ValueError(f"No USDA or Open Food Facts bulk reader for {dataset_id}")
