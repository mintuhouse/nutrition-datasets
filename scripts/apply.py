#!/usr/bin/env python3
"""Build a reproducible corrections sidecar SQLite from a review tree and an immutable source archive."""
import argparse
import contextlib
import os
import pathlib
import sqlite3
import sys
import tempfile
from correction import APP_ID, INDEX, ROOT, canonical, corrected, need, open_archive, pairs, read_document, sha

DDL = """
CREATE TABLE corrected_records (
 dataset_id TEXT NOT NULL, source_row INTEGER NOT NULL, source_id TEXT, source_version TEXT,
 record_url TEXT NOT NULL, record_sha256 TEXT NOT NULL, patch_sha256 TEXT NOT NULL,
 name TEXT, barcode TEXT, basis TEXT, kcal REAL, protein_g REAL, carbs_g REAL, fat_g REAL,
 source_json TEXT NOT NULL, patch_json TEXT NOT NULL, witness_json TEXT NOT NULL,
 PRIMARY KEY(dataset_id,source_row)
) WITHOUT ROWID;
CREATE INDEX corrected_barcode ON corrected_records(barcode);
"""
def build(repo,archive,output):
    archive=pathlib.Path(archive).resolve();output=pathlib.Path(output).resolve()
    need(archive!=output,"The sidecar must be a separate database")
    if output.exists():
        need(not os.path.samefile(archive,output),"The sidecar must be a separate database")
        with contextlib.closing(open_archive(output)) as old:
            app_id=old.execute("pragma application_id").fetchone()[0]
            need(app_id==APP_ID,"Output already exists and is not a corrections sidecar")
    count=0;temp=None
    try:
        with tempfile.NamedTemporaryFile(prefix=output.name+".",dir=output.parent,suffix=".building",delete=False) as handle:
            temp=pathlib.Path(handle.name)
        with contextlib.closing(open_archive(archive)) as db, contextlib.closing(sqlite3.connect(temp)) as dest:
            db.execute("BEGIN")
            dest.executescript(DDL)
            dest.execute(f"PRAGMA application_id={APP_ID}")
            with dest:
                for patch,witness in pairs(repo):
                    t=patch["target"];anchor,doc=read_document(db,t)
                    merged=corrected(doc,anchor,patch,witness)
                    values=(t["dataset"],t["row"],t["source_id"],t["version"],t["record_url"],t["record_sha256"],
                            sha(patch),*(merged["index"][k] for k in INDEX),canonical(merged["source"]),
                            canonical(patch),canonical(witness))
                    dest.execute("INSERT INTO corrected_records VALUES("+",".join("?"*len(values))+")",values)
                    count+=1
            need(dest.execute("pragma quick_check").fetchone()[0]=="ok","Failed sidecar integrity check")
        os.replace(temp,output);temp=None
    finally:
        if temp is not None:temp.unlink(missing_ok=True)
    return count

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("database");p.add_argument("output");p.add_argument("--repo",default=ROOT)
    a=p.parse_args()
    print(f"Wrote {build(a.repo,a.database,a.output)} source-occurrence corrections to {a.output}.")
if __name__=="__main__":
    try:main()
    except (ValueError,sqlite3.Error,OSError) as e:sys.exit(str(e))
