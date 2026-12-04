# Nutrition datasets

Source-linked foods for offline nutrition lookups and commercial apps. The starter build retrieves **2,065 observations across 11 source entries**. Every row keeps its publisher, edition, units and source link. The [commercial-use catalogue](docs/COMMERCIAL-USE.md) lists 49 reviewed source entries, their pinned counts and license terms.

| Starter data | Occurrences | Terms |
|---|---:|---|
| [Katori Indian preparations](sources/katori_india/) | 128 | CC BY 4.0 |
| [Keetly independent product core](sources/keetly_core_65/) | 65 | CC0 1.0 |
| [Mendeley Indian packaged foods, file 1](sources/mendeley_india_packaged_1/) | 852 | CC BY 4.0 |
| [Mendeley Indian packaged foods, file 2](sources/mendeley_india_packaged_2/) | 852 | CC BY 4.0 |

The Mendeley files contain identical product observations, retained with separate source identities. Keetly contributes 65 indexed barcodes in the standard pack. The two Mendeley files do not carry indexed barcodes.

The standard pack also includes 168 opennosh observations under the contributor dedication and applicable source terms. The independent ODbL pack contains 25,209 PackSense India rows from the pinned publisher snapshot.

```sh
uv run python scripts/load_sqlite.py local/nutrition-odbl.sqlite --fetch --pack odbl --compact
```

## Browse or build

After the build, open Katori’s generated TSV under `sources/katori_india/data/rows/` or import it into a spreadsheet using Tab and UTF-8. Keep barcode columns as text. Search for Dal makhani and compare the home (108 kcal per 100 g), restaurant (142) and dhaba (171) rows. For a typical home preparation, the publisher reports 162 kcal per 150 g serving. Read the basis and evidence before scaling a nutrient amount.

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and run from the repository root.

```sh
uv sync --locked
uv run python scripts/load_sqlite.py local/nutrition.sqlite --fetch --compact
uv run python scripts/nutrition.py local/nutrition.sqlite search 'dal makhani'
uv run python scripts/nutrition.py local/nutrition.sqlite datasets
```

Git tracks the source URLs, licenses, checksums and build scripts. Downloads, converted shards and SQLite files stay local. Without `--fetch`, the loader builds offline from data you already converted. Choose a specific source with `--dataset ID`.

Query `food_index` or `provenance` with normal SQLite. The `barcode` subcommand takes exact text, and `show ID` returns the publisher payload. IDs in the local database can change across builds. Cite the dataset, version, source row, and link. An unknown quantity is distinct from a measured zero.

| Task | Guide |
|---|---|
| Open, export or rebuild a source | [SQLite and format guide](REBUILD.md) · [Text format](data/README.md) |
| Refresh a pinned publisher release | [Source workflow](sources/README.md) |
| Report a transcription error | [Correction workflow](CORRECTIONS.md) |
| Publish a rights-reviewed download | [Cloudflare staging and D1](docs/CLOUDFLARE.md) |
| Use data in a commercial app | [Catalogue](docs/COMMERCIAL-USE.md) · [Rights and attribution](DATA-RIGHTS.md) |

The [MIT License](LICENSE) covers the original software. Publisher terms apply to the data. CC BY data requires attribution, a link to the license, and a change notice when applicable.
