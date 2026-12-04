# Rebuild the SQLite index

Run `uv sync --locked` in the checkout to install the pinned Python toolchain. The rebuild streams source rows and archive members locally using Python’s standard library. It does not require a network connection. Choose one command from the repository root.

```sh
# Indexed sources included in this Git checkout, plus local contributions
uv run python scripts/load_sqlite.py Nutrition-local.sqlite --community community

# Rebuild an approved source export
uv run python scripts/rebuild.py Nutrition-Approved.zip Nutrition-approved.sqlite

# Rebuild after changing reviewable, repository-maintained TSV
uv run python scripts/refresh_community.py
uv run python scripts/load_sqlite.py Nutrition-local.sqlite --community community --replace
```

Use `scripts/load_sqlite.py OUTPUT --fetch` to download the pinned starter inputs and generate local shards in a fresh checkout. Without `--fetch` the loader uses existing conversions. Production CLI builds reject sources outside the commercial registry and require the reviewed edition. The first argument is an export ZIP, an extracted export directory, or this checkout. The destination must be new unless you explicitly request replacement. Close clients using the old database before replacing it. While rebuilding, allow enough space for the new database and its indexes next to the destination. A successful build replaces the name atomically. A failed validation or interruption leaves an existing database usable.

The importer checks each listed shard’s row count, exact byte count, and SHA-256. If the export has original binary source archives, it also verifies all their bytes. The SQLite index retains every occurrence, including overlapping barcodes or source IDs. Use `(dataset_id, source_row)`, together with the logical source fingerprint where needed, to identify an occurrence. SQLite’s integer `id` is local to each build.

The ordinary SQLite views are `food_index`, `provenance`, and `dataset_inventory`. Use `name_fts` for token search and `ix_barcode` for exact barcode lookup. Always treat barcodes as strings.

```sql
SELECT dataset_id, source_row, name, record_url
FROM food_index WHERE dataset_id = 'keetly_core_65' LIMIT 5;

SELECT r.dataset_id, r.source_row, r.name, r.record_url
FROM name_fts JOIN records r ON r.id = name_fts.rowid
WHERE name_fts MATCH 'dal makhani' LIMIT 20;
```

The raw source object for a JSONL or escaped-TSV record is UTF-8 JSON with `payload_format='json-zlib'`. Source values and correction fingerprints are preserved.

## Compact storage

```sh
uv run --locked python scripts/load_sqlite.py local/nutrition-compact.sqlite --compact
uv run --locked python scripts/rebuild.py Nutrition-Approved.zip local/approved-compact.sqlite --compact
```

The optional compact build uses 8 KiB SQLite pages and lossless per-row Zstandard. It trains a bounded dictionary per suitable source and keeps zlib where it gives a smaller frame without a dictionary. Each source still has its own occurrence rows. Barcode, full-text search, source links, corrections, export, and byte-exact embedded originals remain available. Embedded publisher files preserve their original bytes regardless of build profile.

Plain SQLite clients can query the index and provenance. Use the locked Python environment for publisher payloads in `show`, `sql`, exports, and corrections. The compact profile can add `json-zstd`, `json-zstd-dict`, and `tsv-zstd`; the existing `tsv-zstd-dict` format is also used for dictionary-compressed worldwide TSV. Older versions of the repository tools can continue to use the standard profile.

For edits to the repository’s own observations, see [community/README.md](community/README.md). To apply reviewed overrides to a frozen upstream release, see [CORRECTIONS.md](CORRECTIONS.md). Such overrides have a separate sidecar so that the original downloadable data remains available alongside approved corrections.

Use `--pack odbl` with both `load_sqlite.py` and `rebuild.py` for a separately licensed ODbL release. The default pack uses the independent source grants.
