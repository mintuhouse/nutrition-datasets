# Maintaining nutrition-datasets

This checkout builds reproducible, source-linked nutrition data for offline search. The [commercial-use catalogue](docs/COMMERCIAL-USE.md) lists every admitted source, edition and license. The [source registry](sources/licenses.json) is the authoritative rights and pack decision. The [download lock](sources/upstream.lock.json) pins publisher URLs, sizes and hashes.

## Repository layout

| Path | Responsibility |
|---|---|
| `sources/<dataset_id>/` | Source descriptor, original terms and short local commands for downloading, converting and refreshing. Generated TSV or JSONL shards live in an ignored `data/` folder within a source. |
| `sources/run_source.py` | Shared launcher. Individual source scripts only select the source and operation. |
| `scripts/` | Acquisition, conversion, provenance, SQLite, review and release commands. `bulk_adapters/` handles publisher-specific structures. |
| `data/`, `docs/` | File-format guide, publisher catalogue and release instructions. |
| `community/`, `tests/` | Optional local observation template and regression fixtures. Correction directories are created as needed. |

## Commercial data and release rules

- Keep the standard and ODbL packs independently downloadable and independently queryable. The standard pack covers scoped source grants such as CC0, CC BY or government open data terms. The ODbL pack includes Open Food Facts and its reviewed derivatives, such as PackSense India and the public CodeJet releases. Default builds select the standard pack. Use `--pack odbl` explicitly in SQLite and R2 commands.
- Review the publisher grant for each pinned edition and component before inclusion. Record the exact rights evidence, attribution, version, and original artifact checksums. Hold unresolved, noncommercial, private or restricted materials and separately licensed media. License code under MIT and retain publisher terms on the data.
- Preserve one row per source occurrence. Use dataset ID, version and original ordinal as identity. Keep barcode and publisher IDs as text. Retain original values, URLs, units and the nutrient basis. Distinguish missing values from reported zero. A format conversion or a compact build must preserve publisher content and source boundaries.
- Keep raw downloads, converted shards, databases and release archives out of Git. Commit source pins and code so anyone can reproduce the data. Use pinned publisher bytes and deterministic text conversion. Preserve the reviewed raw bytes if the archive workflow requires them. Put attribution and hashes with every release. Publish the catalog last. See [R2 and D1](docs/CLOUDFLARE.md) and [SQLite rebuilds](REBUILD.md).
- For publisher corrections, keep a source-bound proposal and witness together. Validate a correction against the same edition before applying the sidecar. Community observations require source and rights review before any public distribution. See [the correction workflow](CORRECTIONS.md).
- Keep `main` as the maintained upstream branch. Contributor PRs come from forks. Update this file when these decisions change, and update the affected guide and registry in the same PR.

## Refresh or add a source

1. Review publisher rights, record the edition and pin the upstream artifacts.
2. Fetch through `sources/<dataset_id>/download.py` and convert through `convert.py` in that source folder. Review candidate editions with `refresh.py`. Keep custom parsing in the shared adapter layer.
3. Check changed rows, units, source links and counts. Regenerate notices with `uv run python sources/render_notices.py`.
4. Stage the intended files and run the checks below. Keep reviewed source versions and row counts in the inventory, with aggregate counts explained in the commercial catalogue.

## Before submitting

```sh
uv sync --locked
uv run --locked ruff check .
uv run --locked ty check
uv run --locked python -m unittest discover -s tests
uv run --locked python sources/render_notices.py --check
uv run --locked python scripts/check_maintenance.py
uv run --locked python scripts/load_sqlite.py local/verify.sqlite --fetch --compact --replace
uv run --locked python scripts/load_sqlite.py local/verify-odbl.sqlite --fetch --pack odbl --compact --replace
uv run --locked python scripts/validate.py --available-database local/verify.sqlite
uv run --locked python scripts/validate.py --available-database local/verify-odbl.sqlite
```

The maintenance check reads the staged Git index and rejects generated files even if force-added. CI uses synthetic inputs and does not download publisher data. Run the two builds above to verify the live publisher inputs. Use the pinned Python and uv versions in CI. Pin CI actions to full commits. For loader changes, verify both packs, exact source counts, representative lookup results and rejection of cross-pack inputs. For a storage codec change, compare all decoded payloads or a representative byte-exact fixture against the standard format.
