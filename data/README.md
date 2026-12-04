# Source snapshots

Generate 2,065 starter observations across 11 standard-pack entries with the command in the [README](../README.md). Git excludes the generated shards. See the [publisher and rights catalogue](../docs/COMMERCIAL-USE.md). Each `dataset.json` preserves edition, publisher URLs and verified shard digests.

## File layout and types

Each shard covers a fixed range of original ordinals, normally 500. Source row 501 therefore stays in the 501–1000 shard when someone changes row 27. In source files with unfilled worksheet lines the ordinal ranges may contain gaps. Compare occurrences using `dataset_id`, source revision and `source_row`, together with the original identifier when provided. A barcode is a string.

The smaller flat-source TSVs preserve all original cells as strings under `raw.*` columns. Ten leading index columns hold the source ordinal and identifier, food name, barcode, source URL, declared basis and optional four nutrient projections. The projections are numeric only when present. An empty original string is an empty cell. A missing index value is the two-character token `\N`. Backslash, tab, carriage return and newline are encoded as `\\`, `\t`, `\r` and `\n`, so one complete occurrence always occupies a single line. Unescape cells after splitting by literal tab. Empty source fields do not imply zero.

Nested records use one UTF-8 JSON object per physical line. The `index` member holds the same ten index fields. The `raw` member preserves the complete source payload, including arrays, quantities, reference links, nulls and numeric types.

## Reviewing a correction

Keep the publisher snapshot available for comparison. Propose the revised values and evidence in a versioned file under the repository’s `corrections/` directory using the workflow in the top-level guide. Specify the source ordinal and source revision. A correction to one edition never changes another edition’s occurrence. Published sources have different update schedules, and future releases can move a source ordinal, so validate a correction against its pinned snapshot before applying it to a new release.

## Exporting more data


```bash
uv run python scripts/export_rows.py local/nutrition.sqlite --dataset katori_india --out local/india-working
uv run python scripts/export_rows.py local/nutrition.sqlite --all --archive local/Nutrition-Approved.zip
```

The full export includes sources provided for local research. Compare each dataset’s terms before publishing those originals or their contents. The software licence covers the scripts. The credits and terms above cover each included source.
