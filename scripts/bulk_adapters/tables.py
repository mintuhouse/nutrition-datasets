"""Read Swiss reference tables and meal observations."""

import csv

from .common import csv_rows, observation


def swiss_app(dataset_id, path, url):
    foodyou = dataset_id.startswith("foodyou")
    fields = (
        ("energy", "proteins", "carbohydrates", "fats")
        if foodyou
        else (
            "Energy, kilocalories (kcal)",
            "Protein (g)",
            "Carbohydrates, available (g)",
            "Fat, total (g)",
        )
    )
    with csv_rows(path, "," if foodyou else "§") as reader:
        for i, raw in enumerate(reader, 1):
            yield observation(
                i,
                raw,
                url,
                raw.get("ID"),
                raw["name" if foodyou else "Name_EN"] or None,
                raw.get("barcode") or None,
                None,
                *(raw.get(k) for k in fields),
            )


def nutrition5k(dataset_id, path, url):
    if dataset_id == "nutrition5k-ingredients":
        with csv_rows(path) as reader:
            for i, raw in enumerate(reader, 1):
                yield observation(
                    i,
                    raw,
                    f"{url}#row={i + 1}",
                    raw["id"],
                    raw["ingr"],
                    None,
                    "1 g",
                    *(raw[k] for k in ("cal/g", "protein(g)", "carb(g)", "fat(g)")),
                )
        return
    fields = (
        "ingredient_id",
        "name",
        "grams",
        "calories",
        "fat_g",
        "carbs_g",
        "protein_g",
    )
    header = (
        "dish_id",
        "total_calories",
        "total_mass_g",
        "total_fat_g",
        "total_carbs_g",
        "total_protein_g",
    )
    with path.open(encoding="utf-8-sig", newline="") as file:
        for i, values in enumerate(csv.reader(file), 1):
            if len(values) < 6 or (len(values) - 6) % 7:
                raise ValueError("Nutrition5k dish component columns changed")
            raw: dict[str, object] = dict(zip(header, values[:6], strict=True))
            raw["ingredients"] = [
                dict(zip(fields, values[k : k + 7], strict=True))
                for k in range(6, len(values), 7)
            ]
            raw["media_source_prefix"] = (
                f"gs://nutrition5k_dataset/nutrition5k_dataset/imagery/side_angles/{values[0]}/"
            )
            yield observation(
                i,
                raw,
                f"{url}#row={i}",
                values[0],
                values[0],
                None,
                "whole dish",
                values[1],
                values[5],
                values[4],
                values[3],
            )
