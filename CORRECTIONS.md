# Correct a publisher observation

Find the occurrence in SQLite and record its dataset ID, version and original row number. Use versioned publisher evidence for the proposed value. Barcodes, food names and serving sizes can be shared across observations.

For example, after building the SQLite with the fetch command in the [README](README.md):

```sh
uv run python scripts/nutrition.py local/nutrition.sqlite search 'dal makhani'
uv run python scripts/propose.py --help
uv run python scripts/validate.py --available-database local/nutrition.sqlite
uv run python scripts/apply.py local/nutrition.sqlite local/corrections.sqlite
```

Submit the proposal and companion witness in a pull request. Include the evidence URL, why the change is appropriate, and the nutrient unit and basis if relevant. The witness fingerprints the original occurrence. The reviewed sidecar preserves the original SQLite rows. Join `corrected_records` from that sidecar on `dataset_id` and `source_row` after validation against the same build. Community files can be used for local work. Commercial publication requires reviewing third-party data and the contributed observation itself.
