# Contribute a directly editable observation

The TSV files in `rows/` are owned by this repository. To add a food, choose the next unused positive `source_row` and provide its name, printed barcode when available, original evidence URL, declared nutrition basis, and an evidence note. Keep the barcode as text. A row may share its barcode, food name or source ID with any number of other rows. Preserve the row number when correcting it.

A file spans 500 row numbers. The first file ends at 500. For row 501, copy the header into `rows/0000000501-0000001000.tsv`. Sort the rows by number within the file. Use literal tabs between fields and the two-character string `\N` for an unknown quantity. Printed zero is `0`. The available bases are `100g`, `100mL`, `serving`, and `item`. For a serving or item, give the quantity and unit in the evidence note. Additional nutrients may be a JSON object with explicit units in `extra_nutrients_json`. Within TSV fields write `\\` for a literal backslash and `\t`, `\r`, `\n` for control characters. Include the original license name and a terms URL in `evidence_note` for third-party evidence. For original observations, identify the contributor and the chosen data license. The original source can carry separate reuse conditions; contributors should have the right to submit the observation.

After editing, run these commands from the checkout root:

```sh
uv run python scripts/refresh_community.py
git diff -- community
uv run python scripts/rebuild.py . local.sqlite --community community
```

Commit the changed TSV and its regenerated manifest together in the pull request. The manifest is refreshed only when you run the first command. The rebuild refuses a stale or damaged shard, reads both indexed fields and the source object from the same text, and leaves an existing index untouched if verification fails. When replacing a closed local file, add `--replace`.

Published upstream rows are frozen at their recorded versions. For a correction to one of those rows, use the evidence-backed corrections workflow in [CORRECTIONS.md](../CORRECTIONS.md). Published sources can coexist with independently maintained community observations on the same item.
