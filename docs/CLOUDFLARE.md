# Publish downloadable datasets on Cloudflare R2

Use one dedicated bucket with a public custom domain such as `data.example.org`. A release includes one ZIP per eligible source and a versioned JSON catalogue. Clients can also download a combined SQLite index when the maintainer selects `--sqlite`. The database opens on-device; readers need only HTTPS access to download it.

## Stage a release

Run from a reviewed commit after fetching and converting the corresponding pack with `load_sqlite.py --fetch`. Substitute your actual custom domain and release tag. Staging works offline using the local normalized data and the source rights registry.

```sh
uv run scripts/cloudflare_release.py stage \
  --version 2026-11-29.1 --base-url https://data.example.org --sqlite
```

The default selection is every standard-pack source marked `starter` in [the registry](../sources/licenses.json). This edition includes 11 sources and 2,065 occurrences. Use repeated `--dataset ID` options to narrow the edition. Each ZIP contains the original release references, attribution, licence details, dataset manifest and verified TSV/JSONL shards. Each ZIP can be passed to `uv run scripts/rebuild.py SOURCE.zip SOURCE.sqlite`. The optional combined SQLite is freshly rebuilt from the same approved sources. It includes a `release_rights` table and preserves overlapping observations.


Open `release/r2/2026-11-29.1/catalog.json` to inspect the selection, licences, publication URLs, lengths and SHA-256 digests. The release builder takes its inputs from eligible source folders. Adding another public source requires reviewing its terms, committing its normalized data, and updating the source metadata and rights registry.

## Connect the bucket and publish

Create the bucket in your Cloudflare account, connect its custom domain under the bucket’s **Settings → Custom Domains**, and issue a bucket-scoped R2 Object Read & Write token. Make its S3-compatible access key and secret available as `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`, and set `R2_ACCOUNT_ID`. Cloudflare documents both steps. [Custom domains](https://developers.cloudflare.com/r2/buckets/public-buckets/) · [Python credentials](https://developers.cloudflare.com/r2/examples/aws/boto3/)

```sh
uv run --extra cloudflare scripts/cloudflare_release.py publish \
  --version 2026-11-29.1 --base-url https://data.example.org \
  --bucket nutrition-public --sqlite
```

Use the same commit, Python environment, release options and SQLite version for both commands. Publish independently rebuilds the approved files and compares each byte with the staged release. Objects use content-addressed filenames under `releases/<tag>/objects/`. Existing matching files are reused, allowing interrupted uploads to resume. The version’s `catalog.json` is created last using an atomic conditional write. Reuse a tag only for the identical release. The uploader uses single-request objects below 5 GiB; split larger future distributions into reviewed packages before publication. [R2 conditional writes](https://developers.cloudflare.com/r2/api/s3/conditional-operations/)

## Download one source or resume the offline index

Fetch the catalogue from `https://data.example.org/releases/2026-11-29.1/catalog.json`. Each `objects[]` entry has a `url`, `bytes`, `sha256` and `dataset_ids`. Copy the exact object URL and digest from that catalogue.

```sh
curl -fL --range 0-65535 -H 'Accept-Encoding: identity' -D headers.txt "$OBJECT_URL" -o first-64k
curl -fL --continue-at - -o nutrition.sqlite "$SQLITE_URL"
echo "$SQLITE_SHA256  nutrition.sqlite" | sha256sum --check -
```

The first request should return HTTP 206 and a `Content-Range` header for an object larger than 65,536 bytes. Native mobile clients can resume with the same HTTP `Range` mechanism. Configure allowed origins and expose `Content-Range`, `Accept-Ranges` and `ETag` in the bucket’s CORS settings if a browser client needs cross-origin requests. A mobile or CLI downloader should verify the final SHA-256 before opening or replacing its active database. [R2 CORS](https://developers.cloudflare.com/r2/buckets/cors/) · [Cloudflare cache and byte ranges](https://developers.cloudflare.com/cache/concepts/cache-behavior/)


## Using D1 for lookup

D1 can serve the public subset after SQL import. Keep original publisher files and downloadable SQLite artifacts in rights-appropriate R2 storage. Build a D1 lookup database from the indexed fields and source manifest. Seed ordinary tables first, then create and fill FTS5 from the imported records. Put ODbL-derived and independently licensed distributions in separate databases when serving them under separate terms. [Commercial-use audit](COMMERCIAL-USE.md)


D1 uses SQL imports and has per-database and per-import limits. Build the lookup only from the reviewed release. [D1 limits](https://developers.cloudflare.com/d1/platform/limits/) · [SQL import guidance](https://developers.cloudflare.com/d1/best-practices/import-export-data/)

Use a distinct release version and `--pack odbl` to stage or publish ODbL sources. Import that SQLite export with `rebuild.py --pack odbl`. Equivalent segmentation applies to a D1 lookup.
