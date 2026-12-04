"""Source adapters for PackSense, Katori, Mendeley, Keetly and opennosh.

The caller verifies the upstream file checksums and supplies snapshot metadata.
Each adapter yields one (index fields, original record) pair per source occurrence.
"""

import csv
import json
import math
import re
from urllib.parse import quote, urlsplit

from index_schema import FIELDS


CSV_COLUMNS = {
    "packsense": (
        "code",
        "product_name",
        "nutrition_per",
        "energy_kcal",
        "proteins",
        "carbohydrates",
        "fat",
    ),
    "katori": (
        "dish",
        "slug",
        "preparation",
        "url",
        "kcal_per_100g",
        "protein_g_per_100g",
        "carbs_g_per_100g",
        "fat_g_per_100g",
    ),
    "mendeley": (
        "S.No",
        "Item name",
        "Calories_kcal",
        "Proteins_g",
        "Carbohydrates_g",
        "Total_Fat_g",
    ),
    "keetly": ("Barcode", "Name", "Nutrition facts", "Image url"),
}
FAMILIES = {
    "packsense_india": "packsense",
    "katori_india": "katori",
    "mendeley_india_packaged_1": "mendeley",
    "mendeley_india_packaged_2": "mendeley",
    "keetly_core_65": "keetly",
    "keetly_full_200": "keetly",
    "keetly_safeway_legacy": "keetly",
}
OPENNOSH = {
    "opennosh_common_fruits_foods",
    "opennosh_common_vegetarian_proteins_foods",
    "opennosh_gujarati_home_cooking_foods",
    "opennosh_indian_staples_north_foods",
    "opennosh_indian_sweets_haldirams_baklava_mix_dry_fruit_tart",
    "opennosh_indian_sweets_haldirams_orange_burfee",
    "opennosh_supplements_and_powders_foods",
}
SUPPORTED = FAMILIES.keys() | OPENNOSH


def http_url(value, fallback):
    if not isinstance(value, str):
        return fallback
    parts = urlsplit(value)
    return value if parts.scheme in {"http", "https"} and parts.hostname else fallback


def github_page(url):
    """Use GitHub's readable blob page when the input is a raw GitHub file."""
    parsed = urlsplit(url)
    path = parsed.path.strip("/").split("/", 3)
    if parsed.hostname == "raw.githubusercontent.com" and len(path) == 4:
        owner, repository, ref, file = path
        return f"https://github.com/{owner}/{repository}/blob/{ref}/{file}"
    return url


def yaml_object(path):
    # SafeLoader normally accepts a duplicate YAML key by discarding its earlier value.
    # The source snapshot must keep every supplied field or reject the input.
    import yaml

    class UniqueLoader(yaml.SafeLoader):
        def construct_mapping(self, node, deep=False):
            self.flatten_mapping(node)
            keys = [self.construct_object(key, deep=deep) for key, _ in node.value]
            if any(not isinstance(key, str) for key in keys) or len(keys) != len(
                set(keys)
            ):
                raise ValueError(
                    f"Duplicate or non-text YAML mapping key in {path.name}"
                )
            return super().construct_mapping(node, deep=deep)

    with path.open(encoding="utf-8-sig") as handle:
        return yaml.load(handle, Loader=UniqueLoader)


def prepare_metadata(dataset_id, inputs, dataset, artifacts):
    """Apply the actual input release, including opennosh's separate pack manifest."""
    items = {item["id"]: item for item in artifacts}
    primary = items[dataset_id]
    current = dict(dataset)
    current.update(
        homepage_url=primary["origin_url"],
        download_url=primary["download_url"],
        version=primary["source_version"],
        license=primary["license"],
    )
    source = {"artifact": primary["filename"], "sha256": primary["sha256"], "record_kind": "food"}
    if primary.get("license_url"):
        source["rights_url"] = primary["license_url"]
    if dataset_id in OPENNOSH:
        manifests = [key for key in inputs if items[key]["filename"] == "pack.yaml"]
        if len(manifests) != 1:
            raise ValueError(
                "Supply both the opennosh foods YAML and its same-release pack.yaml"
            )
        key = manifests[0]
        if items[key]["source_version"] != current["version"]:
            raise ValueError(
                "The opennosh foods file and pack manifest have different release IDs"
            )
        pack = yaml_object(inputs[key])
        if not isinstance(pack, dict) or not pack.get("license"):
            raise ValueError(
                "The opennosh pack manifest is missing its publisher licence"
            )
        source["pack_manifest"] = pack
        source["manifest_url"] = github_page(items[key]["download_url"])
        raw_url = urlsplit(primary["download_url"])
        if raw_url.hostname == "raw.githubusercontent.com":
            bits = raw_url.path.strip("/").split("/", 3)
            if len(bits) == 4:
                source["file_path"] = bits[3]
    elif dataset_id == "packsense_india":
        with inputs[dataset_id].open(newline="", encoding="utf-8-sig") as handle:
            source["input_fields"] = next(csv.reader(handle), [])
    current["source_metadata"] = source
    return current


def number(value):
    try:
        numeric = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return numeric if math.isfinite(numeric) else None


def nutrients(raw, keys):
    return {
        target: number(raw.get(source))
        for target, source in zip(FIELDS[6:], keys, strict=True)
    }


def csv_rows(path, family):
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle, strict=True)
        header = reader.fieldnames or []
        if "" in header or len(header) != len(set(header)):
            raise ValueError(f"Empty or duplicate CSV header in {path.name}")
        missing = set(CSV_COLUMNS[family]) - set(header)
        if missing:
            raise ValueError(
                f"{path.name} is missing required fields: {sorted(missing)}"
            )
        for row in reader:
            if None in row or None in row.values():
                raise ValueError(
                    f"CSV field count differs from its header near source line {reader.line_num}"
                )
            yield row


def keetly_fields(raw, file_url):
    try:
        facts = json.loads(raw["Nutrition facts"])
    except (TypeError, ValueError):
        facts = {}
    if not isinstance(facts, dict):
        facts = {}
    nutrients_g = {}
    for target, source in (
        ("protein_g", "protein"),
        ("carbs_g", "total_carbohydrate"),
        ("fat_g", "total_fat"),
    ):
        nutrients_g[target] = number(
            re.sub(r"\s*g$", "", str(facts.get(source)), flags=re.IGNORECASE)
        )
    return {
        "source_id": raw["Barcode"] or None,
        "barcode": raw["Barcode"] or None,
        "name": raw.get("Name") or None,
        "record_url": http_url(raw.get("source_url") or raw.get("Image url"), file_url),
        "basis": f"serving: {facts['serving_size']}"
        if facts.get("serving_size")
        else None,
        "kcal": number(facts.get("calories")),
        **nutrients_g,
    }


def csv_fields(raw, family, dataset):
    file_url = dataset["download_url"]
    if family == "keetly":
        return keetly_fields(raw, file_url)
    if family == "packsense":
        code = raw["code"]
        product_url = "https://world.openfoodfacts.org/product/" + quote(code, safe="")
        fields = {
            "source_id": code,
            "name": raw["product_name"] or None,
            "barcode": code,
            "record_url": product_url if code else file_url,
            "basis": raw["nutrition_per"] or None,
        }
    elif family == "katori":
        fields = {
            "source_id": raw["slug"],
            "name": f"{raw['dish']} ({raw['preparation']})",
            "record_url": http_url(raw["url"], file_url),
            "basis": "100g",
        }
    else:
        fields = {
            "source_id": raw["S.No"],
            "name": raw["Item name"] or None,
            "record_url": dataset["homepage_url"],
        }
    return fields | nutrients(raw, CSV_COLUMNS[family][-4:])


def iter_rows(dataset_id, inputs, dataset):
    """Yield one complete index mapping and untouched raw dictionary, in upstream order."""
    if dataset_id not in SUPPORTED:
        raise ValueError(f"No tracked-source adapter for {dataset_id!r}")
    path = inputs[dataset_id]
    empty = dict.fromkeys(FIELDS)
    if dataset_id in OPENNOSH:
        raw_rows = yaml_object(path)
        if not isinstance(raw_rows, list):
            raise ValueError("The opennosh foods YAML must contain a list")
        fallback = github_page(dataset["download_url"])
        for ordinal, raw in enumerate(raw_rows, 1):
            if not isinstance(raw, dict) or "slug" not in raw or "name" not in raw:
                raise ValueError(
                    f"Missing opennosh food identity at occurrence {ordinal}"
                )
            fields = {
                "source_row": ordinal,
                "source_id": raw["slug"],
                "name": raw["name"],
                "record_url": http_url(raw.get("source_uri"), fallback),
                "basis": "100g" if raw.get("basis") == "per_100g" else raw.get("basis"),
                **nutrients(
                    raw.get("nutrients") or {},
                    ("energy_kcal", "protein_g", "carbohydrate_g", "fat_g"),
                ),
            }
            yield empty | fields, raw
    else:
        family = FAMILIES[dataset_id]
        for ordinal, raw in enumerate(csv_rows(path, family), 1):
            yield (
                empty | csv_fields(raw, family, dataset) | {"source_row": ordinal},
                raw,
            )
