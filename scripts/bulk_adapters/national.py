"""Read the original national food composition files, including label and reference tables."""

from collections import defaultdict
from contextlib import closing, contextmanager
import csv
import hashlib
import io
import json
import sqlite3
import unicodedata
from urllib.parse import quote
import xml.etree.ElementTree as ET
import zipfile

from openpyxl import load_workbook

from .common import member, observation

SWISS_API = "https://api.webapp.prod.blv.foodcase-services.com/BLV_WebApp_WS/webresources/BLV-api"
SWEDISH_API = "https://dataportal.livsmedelsverket.se/livsmedel/api/v1/livsmedel"
CANADIAN_FOOD_NAMES = (
    "https://open.canada.ca/data/dataset/1b6139bd-ed7e-4043-bc28-ff00e10f3109/"
    "resource/e1ffee62-58cb-4e3e-b359-115c658388ad/download/food_name.csv"
)
SWISS_COLUMNS = {
    "en": (
        "Name",
        "Matrix unit",
        "Energy, kilocalories (kcal)",
        "Protein (g)",
        "Carbohydrates, available (g)",
        "Fat, total (g)",
    ),
    "de": (
        "Name",
        "Bezugseinheit",
        "Energie, Kilokalorien (kcal)",
        "Protein (g)",
        "Kohlenhydrate, verfügbar (g)",
        "Fett, total (g)",
    ),
    "fr": (
        "Nom",
        "Unité de matrice",
        "Energie, kilocalories (kcal)",
        "Protéines (g)",
        "Glucides, disponibles (g)",
        "Lipides, totaux (g)",
    ),
    "it": (
        "Nome",
        "Unità di riferimento",
        "Energia, kilocalorie (kcal)",
        "Proteine (g)",
        "Glucidi, disponibili (g)",
        "Lipidi, totali (g)",
    ),
}
SWEDISH_COLUMNS = {
    "en": (
        "Food Number",
        "Food Name",
        "Energy (kcal)",
        "Protein (g)",
        "Carbohydrates, available (g)",
        "Fat, total (g)",
    ),
    "sv": (
        "Livsmedelsnummer",
        "Livsmedelsnamn",
        "Energi (kcal)",
        "Protein (g)",
        "Kolhydrater, tillgängliga (g)",
        "Fett, totalt (g)",
    ),
}
CIQUAL_COLUMNS = (
    "alim_code",
    "alim_nom_fr",
    "Energie, Règlement UE N° 1169 2011 (kcal 100 g)",
    "Protéines, N x facteur de Jones (g 100 g)",
    "Glucides (g 100 g)",
    "Lipides (g 100 g)",
)


def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def decimal(value):
    return value.replace(",", ".") if isinstance(value, str) else value


def columns(headers, names):
    def normalize(label):
        # FSVO's French branded and generic sheets use Énergie and Energie.
        text = unicodedata.normalize("NFKD", " ".join(str(label).split()))
        return "".join(char for char in text if not unicodedata.combining(char))

    normalized = [normalize(cell) for cell in headers]
    return [normalized.index(normalize(name)) for name in names]


def present_rows(rows):
    return [list(row) for row in rows if any(cell not in (None, "") for cell in row)]


@contextmanager
def workbook(path):
    # Some publishers send XLSX bytes from endpoints without an XLSX extension.
    with (
        path.open("rb") as stream,
        closing(load_workbook(stream, read_only=True)) as book,
    ):
        yield book


def local_url(metadata, key, fallback):
    return metadata.get("input_urls", {}).get(key, fallback)


def swiss(key, inputs, metadata):
    language = key.rsplit("_", 1)[1]
    api_ids = {}
    for food in json.loads(inputs["swiss-food-api-crosswalk"].read_bytes()):
        source_id, api_id = str(food["foodid"]), str(food["id"])
        if source_id in api_ids and api_ids[source_id] != api_id:
            raise ValueError(f"Ambiguous Swiss record URL for {source_id}")
        api_ids[source_id] = api_id

    extra = metadata.setdefault("source_metadata", {})
    sheets, dictionaries = {}, {}
    extra.update(
        language=language,
        sha256=digest(inputs[key]),
        sheets=sheets,
        dictionaries=dictionaries,
        record_url_api_mapping=local_url(
            metadata,
            "swiss-food-api-crosswalk",
            SWISS_API + "/foods?limit=10000&lang=en",
        ),
    )
    count = 0
    with workbook(inputs[key]) as book:
        if len(book.worksheets) < 2:
            raise ValueError("Expected the Swiss generic and branded food sheets")
        for n, sheet in enumerate(book.worksheets):
            rows = iter(sheet.values)
            title = next(rows)[0]
            next(rows)
            header = list(next(rows))
            sheets[sheet.title] = {"title": title, "headers": header}
            if n >= 2:
                dictionaries[sheet.title] = present_rows(rows)
                continue
            id_col, name_col, unit_col, *nutrient_cols = columns(
                header, ("ID", *SWISS_COLUMNS[language])
            )
            for line, row in enumerate(rows, 4):
                source_id = row[id_col]
                if source_id is None:
                    continue
                count += 1
                api_id = api_ids.get(str(source_id))
                url = (
                    f"{SWISS_API}/food/{quote(api_id, safe='')}?lang={language}"
                    if api_id
                    else metadata["download_url"]
                )
                unit = str(row[unit_col]).lower().replace(" ", "")
                basis = (
                    "100mL" if "100ml" in unit else "100g" if "100g" in unit else None
                )
                raw = {"sheet": sheet.title, "excel_row": line, "cells": list(row)}
                yield observation(
                    count,
                    raw,
                    url,
                    source_id,
                    row[name_col],
                    None,
                    basis,
                    *(decimal(row[i]) for i in nutrient_cols),
                )


def swedish(key, inputs, metadata):
    language = key.rsplit("_", 1)[1]
    api_rows = {}
    for item in json.loads(inputs[key + "-api"].read_bytes())["livsmedel"]:
        food_id = str(item["nummer"])
        if food_id in api_rows:
            raise ValueError(f"Ambiguous Swedish API record {food_id}")
        api_rows[food_id] = item
    lang = 1 if language == "sv" else 2
    seen = set()
    with workbook(inputs[key]) as book:
        rows = iter(book.worksheets[0].values)
        title, basis, header = next(rows)[0], next(rows)[0], list(next(rows))
        metadata.setdefault("source_metadata", {}).update(
            language=language,
            title=title,
            matrix_text=basis,
            headers=header,
            sha256=digest(inputs[key]),
            food_api_url=local_url(
                metadata, key + "-api", f"{SWEDISH_API}?limit=5000&sprak={lang}"
            ),
        )
        id_col, name_col, *nutrient_cols = columns(header, SWEDISH_COLUMNS[language])
        count = 0
        for line, row in enumerate(rows, 4):
            if row[id_col] is None:
                continue
            count += 1
            food_id = str(row[id_col])
            if food_id not in api_rows:
                raise ValueError(
                    f"Missing Swedish API entry for spreadsheet food {food_id}"
                )
            seen.add(food_id)
            raw = {"excel_row": line, "cells": list(row), "api_food": api_rows[food_id]}
            yield observation(
                count,
                raw,
                f"{SWEDISH_API}/{quote(food_id, safe='')}?sprak={lang}",
                food_id,
                row[name_col],
                None,
                "100g",
                *(decimal(row[i]) for i in nutrient_cols),
            )
    if len(api_rows) != len(seen):
        raise ValueError("Swedish workbook and API contain different food IDs")


def german(key, inputs, metadata):
    with zipfile.ZipFile(inputs[key]) as archive:
        (data,) = [
            name
            for name in archive.namelist()
            if "Daten" in name and name.endswith(".xlsx")
        ]
        (components,) = [
            name
            for name in archive.namelist()
            if "Components" in name and name.endswith(".xlsx")
        ]
        with (
            archive.open(components) as member_file,
            closing(load_workbook(member_file, read_only=True)) as book,
        ):
            dictionary = present_rows(book.worksheets[0].values)
        with (
            archive.open(data) as member_file,
            closing(load_workbook(member_file, read_only=True)) as book,
        ):
            sheet = book.worksheets[0]
            rows = iter(sheet.values)
            header = list(next(rows))
            metadata.setdefault("source_metadata", {}).update(
                sha256=digest(inputs[key]),
                sheet=sheet.title,
                archive_member=data,
                components_member=components,
                components_with_header=dictionary,
                headers=header,
            )
            id_col, name_col = columns(header, ("BLS Code", "Lebensmittelbezeichnung"))
            nutrient_cols = {
                h.split()[0]: i
                for i, h in enumerate(header)
                if isinstance(h, str) and "/100g]" in h
            }
            for line, row in enumerate(rows, 2):
                if row[id_col] is None:
                    raise ValueError(f"Missing BLS food ID at sheet row {line}")
                raw = {"excel_row": line, "cells": list(row)}
                yield observation(
                    line - 1,
                    raw,
                    metadata["homepage_url"],
                    row[id_col],
                    row[name_col],
                    None,
                    "100g",
                    *(
                        decimal(row[nutrient_cols[k]])
                        for k in ("ENERCC", "PROT625", "CHO", "FAT")
                    ),
                )


def csv_member(archive, basename):
    with (
        archive.open(member(archive, basename + ".csv")) as stream,
        io.TextIOWrapper(stream, encoding="utf-8-sig", newline="") as text,
    ):
        yield from csv.DictReader(text)


@contextmanager
def joined_observations(streams):
    # Keep source order and repeating nutrient measurements while bounding RAM on large releases.
    with closing(sqlite3.connect("")) as db:
        db.execute("CREATE TABLE parts(kind TEXT, food TEXT, raw TEXT)")
        db.execute("CREATE TABLE foods(food TEXT PRIMARY KEY)")
        for kind, rows in streams.items():
            db.executemany(
                "INSERT INTO parts VALUES(?,?,?)",
                (
                    (kind, str(food), json.dumps(row, ensure_ascii=False))
                    for food, row in rows
                ),
            )
        db.execute("CREATE INDEX ix_parts ON parts(food)")

        def lookup(food):
            db.execute("INSERT OR IGNORE INTO foods VALUES(?)", (food,))
            result = defaultdict(list)
            for kind, raw in db.execute(
                "SELECT kind,raw FROM parts WHERE food=? ORDER BY rowid", (food,)
            ):
                result[kind].append(json.loads(raw))
            return result

        yield lookup
        orphan = db.execute(
            "SELECT food FROM parts WHERE NOT EXISTS (SELECT 1 FROM foods WHERE foods.food=parts.food) LIMIT 1"
        ).fetchone()
        if orphan:
            raise ValueError(
                f"Publisher measurement references missing food {orphan[0]}"
            )


def canadian(key, inputs, metadata):
    with zipfile.ZipFile(inputs[key]) as archive:
        names = [
            "Food_Source",
            "Measure_Name",
            "Measure_Type",
            "Nutrient_Name",
            "Nutrient_Source",
            "CNF_Food_Group",
        ]
        extra = metadata.setdefault("source_metadata", {})
        extra.update(
            sha256=digest(inputs[key]),
            dictionaries={name: list(csv_member(archive, name)) for name in names},
        )
        # The 2026 portal has a stable resource for the master food names. For
        # later releases, use the exact new ZIP until a release-specific URL is provided.
        fallback = (
            CANADIAN_FOOD_NAMES
            if metadata.get("version") == "2026"
            else metadata["download_url"]
        )
        url = extra.get("resource_urls", {}).get("food name", fallback)

        def keyed(table):
            for row in csv_member(archive, table):
                yield row["Food_Code"], row

        with joined_observations(
            {
                "nutrients": keyed("Nutrient_Amount"),
                "measures": keyed("Measure_Weight_Conversion"),
            }
        ) as lookup:
            for count, food in enumerate(csv_member(archive, "Food_Name"), 1):
                source_id = food["Food_Code"]
                parts = lookup(source_id)
                nutrients = parts["nutrients"]
                raw = {
                    "food_name": food,
                    "nutrient_amount": nutrients,
                    "measure_weight_conversion": parts["measures"],
                }
                values = {n["Nutrient_Code"]: n["Nutrient_Amount"] for n in nutrients}
                yield observation(
                    count,
                    raw,
                    url,
                    source_id,
                    food["Food_Description_EN"],
                    None,
                    "100g",
                    *(decimal(values.get(c)) for c in ("208", "203", "205", "204")),
                )


def ciqual_sheet(key, inputs, metadata):
    with workbook(inputs[key]) as book:
        rows = iter(book.worksheets[0].values)
        header = list(next(rows))
        metadata.setdefault("source_metadata", {}).update(
            sha256=digest(inputs[key]),
            headers=header,
            infOODS_codes=present_rows(book.worksheets[1].values),
        )
        id_col, name_col, *nutrient_cols = columns(header, CIQUAL_COLUMNS)
        for line, row in enumerate(rows, 2):
            raw = {"excel_row": line, "cells": list(row)}
            yield observation(
                line - 1,
                raw,
                metadata["download_url"],
                row[id_col],
                row[name_col],
                None,
                "100g",
                *(decimal(row[i]) for i in nutrient_cols),
            )


def xml_rows(path):
    with path.open("rb") as handle:
        events = ET.iterparse(handle, events=("start", "end"))
        _, root = next(events)
        depth = 1
        for event, el in events:
            if event == "start":
                depth += 1
                continue
            if depth == 2:
                yield {
                    c.tag: {
                        "text": (c.text or "").strip(),
                        "attributes": dict(c.attrib),
                    }
                    if c.attrib
                    else (c.text or "").strip()
                    for c in el
                }
                root.clear()
            depth -= 1


def ciqual_xml(key, inputs, metadata):
    extra = metadata.setdefault("source_metadata", {})
    extra.update(
        sha256_composition=digest(inputs[key]),
        dictionaries={
            name: list(xml_rows(inputs["ciqual-2025-" + name]))
            for name in ("alim_grp", "sources", "const")
        },
    )
    url = local_url(
        metadata,
        "ciqual-2025-alim",
        "https://entrepot.recherche.data.gouv.fr/api/access/datafile/666252",
    )
    measurements = ((r["alim_code"], r) for r in xml_rows(inputs[key]))
    with joined_observations({"nutrients": measurements}) as lookup:
        for count, food in enumerate(xml_rows(inputs["ciqual-2025-alim"]), 1):
            source_id = food["alim_code"]
            nutrients = lookup(source_id)["nutrients"]
            values = {n["const_code"]: n.get("teneur") for n in nutrients}
            raw = {"food": food, "nutrient_observations": nutrients}
            yield observation(
                count,
                raw,
                url,
                source_id,
                food["alim_nom_fr"],
                None,
                "100g",
                *(decimal(values.get(c)) for c in ("328", "25000", "31000", "40000")),
            )


def read(dataset_id, inputs, metadata):
    if dataset_id.startswith("swiss_71_"):
        return swiss(dataset_id, inputs, metadata)
    if dataset_id.startswith("swedish_food_agency_"):
        return swedish(dataset_id, inputs, metadata)
    reader = {
        "german_bls_4_0": german,
        "canadian_nutrient_file_2026": canadian,
        "ciqual_2025_spreadsheet": ciqual_sheet,
        "ciqual_2025_xml": ciqual_xml,
    }[dataset_id]
    return reader(dataset_id, inputs, metadata)
