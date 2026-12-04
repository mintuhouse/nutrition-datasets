"""Dispatch publisher files to occurrence-preserving source-specific readers."""

from . import packaged, tables


def iter_rows(dataset_id, inputs, dataset):
    """Yield (search index fields, original payload) for every source occurrence."""
    if dataset_id.startswith(("usda_", "off_world_")):
        from . import usda_off

        yield from usda_off.read(dataset_id, inputs, dataset)
    elif dataset_id.startswith(
        (
            "canadian_nutrient_",
            "ciqual_",
            "german_bls_",
            "swedish_food_agency_",
            "swiss_71_",
        )
    ):
        from . import national

        yield from national.read(dataset_id, inputs, dataset)
    elif dataset_id.startswith("codejet-"):
        yield from packaged.codejet(dataset_id, inputs[dataset_id], dataset)
    elif dataset_id.startswith("foodrepo-"):
        yield from packaged.foodrepo(inputs[dataset_id])
    elif dataset_id == "foodinfo-harmonized-v1":
        yield from packaged.foodinfo(inputs[dataset_id])
    elif dataset_id.startswith("nutrition5k-"):
        yield from tables.nutrition5k(
            dataset_id, inputs[dataset_id], dataset["download_url"]
        )
    elif dataset_id.startswith(("energize_", "foodyou_")):
        yield from tables.swiss_app(
            dataset_id, inputs[dataset_id], dataset["download_url"]
        )
    else:
        raise ValueError(f"No bulk-file reader registered for {dataset_id!r}")
