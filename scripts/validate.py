#!/usr/bin/env python3
"""Validate all correction/witness pairs and optionally check their original source records."""
import argparse
import contextlib
import sqlite3
import sys
from correction import ROOT, corrected, open_archive, pairs, read_document

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo",default=ROOT)
    choose=p.add_mutually_exclusive_group()
    choose.add_argument("--database",help="Require every targeted dataset in this archive")
    choose.add_argument("--available-database",help="Check every targeted dataset present in this partial archive")
    a=p.parse_args();count=0;verified=0
    with contextlib.ExitStack() as stack:
        path=a.database or a.available_database
        db=stack.enter_context(contextlib.closing(open_archive(path))) if path else None
        available={r[0] for r in db.execute("SELECT dataset_id FROM datasets")} if a.available_database else None
        for patch,witness in pairs(a.repo):
            if db and (available is None or patch["target"]["dataset"] in available):
                anchor,doc=read_document(db,patch["target"])
                corrected(doc,anchor,patch,witness)
                verified+=1
            count+=1
    print(f"Validated {count} correction/witness pairs. Checked {verified} against locally available source records.")
if __name__=="__main__":
    try: main()
    except (ValueError,sqlite3.Error,OSError) as e:sys.exit(str(e))
