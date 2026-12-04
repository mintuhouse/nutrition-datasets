#!/usr/bin/env python3
"""Export every requested source occurrence from Nutrition.sqlite to sharded, reviewable text."""
import argparse
import base64
from contextlib import contextmanager
import hashlib
import itertools
import json
from pathlib import Path
import re
import sqlite3
import sys
import time
import zipfile
import zlib

from index_schema import FIELDS as INDEX_FIELDS

try:
    import orjson
except ImportError:
    orjson = None

TABULAR = {"packsense_india","katori_india","keetly_core_65","keetly_full_200","keetly_safeway_legacy",
           "mendeley_india_packaged_1","mendeley_india_packaged_2"}
FETCH = 512


def json_bytes(obj, pretty=False):
    # Use one renderer across platforms so optional accelerators cannot alter diff contents.
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2 if pretty else None,
                      separators=None if pretty else (",",":")).encode("utf-8")


def parse(data):
    if orjson:
        return orjson.loads(data)
    return json.loads(data)


def safe_part(name):
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", name) or name in {".",".."}:
        raise ValueError(f"Unsafe source path component {name!r}")
    return name


class Sink:
    def __init__(self, directory=None, archive=None):
        self.directory = directory
        self.archive = archive

    @contextmanager
    def file(self, name, *, stored=False):
        if self.directory is not None:
            path = self.directory / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as handle:
                yield handle
        else:
            info = zipfile.ZipInfo(name, (1980,1,1,0,0,0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            info.compress_type = zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED
            if hasattr(info, "compress_level"):
                info.compress_level = 1
            else:
                info._compresslevel = 1
            with self.archive.open(info, "w", force_zip64=True) as handle:
                yield handle

    def put(self, name, content):
        with self.file(name) as handle:
            handle.write(content)


def selected_rows(db, key, bounds=None):
    # When rank follows original consecutive physical input, scan directly by rowid.
    # Otherwise sort only small locator columns, then hydrate each batch in source order.
    # Avoid sorting the potentially multi-gigabyte payload column into a temporary file.
    if bounds is not None:
        last = None
        for r in db.execute("SELECT * FROM records WHERE id BETWEEN ? AND ? AND dataset_id=? ORDER BY id",
                            (bounds[0], bounds[1], key)):
            if last is not None and r["source_row"] < last:
                raise ValueError(f"Input ordering changed for {key}")
            last = r["source_row"]
            yield r
        return
    if any(row[1] == "ix_dataset_row" for row in db.execute("PRAGMA index_list('records')")):
        yield from db.execute("SELECT * FROM records INDEXED BY ix_dataset_row WHERE dataset_id=? ORDER BY source_row,id",(key,))
        return
    cur = db.execute("SELECT id FROM records WHERE dataset_id=? ORDER BY source_row,id",(key,))
    while True:
        ids = [r[0] for r in cur.fetchmany(FETCH)]
        if not ids:
            break
        rows = {r["id"]:r for r in db.execute("SELECT * FROM records WHERE id IN ("+",".join("?"*len(ids))+")",ids)}
        for rid in ids:
            yield rows[rid]


def decoder(extra):
    try:
        import zstandard
    except ImportError:
        try:
            from compression import zstd
            decompressor = zstd.ZstdDict(base64.b64decode(extra["zstd_dict_base64"]))
            return lambda b: zstd.decompress(b, zstd_dict=decompressor)
        except ImportError as err:
            raise SystemExit("World TSV decoding needs Python 3.14+ with compression.zstd or pip install zstandard.") from err
    d=zstandard.ZstdCompressionDict(base64.b64decode(extra["zstd_dict_base64"]))
    return zstandard.ZstdDecompressor(dict_data=d).decompress


def escaped(v):
    if v is None:return r"\N"
    return str(v).replace("\\","\\\\").replace("\t",r"\t").replace("\r",r"\r").replace("\n",r"\n")


def tsv(values):
    return ("\t".join(escaped(v) for v in values)+"\n").encode("utf-8")


def world_reader(extra):
    decompress_zstd = None
    def read(row):
        nonlocal decompress_zstd
        if row["payload_format"] == "tsv-zlib":return zlib.decompress(row["payload"])
        if row["payload_format"] == "tsv-zstd":
            from payload_codec import unpack
            return unpack("tsv-zstd", row["payload"])
        if row["payload_format"] != "tsv-zstd-dict":raise ValueError("Unexpected worldwide payload format")
        if decompress_zstd is None:decompress_zstd=decoder(extra)
        return decompress_zstd(row["payload"])
    return read


def world_header(extra):
    return "\t".join(extra["columns"]).encode("utf-8") + (b"\r\n" if extra["header_terminator"]=="CRLF" else b"\n")


def row_bounds(db, key):
    # The exporter does not depend on the author's SQLite ids. Only the released OFF
    # import has the checksum guarantee and explicitly continuous source row convention.
    if key != "off_world_tsv":
        return None
    low=db.execute("SELECT id,source_row FROM records WHERE dataset_id=? ORDER BY id LIMIT 1",(key,)).fetchone()
    if low is None:return None
    n=db.execute("SELECT expected_rows FROM datasets WHERE dataset_id=?",(key,)).fetchone()[0]
    if n is None or low["source_row"]!=1:return None
    end=low["id"]+n-1
    test=db.execute("SELECT dataset_id,source_row FROM records WHERE id=?",(end,)).fetchone()
    if test and test["dataset_id"]==key and test["source_row"]==n:return low["id"],end
    return None


def original_off(db, target):
    meta=db.execute("SELECT extra_json,expected_rows FROM datasets WHERE dataset_id='off_world_tsv'").fetchone()
    if meta is None:raise ValueError("World TSV is absent")
    extra=parse(meta["extra_json"]); decode=world_reader(extra)
    h=hashlib.sha256(); head=world_header(extra); h.update(head); target.write(head); n=0
    for n,r in enumerate(selected_rows(db,"off_world_tsv",row_bounds(db,"off_world_tsv")),1):
        if r["source_row"]!=n:raise ValueError("World snapshot ordinal gap")
        data=decode(r);target.write(data);h.update(data)
    if n!=meta["expected_rows"] or h.hexdigest()!=extra["sha256_decompressed"]:
        raise ValueError("World snapshot count or SHA-256 mismatch")
    return h.hexdigest()


def json_payload(row, metadata):
    if row["payload_format"] == "json-zlib":
        return zlib.decompress(row["payload"])
    if row["payload_format"] in ("json-zstd", "json-zstd-dict"):
        from payload_codec import unpack
        return unpack(row["payload_format"], row["payload"], metadata)
    raise ValueError(f"Unrecognised format {row['payload_format']}")


def export_dataset(db, dataset, sink, span=500, bounds=None):
    key=safe_part(dataset["dataset_id"]);extra=parse(dataset["extra_json"]);base="data/"+key+"/"
    source=iter(selected_rows(db,key,bounds if bounds is not None else row_bounds(db,key)))
    first=next(source,None)
    it=itertools.chain([first],source) if first is not None else iter(())
    world=key=="off_world_tsv"
    tab=key in TABULAR and first is not None
    cols=list(parse(json_payload(first, extra))) if tab else []
    if world:
        fmt="native-tsv"; ext="tsv"; decomp=world_reader(extra); head=world_header(extra); whash=hashlib.sha256(head)
    elif tab:
        fmt="escaped-tsv";ext="tsv";head=tsv(list(INDEX_FIELDS)+["raw."+c for c in cols])
    else:
        fmt="jsonl";ext="jsonl";head=b""
    total=0;last=None;shards=[]
    for bucket,group in itertools.groupby(it,key=lambda r:max(r["source_row"]-1,0)//span):
        low=bucket*span+1;high=low+span-1
        local=f"rows/{bucket//1000:04d}/{low:010d}-{high:010d}.{ext}"
        h=hashlib.sha256();n=0;size=0
        with sink.file(base+local) as handle:
            if head:handle.write(head);h.update(head);size+=len(head)
            for r in group:
                if last is not None and r["source_row"] < last:raise ValueError("Unsorted records")
                last=r["source_row"]
                if world:
                    if r["source_row"] != total+1:raise ValueError("Discontinuous source ordinals for worldwide TSV")
                    line=decomp(r);whash.update(line)
                else:
                    raw=json_payload(r, extra)
                    if tab:
                        obj=parse(raw)
                        if set(cols)!=obj.keys() or not all(isinstance(obj[c],str) for c in cols):
                            raise ValueError(f"{key} published schema changed; use JSONL for this revision")
                        line=tsv([r[k] for k in INDEX_FIELDS]+[obj[c] for c in cols])
                    else:
                        # The importer wrote UTF-8 compact JSON. Preserve its original deterministic
                        # member order rather than expanding and reprinting millions of large objects.
                        # Source field order is part of the readable snapshot, not row identity.
                        if b"\n" in raw or b"\r" in raw:raw=json_bytes(parse(raw))
                        index=json_bytes({k:r[k] for k in INDEX_FIELDS})
                        line=b'{"index":'+index+b',"raw":'+raw+b'}\n'
                handle.write(line);h.update(line);size+=len(line);n+=1;total+=1
        shards.append({"path":local,"rows":n,"bytes":size,"sha256":h.hexdigest()})
    if dataset["expected_rows"] is not None and total!=dataset["expected_rows"]:
        raise ValueError(f"Expected {dataset['expected_rows']} rows for {key}; found {total}")
    if world and whash.hexdigest()!=extra["sha256_decompressed"]:raise ValueError("World TSV restore checksum failed")
    extra.pop("zstd_dict_base64",None) # Transport dictionary only, never a source data field.
    manifest={k:dataset[k] for k in ("dataset_id","title","homepage_url","download_url","version","license","description")}
    manifest.update(format=fmt,row_count=total,shard_ordinal_span=span,shards=shards,source_metadata=extra)
    if tab:manifest["published_column_order"]=cols
    sink.put(base+"dataset.json",json_bytes(manifest,True)+b"\n")
    return {"dataset_id":key,"rows":total,"format":fmt,"shards":len(shards)}


def export_archives(db, keys, sink):
    from embed_originals import publisher_filename
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='source_files'").fetchone():return []
    result=[]
    for r in db.execute("SELECT * FROM source_files ORDER BY dataset_id,file_name"):
        if r["dataset_id"] not in keys:continue
        dest="originals/"+safe_part(r["dataset_id"])+"/"+publisher_filename(r["file_name"])
        digest=hashlib.sha256();size=0
        with sink.file(dest,stored=True) as f:
            for (block,) in db.execute("SELECT data FROM source_file_chunks WHERE dataset_id=? AND file_name=? ORDER BY chunk_no",(r["dataset_id"],r["file_name"])):
                f.write(block);digest.update(block);size+=len(block)
        if digest.hexdigest()!=r["sha256"] or size!=r["size_bytes"]:raise ValueError("Original source file checksum mismatch")
        result.append({"path":dest,**dict(r)})
    return result


ARCHIVE_README = """# Nutrition source archive

Every source occurrence is retained. Each data/<dataset_id>/dataset.json identifies its publisher, release, source and download URLs, licence, formats, row counts and shard checksums. The archive inventory is export-manifest.json. The metadata/ directory preserves the audit links and source coverage notes present in the database. originals/ holds original source files embedded in the database.

Files are UTF-8. JSONL rows have index and raw members. Escaped-TSV files have index and raw.* columns. Split by tab, then unescape a doubled backslash, a backslash followed by t/r/n, or the null marker (backslash + capital N). Empty source strings stay empty. Nutrient index values use each source's own stated basis. The worldwide TSV retains the publisher's native fields and physical row terminators; each shard repeats the original header. The filename's lower ordinal is its first data row. A fixed ordinal span keeps an update confined to its shard. Source revisions contain independently repeated products.

Use the companion Git review kit to submit evidence-linked corrections under corrections/, or rebuild a local SQLite index from a full text export. Keep this archive as a reference for the source release. Several sources have research-only or otherwise limited redistribution terms, which are recorded in their manifests. For public repositories, check source-specific terms before committing original or edited records or media.
"""
def export_archive_metadata(db, sink):
    tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for table,sort in [("archive_info","key"),("audit_links","page, rowid"),("coverage","subject, rowid")]:
        if table in tables:
            rows=[dict(r) for r in db.execute(f"SELECT * FROM {table} ORDER BY {sort}")]
            sink.put("metadata/"+table+".json",json_bytes(rows,True)+b"\n")


def run(db, selected, sink, span=500, bounds=None, include_originals=True):
    all_sources={r["dataset_id"]:r for r in db.execute("SELECT * FROM datasets")}
    keys=sorted(all_sources) if selected is None else sorted(set(selected))
    missing=set(keys)-all_sources.keys()
    if missing:raise ValueError("Unknown sources: "+repr(sorted(missing)))
    results=[]
    for key in keys:
        t=time.monotonic()
        s=export_dataset(db,all_sources[key],sink,span,(bounds or {}).get(key));results.append(s)
        print(f"{key}: {s['rows']:,} rows, {s['shards']} shards, {time.monotonic()-t:.1f}s",flush=True,file=sys.stderr)
    files=export_archives(db,set(keys),sink) if include_originals else []
    export_archive_metadata(db,sink)
    sink.put("README.md",ARCHIVE_README.encode("utf-8"))
    manifest={"format_version":1,"sources":results,"rows":sum(s["rows"] for s in results),"embedded_original_files":files}
    sink.put("export-manifest.json",json_bytes(manifest,True)+b"\n")
    return manifest


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("database",type=Path)
    g=p.add_mutually_exclusive_group(required=True);g.add_argument("--all",action="store_true");g.add_argument("--dataset",action="append");g.add_argument("--original-off",type=Path,metavar="WORLD_TSV")
    h=p.add_mutually_exclusive_group();h.add_argument("--out",type=Path);h.add_argument("--archive",type=Path)
    p.add_argument("--rows-per-shard",type=int,default=500)
    a=p.parse_args()
    if a.rows_per_shard<=0:p.error("rows-per-shard must be positive")
    if bool(a.out or a.archive)==bool(a.original_off):p.error("Use --out or --archive with a dataset selection; use --original-off by itself")
    db=sqlite3.connect(a.database.resolve().as_uri()+"?mode=ro",uri=True);db.row_factory=sqlite3.Row
    try:
        if a.out:
            a.out.mkdir(parents=True,exist_ok=False)
            run(db,a.dataset,Sink(directory=a.out),a.rows_per_shard)
        else:
            path=a.archive or a.original_off
            if path.exists():p.error(f"Output already exists: {path}")
            tmp=path.with_name(path.name+".partial")
            try:
                if a.original_off:
                    with tmp.open("xb",buffering=1048576) as f:print("Verified",original_off(db,f),file=sys.stderr)
                else:
                    with zipfile.ZipFile(tmp,"x",allowZip64=True) as z:
                        run(db,a.dataset,Sink(archive=z),a.rows_per_shard)
                tmp.rename(path)
            except (Exception,KeyboardInterrupt):
                # Keep a .partial file for diagnosis. Never publish it as a complete archive.
                raise
    finally:db.close()
if __name__=="__main__":main()
