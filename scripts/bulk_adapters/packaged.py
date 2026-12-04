"""Read the CodeJet, FoodRepo and Food Info publisher releases."""

import itertools
import json
import sqlite3
import tempfile
from pathlib import Path
import zipfile

from .common import archived_csv, number, observation, sqlite_zip


def grouped(cursor):
    """Consume child rows alongside the parent in key order, surfacing any orphan."""
    groups = itertools.groupby(cursor, key=lambda row: row[0])
    pending = next(groups, None)

    def take(identifier):
        nonlocal pending
        if pending is None or pending[0] > identifier:
            return []
        if pending[0] < identifier:
            raise ValueError("Found a related row without its parent food")
        children = [row[1:] for row in pending[1]]
        pending = next(groups, None)
        return children

    def finish():
        if pending is not None:
            raise ValueError("Found trailing child rows without a parent food")

    return take, finish


def codejet(dataset_id, path, meta):
    url = meta["download_url"]
    keys = ("n1008", "n1003", "n1005", "n1004")
    if dataset_id == "codejet-curation":
        raw = json.loads(path.read_bytes())
        nutrients = raw["nutrients"]
        yield observation(
            1,
            raw,
            url,
            raw["barcode"],
            raw["name"],
            raw["barcode"],
            "per 100, unit unspecified",
            *(nutrients.get(k[1:]) for k in keys),
        )
        return
    with sqlite_zip(path) as db:
        cur = db.execute("SELECT * FROM foods ORDER BY id")
        cols = [column[0] for column in cur.description]
        pos = {name: i for i, name in enumerate(cols)}
        meta.setdefault("source_metadata", {}).update(
            payload_columns={
                "food": cols,
                "extra_nutrients": ["nutrient", "per100"],
                "portions": ["description", "grams"],
            },
            meta=dict(db.execute("SELECT * FROM meta")),
        )
        extra, end_extra = grouped(
            db.execute(
                "SELECT food_id,nutrient,per100 FROM food_nutrients_extra ORDER BY food_id,nutrient"
            )
        )
        portions, end_portions = grouped(
            db.execute(
                "SELECT food_id,description,grams FROM portions ORDER BY food_id,rowid"
            )
        )
        for ordinal, row in enumerate(cur, 1):
            fid, barcode, name, upstream, sid = (
                row[pos[k]] for k in ("id", "barcode", "name", "source", "source_id")
            )
            if upstream == "off":
                link = "https://world.openfoodfacts.org/product/" + sid
            elif upstream.startswith("usda_"):
                link = f"https://fdc.nal.usda.gov/food-details/{sid}/nutrients"
            elif upstream == "community":
                link = f"https://github.com/CodeJetNet/food-data/blob/{meta['version']}/community/products/{sid}.json"
            else:
                link = url
            raw = {
                "food": row,
                "extra_nutrients": extra(fid),
                "portions": portions(fid),
            }
            basis = (
                "100 g"
                if upstream in {"usda_fndds", "usda_sr", "usda_foundation"}
                else "per 100, unit unspecified"
            )
            yield observation(
                ordinal,
                raw,
                link,
                sid,
                name,
                barcode,
                basis,
                *(row[pos[k]] for k in keys),
            )
        end_extra()
        end_portions()


def foodrepo(path):
    import ijson

    # Publisher archives hold a single JSON array. Retain every member in array order.
    with path.open("rb") as file:
        for i, raw in enumerate(ijson.items(file, "item", use_float=True), 1):
            food = raw["data"]
            attrs = food["attributes"]
            nutrients = {r["name"]: r for r in attrs.get("nutrients") or []}

            def quantity(name, unit):
                n = nutrients.get(name, {})
                return (
                    n.get("per-hundred") if str(n.get("unit")).lower() == unit else None
                )

            unit = attrs.get("unit")
            basis = {"g": "100 g", "ml": "100 mL", "mL": "100 mL"}.get(unit)
            yield observation(
                i,
                raw,
                f"https://www.foodrepo.org/ch/products/{food['id']}",
                food["id"],
                attrs.get("name"),
                attrs.get("barcode"),
                basis,
                quantity("Energy (kCal)", "kcal"),
                quantity("Protein", "g"),
                quantity("Carbohydrates", "g"),
                quantity("Fat", "g"),
            )


def foodinfo(path):
    """Use a disk-backed nutrient join, retaining each publisher child ordinal."""
    with zipfile.ZipFile(path) as archive, tempfile.TemporaryDirectory() as temp:
        conn = sqlite3.connect(Path(temp) / "related.sqlite")
        try:
            conn.execute("CREATE TABLE child(food TEXT, ordinal INTEGER, raw TEXT)")
            with archived_csv(archive, "food_nutrients.csv") as nutrients:
                required = ["food_id", "nutrient_name", "unit", "amount_per_100g"]
                if nutrients.fieldnames != required:
                    raise ValueError(
                        "Food Info nutrient headers changed, inspect before projecting amounts"
                    )
                conn.executemany(
                    "INSERT INTO child VALUES(?,?,?)",
                    (
                        (
                            row["food_id"],
                            i,
                            json.dumps([i, *row.values()], ensure_ascii=False),
                        )
                        for i, row in enumerate(nutrients, 1)
                    ),
                )
            conn.execute("CREATE INDEX by_food ON child(food,ordinal)")
            with archived_csv(archive, "foods.csv") as foods:
                for i, food in enumerate(foods, 1):
                    identifier = food["food_id"]
                    related = [
                        json.loads(raw)
                        for (raw,) in conn.execute(
                            "SELECT raw FROM child WHERE food=? ORDER BY ordinal",
                            (identifier,),
                        )
                    ]
                    conn.execute("DELETE FROM child WHERE food=?", (identifier,))
                    selected = {
                        (r[2], r[3]): number(r[4])
                        for r in related
                        if r[4] not in ("", "NA")
                    }
                    link = "https://api.food-info.org/api/v1/foods/" + identifier
                    raw = {
                        "foods_csv": food,
                        "food_nutrients_csv": related,
                        "food_nutrients_columns": ["ordinal", *required],
                        "food_info_url": link,
                    }
                    if food["source_database"] == "USDA FoodData Central":
                        link = f"https://fdc.nal.usda.gov/food-details/{identifier}/nutrients"
                    yield observation(
                        i,
                        raw,
                        link,
                        identifier,
                        food["food_name"],
                        basis="100 g",
                        kcal=selected.get(("Energy", "KCAL")),
                        protein_g=selected.get(("Protein", "G")),
                        carbs_g=selected.get(("Carbohydrate, by difference", "G")),
                        fat_g=selected.get(("Total lipid (fat)", "G")),
                    )
            if conn.execute("SELECT 1 FROM child LIMIT 1").fetchone() is not None:
                raise ValueError(
                    "Food Info contains nutrient rows without an associated food"
                )
        finally:
            conn.close()
