#!/usr/bin/env python3
"""Rebuild an indexed SQLite database from a nutrition review ZIP or directory."""
import argparse
import contextlib
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import sys
import tempfile
from urllib.parse import quote
import zipfile
import zlib

from index_schema import FIELDS, INDEX, INSERT, SCHEMA

def must(test, message):
    if not test:
        raise ValueError(message)

def json_bytes(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def packed(value):
    return zlib.compress(json_bytes(value), 3)

def rel_name(name):
    must(isinstance(name,str) and name and "\\" not in name and not name.startswith("/"),f"Invalid member path: {name!r}")
    path=PurePosixPath(name)
    must(all(p not in ("", ".", "..") for p in name.split("/")),f"Invalid member path: {name!r}")
    return path.as_posix()

class Export:
    def __init__(self,path,selection=None):
        self.path=Path(path).resolve()
        self.selection=set(selection or ())
        self.folder_root = self.path / "sources" if (self.path / "sources/upstream.lock.json").is_file() else None
        if (self.path / "upstream.lock.json").is_file():
            self.folder_root = self.path
        self.zip=None if self.path.is_dir() else zipfile.ZipFile(self.path)
        if self.zip:
            names=self.zip.namelist()
            must(len(set(names))==len(names),"Duplicate file names in ZIP")
            self.members=set(names)
    def local(self,name):
        name = rel_name(name)
        base = self.path
        if self.folder_root and name.startswith("data/"):
            pieces = name.split("/")
            base = self.folder_root / pieces[1] / "data"
            name = "/".join(pieces[2:])
        p=(base/name).resolve()
        must(p.is_relative_to(self.path),"Path escapes export directory")
        return p
    def exists(self,name):
        return name in self.members if self.zip else self.local(name).is_file()
    def open(self,name):
        return self.zip.open(rel_name(name)) if self.zip else self.local(name).open("rb")
    def read_json(self,name):
        with self.open(name) as f:return json.load(f)
    def manifest(self):
        if self.exists("export-manifest.json"):
            m=self.read_json("export-manifest.json")
            must(m["format_version"]==1,"Unknown export format version")
            return m
        must(not self.zip,"ZIP is missing export-manifest.json")
        sources=[]
        paths = self.folder_root.glob("*/data/dataset.json") if self.folder_root else self.local("data").glob("*/dataset.json")
        for p in sorted(paths):
            key = p.parent.parent.name if self.folder_root else p.parent.name
            if self.selection and key not in self.selection:
                continue
            d=self.read_json(f'data/{key}/dataset.json')
            must(d['dataset_id']==key,"Directory source ID mismatch")
            sources.append(dict(dataset_id=d['dataset_id'],rows=d['row_count'],format=d['format']))
        missing = self.selection - {item["dataset_id"] for item in sources}
        must(not missing, f"Missing standard data for: {sorted(missing)}")
        must(sources,"No converted dataset.json files found")
        return dict(sources=sources,rows=sum(s['rows'] for s in sources),embedded_original_files=[])
    def close(self):
        if self.zip:self.zip.close()

def unescape(text):
    if text==r"\N":return None
    if "\\" not in text:return text
    chars={"n":"\n","r":"\r","t":"\t","\\":"\\"}
    def f(m):
        if m[1] not in chars:raise ValueError(f"Unknown TSV escape {m[0]!r}")
        return chars[m[1]]
    return re.sub(r"\\(.|$)",f,text)

def cells(line):
    return [unescape(v) for v in line.removesuffix(b"\n").removesuffix(b"\r").decode().split("\t")]

def as_number(s):
    if s is None or s=="":return None
    try:
        val=float(s)
    except (ValueError,TypeError):
        return None
    return val if math.isfinite(val) else None

def format_record(dataset,index,fmt,blob):
    must(isinstance(index['source_row'],int) and not isinstance(index['source_row'],bool),"Missing source row")
    must(isinstance(index['record_url'],str) and index['record_url'].strip(),"Missing source link")
    return (dataset,*(index[k] for k in FIELDS),fmt,blob)

def row_stream(fmt,handle,meta,first_ordinal):
    if fmt=='jsonl':
        for line in handle:
            row=json.loads(line)
            yield format_record(meta['dataset_id'],row['index'],'json',json_bytes(row['raw']))
        return
    if fmt=='escaped-tsv':
        cols=meta['published_column_order']
        must(cells(next(handle))==list(FIELDS)+["raw."+k for k in cols],"TSV header differs from manifest")
        for line in handle:
            vs=cells(line)
            must(len(vs)==len(FIELDS)+len(cols),"TSV row has wrong width")
            index=dict(zip(FIELDS,vs));index['source_row']=int(index['source_row'])
            for k in FIELDS[6:]:
                if index[k] is not None:
                    num=as_number(index[k])
                    must(num is not None,f"Invalid number in {k}")
                    index[k]=num
            yield format_record(meta['dataset_id'],index,'json',json_bytes(dict(zip(cols,vs[len(FIELDS):]))))
        return
    must(fmt=='native-tsv' and meta['dataset_id']=='off_world_tsv',f"Unsupported source format {fmt!r}")
    col=meta['source_metadata']['columns']; header=next(handle)
    must(header.rstrip(b"\r\n").decode().split("\t")==col,"World TSV header differs from manifest")
    ix=[col.index(k) for k in ('code','url','product_name','energy-kcal_100g','proteins_100g','carbohydrates_100g','fat_100g')]
    for ordinal,line in enumerate(handle,first_ordinal):
        parts=line.rstrip(b'\r\n').split(b'\t');must(len(parts)==len(col),"World TSV width mismatch")
        code,url,name,kcal,protein,carbs,fat=(parts[i].decode('utf-8',errors='replace') or None for i in ix)
        url=url or ('https://world.openfoodfacts.org/product/'+quote(code,safe='') if code else meta['download_url'])
        nutrients=[kcal,protein,carbs,fat]
        yield (meta['dataset_id'],ordinal,code,name,code,url,'100g_or_100ml' if any(nutrients) else None,*map(as_number,nutrients),'tsv',line)

def read_checked(f, digest, size):
    for line in f:
        digest.update(line);size[0]+=len(line);yield line

def encode_record(row, codec):
    *fields, kind, data = row
    if codec is None:
        return (*fields, f"{kind}-zlib", zlib.compress(data, 3))
    return (*fields, *codec.compress(kind, data))


def load_dataset(db,src,summary,compact=False):
    key=summary['dataset_id']
    must(re.fullmatch(r'[A-Za-z0-9_.-]+',key) is not None,"Unsafe dataset ID")
    prefix=f'data/{key}/';meta=src.read_json(prefix+'dataset.json')
    must(key==meta['dataset_id'] and meta['row_count']==summary['rows'] and meta['format']==summary['format'],f"Manifest disagrees for {key}")
    extra=meta['source_metadata'].copy()
    if meta['format']=='native-tsv':
        method = "compressed per record" if compact else "individually zlib-compressed"
        extra['payload']=f'Byte-exact original TSV row, including line terminator, {method}.'
    codec = None
    db.execute('INSERT INTO datasets VALUES(?,?,?,?,?,?,?,?,?)',(key,*(meta[k] for k in ('title','homepage_url','download_url','version','license','description')),meta['row_count'],json.dumps(extra,ensure_ascii=False,separators=(',',':'))))
    paths=set();total=0
    for shard in meta['shards']:
        loc=rel_name(shard['path']);must(loc not in paths,"Repeated shard in manifest");paths.add(loc)
        digest=hashlib.sha256();size=[0];n=0
        first=int(Path(loc).stem.split('-')[0])
        with src.open(prefix+loc) as f:
            batch=[]
            rows = row_stream(meta['format'], read_checked(f,digest,size), meta, first)
            if compact and codec is None:
                from itertools import chain
                from payload_codec import CompactCodec, DICTIONARY_KEY

                sample = []
                size_bytes = 0
                for row in rows:
                    sample.append(row)
                    size_bytes += len(row[-1])
                    if len(sample) >= 512 or size_bytes >= 2 * 1024**2:
                        break
                codec = CompactCodec([row[-1] for row in sample], meta["row_count"])
                if codec.dictionary is not None:
                    extra[DICTIONARY_KEY] = codec.dictionary
                    db.execute('UPDATE datasets SET extra_json=? WHERE dataset_id=?',
                               (json.dumps(extra, ensure_ascii=False, separators=(',', ':')), key))
                rows = chain(sample, rows)
            for row in rows:
                batch.append(encode_record(row, codec));n+=1
                if len(batch)>=500:
                    db.executemany(INSERT,batch);batch.clear()
            if batch:db.executemany(INSERT,batch)
        must(n==shard['rows'] and size[0]==shard['bytes'] and digest.hexdigest()==shard['sha256'],f"Shard verification failed: {prefix+loc}")
        total+=n
    if not src.zip:
        root=src.local(prefix+'rows')
        actual={p.relative_to(src.local('data/'+key)).as_posix() for p in root.rglob('*') if p.is_file()}
        must(actual==paths,f"Unexpected or missing shard files for {key}")
    must(total==meta['row_count'],f"Row count mismatch: {key}")
    db.commit()
    return total

def store_original(db, rec, stream):
    db.execute('INSERT INTO source_files VALUES(?,?,?,?,?,?)',tuple(rec[k] for k in ('dataset_id','file_name','url','sha256','size_bytes','description')))
    h=hashlib.sha256(); size=0
    for i,chunk in enumerate(iter(lambda:stream.read(1024*1024),b"")):
        db.execute('INSERT INTO source_file_chunks VALUES(?,?,?,?)',(rec['dataset_id'],rec['file_name'],i,chunk))
        h.update(chunk);size+=len(chunk)
    must(h.hexdigest()==rec['sha256'] and size==rec['size_bytes'],f"Original archive verification failed for {rec['file_name']}")
    db.commit()

def load_archive(db,src,rec):
    with src.open(rec['path']) as stream:
        store_original(db, rec, stream)

def rebuild(source,output,replace=False,community=None,selection=None,include_originals=False,originals_dir=None,*,compact=False,commercial=False,pack="standard"):
    must(not originals_dir or include_originals, "Use --originals-dir together with --include-originals")
    output=Path(output).resolve()
    must(Path(source).resolve()!=output,"Input and destination must be different")
    if output.exists() and not replace:raise FileExistsError(f"{output} already exists. Use --replace to replace a closed database.")
    if replace and any(Path(str(output)+suffix).exists() for suffix in ('-wal','-journal','-shm')):
        raise ValueError("Close and checkpoint the destination database before replacing it.")
    output.parent.mkdir(parents=True,exist_ok=True)
    fd,name=tempfile.mkstemp(prefix=output.name+'.',suffix='.building',dir=output.parent)
    os.close(fd);temp=Path(name)
    try:
        with contextlib.closing(Export(source, selection)) as src,contextlib.closing(sqlite3.connect(temp)) as db:
            manifest=src.manifest()
            if commercial:
                from commercial_policy import check_release
                check_release(src, manifest, pack)
            if compact:
                db.execute("PRAGMA page_size=8192")
            db.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA temp_store=FILE; PRAGMA cache_size=-64000;"+SCHEMA)
            if include_originals:
                from embed_originals import originals_for_build
                for original, path in originals_for_build(src, manifest, originals_dir):
                    with path.open("rb") as stream:
                        store_original(db, original, stream)
            total=0
            for d in manifest['sources']:
                n=load_dataset(db,src,d,compact);total+=n
                print(f"{d['dataset_id']}: {n:,} rows",file=sys.stderr,flush=True)
            must(total==manifest['rows'],"Top-level row count mismatch")
            if community is not None:
                from refresh_community import load_into_db
                total+=load_into_db(db,Path(community))
            for orig in manifest.get('embedded_original_files',[]):load_archive(db,src,orig)
            for table,fields in (('coverage',('subject','status','source_url','detail')),('archive_info',('key','value')),('audit_links',('page','label','url'))):
                metadata_path='metadata/'+table+'.json'
                if not commercial and src.exists(metadata_path):
                    rows=src.read_json(metadata_path)
                    sql='INSERT INTO '+table+' VALUES('+','.join('?' for _ in fields)+')'
                    db.executemany(sql,(tuple(row[k] for k in fields) for row in rows))
            db.executescript(INDEX)
            db.execute("INSERT OR REPLACE INTO archive_info VALUES('local_rebuild','Reconstructed from the verified review export. IDs in records are local to this build. Use dataset_id + source_row to address source occurrences.')")
            db.commit()
            must(db.execute('PRAGMA quick_check').fetchall()==[('ok',)],"SQLite quick_check failed")
        if replace:os.replace(temp,output)
        else:os.link(temp,output)
        return total
    finally:
        temp.unlink(missing_ok=True)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('source',type=Path,help='Text export ZIP, extracted folder, or repository containing data/')
    p.add_argument('output',type=Path)
    p.add_argument('--replace',action='store_true',help='Replace the previous, closed database only after a successful complete rebuild')
    p.add_argument('--community',type=Path,help='Also load a repository-owned community/ directory after verifying its manifest')
    p.add_argument('--include-originals', action='store_true', help='Embed verified originals from source caches, or check declared originals in a text release')
    p.add_argument('--originals-dir', type=Path, help='Optional cache or candidate directory containing the original artifact-ID folders')
    p.add_argument('--compact', action='store_true', help='Use lossless Zstandard payloads and 8 KiB SQLite pages')
    from commercial_policy import PACKS
    p.add_argument("--pack", choices=PACKS, default="standard")
    a=p.parse_args()
    try:
        if a.pack == "odbl" and a.community:
            raise ValueError("Build community observations separately from the ODbL pack")
        n=rebuild(a.source,a.output,a.replace,a.community,include_originals=a.include_originals,originals_dir=a.originals_dir,compact=a.compact,commercial=True,pack=a.pack)
        print(f"{a.output}: {n:,} source occurrences") 
    except (OSError,ValueError,KeyError,sqlite3.Error,zipfile.BadZipFile) as ex:p.exit(1,f"Rebuild failed: {ex}\n")
if __name__=='__main__':main()
