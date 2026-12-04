#!/usr/bin/env python3
"""Inspect the nutrition SQLite archive without network access."""
import argparse, hashlib, json, pathlib, re, sqlite3, zlib

def options(db, dataset_id):
    return json.loads(db.execute(
        "SELECT extra_json FROM datasets WHERE dataset_id=?", (dataset_id,)
    ).fetchone()[0])


def read_payload(db, dataset_id, fmt, payload):
    if fmt in ("json-zlib", "tsv-zlib"):
        return zlib.decompress(payload)
    metadata = options(db, dataset_id) if fmt.endswith("-dict") else None
    try:
        from payload_codec import unpack
    except ImportError:
        if fmt != "tsv-zstd-dict" or metadata is None:
            raise
        import base64
        from correction import decode_zstd_frame
        return decode_zstd_frame(payload, base64.b64decode(metadata["zstd_dict_base64"], validate=True))
    return unpack(fmt, payload, metadata)


def decode(db, row):
    fmt = row["payload_format"]
    raw = read_payload(db, row["dataset_id"], fmt, row["payload"])
    if fmt.startswith("json-"):
        return json.loads(raw)
    columns = options(db, row["dataset_id"])["columns"]
    values = raw.rstrip(b"\r\n").decode().split("\t")
    if fmt != "tsv-zlib" and len(values) != len(columns):
        return {"columns": columns, "values": values}
    return dict(zip(columns, values))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("database",type=pathlib.Path,help="Path to Nutrition.sqlite")
    sp=p.add_subparsers(dest="op",required=True)
    sp.add_parser("datasets");sp.add_parser("gaps");sp.add_parser("files")
    for cmd in ("barcode","search"):
        q=sp.add_parser(cmd);q.add_argument("term");q.add_argument("--limit",type=int,default=50)
    q=sp.add_parser("show");q.add_argument("id",type=int)
    q=sp.add_parser("sql");q.add_argument("query",help="Read-only SQLite SQL. source_json(dataset_id,payload_format,payload) decodes all original fields.")
    q=sp.add_parser("extract-file");q.add_argument("dataset_id");q.add_argument("file_name");q.add_argument("destination",type=pathlib.Path)
    args=p.parse_args()
    db=sqlite3.connect(args.database.resolve().as_uri()+"?mode=ro",uri=True);db.row_factory=sqlite3.Row
    if args.op=="sql":
        def source_json(dataset,fmt,blob):
            if fmt.startswith('json-'):return read_payload(db,dataset,fmt,blob).decode('utf-8')
            return json.dumps(decode(db,dict(dataset_id=dataset,payload_format=fmt,payload=blob)),ensure_ascii=False)
        db.create_function("source_json",3,source_json,deterministic=True)
        db.execute("pragma query_only=on")
        for row in db.execute(args.query):print(json.dumps(dict(row),ensure_ascii=False))
        return
    if args.op=="show":
        r=db.execute("SELECT * FROM records WHERE id=?",(args.id,)).fetchone()
        if r is None:raise SystemExit("Unknown record ID")
        print(json.dumps({"index":{k:r[k] for k in r.keys() if k!="payload"},"source_payload":decode(db,r)},ensure_ascii=False,indent=2));return
    if args.op=="extract-file":
        meta=db.execute("SELECT sha256,size_bytes FROM source_files WHERE dataset_id=? AND file_name=?",(args.dataset_id,args.file_name)).fetchone()
        if meta is None:raise SystemExit("Unknown source file")
        h=hashlib.sha256();n=0
        with args.destination.open("xb") as f:
            for (chunk,) in db.execute("SELECT data FROM source_file_chunks WHERE dataset_id=? AND file_name=? ORDER BY chunk_no",(args.dataset_id,args.file_name)):
                f.write(chunk);h.update(chunk);n+=len(chunk)
        assert n==meta['size_bytes'] and h.hexdigest()==meta['sha256'], "File failed verification"
        print(f"Verified {n:,} bytes");return
    driver="SELECT r.id,r.dataset_id,r.source_id,r.name,r.barcode,r.basis,r.kcal,r.protein_g,r.carbs_g,r.fat_g,r.record_url FROM records r "
    if args.op=="datasets":cursor=db.execute("SELECT dataset_id,title,rows,version,download_url FROM dataset_inventory ORDER BY rows DESC")
    elif args.op=="gaps":cursor=db.execute("SELECT * FROM coverage ORDER BY subject")
    elif args.op=="files":cursor=db.execute("SELECT * FROM source_files ORDER BY dataset_id,file_name")
    elif args.op=="barcode":cursor=db.execute(driver+"WHERE r.barcode=? LIMIT ?",(args.term,max(1,args.limit)))
    else:
        terms=re.findall(r'[^\W_]+', args.term, re.UNICODE)
        if not terms:raise SystemExit("Enter a food name")
        fts=' AND '.join('"'+t.replace('"','""')+'"' for t in terms)
        cursor=db.execute(driver+"JOIN name_fts ON r.id=name_fts.rowid WHERE name_fts MATCH ? LIMIT ?",(fts,max(1,args.limit)))
    for row in cursor:print(json.dumps(dict(row),ensure_ascii=False))
if __name__=="__main__":main()
