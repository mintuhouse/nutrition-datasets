#!/usr/bin/env python3
"""Capture an original source-row witness and propose reviewed changes."""
import argparse
import contextlib
import sqlite3
import sys
from correction import ABSENT, ROOT, create_pair, open_archive, parse

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("database");p.add_argument("dataset");p.add_argument("row",type=int)
    p.add_argument("--repo",default=ROOT)
    p.add_argument("--set",action="append",default=[],nargs=2,metavar=("JSON_POINTER","JSON_VALUE"))
    p.add_argument("--remove",action="append",default=[],metavar="JSON_POINTER")
    p.add_argument("--evidence",required=True,action="append",help="Source URL. Repeat for multiple sources.")
    p.add_argument("--reason",required=True)
    a=p.parse_args();edits=[(k,{"exists":True,"value":parse(v)}) for k,v in a.set]
    edits.extend((k,ABSENT) for k in a.remove)
    with contextlib.closing(open_archive(a.database)) as db:
        for f in create_pair(a.repo,db,a.dataset,a.row,edits,a.evidence,a.reason):print(f)
if __name__=="__main__":
    try:main()
    except (ValueError,sqlite3.Error,OSError) as e:sys.exit(str(e))
