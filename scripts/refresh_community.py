#!/usr/bin/env python3
"""Validate native community TSV files and refresh or check their tracked manifest."""
import argparse, hashlib, json, math, os, re, tempfile
from pathlib import Path
from urllib.parse import urlsplit
from rebuild import cells, format_record, must, packed, read_checked
from index_schema import FIELDS, INSERT

ID='community_contributions'
COLUMNS=(*FIELDS,'extra_nutrients_json','evidence_note')
SPAN=500

def summarize(root, callback=None):
    spec=json.loads((root/'source.json').read_text(encoding='utf-8'))
    must(spec['dataset_id']==ID,'Invalid community source ID')
    shards=[]; total=0;ordinals=set()
    for path in sorted((root/'rows').iterdir()):
        must(path.is_file() and not path.is_symlink(),'Unexpected community rows entry')
        m=re.fullmatch(r'(\d{10})-(\d{10})\.tsv',path.name)
        must(m is not None,f'Use the documented community shard filename: {path.name}')
        low,high=(int(v) for v in m.groups())
        must(low>=1 and (low-1)%SPAN==0 and high==low+SPAN-1,'Community shard range must cover 500 ordinals')
        h=hashlib.sha256();size=[0];n=0;prev=0
        with path.open('rb') as f:
            lines=read_checked(f,h,size)
            must(cells(next(lines,b''))==list(COLUMNS),f'Unexpected header: {path.name}')
            for line in lines:
                vs=cells(line)
                must(len(vs)==len(COLUMNS),f'Invalid number of TSV fields in {path.name}')
                row=dict(zip(COLUMNS,vs));ordinal=int(row['source_row'])
                must(low<=ordinal<=high and ordinal>prev and ordinal not in ordinals,'Community source row numbers must be distinct, ordered, and inside their shard')
                prev=ordinal;ordinals.add(ordinal);row['source_row']=ordinal
                must(row['name'] and row['name'].strip(),'A food name is required')
                url=urlsplit(row['record_url'] or '')
                must(url.scheme in ('https','http') and url.hostname,'A source evidence HTTP(S) URL is required')
                must(row['basis'] in ('100g','100mL','serving','item'),'Choose a declared basis')
                must(row['evidence_note'] and row['evidence_note'].strip(),'An evidence note is required')
                nutrients=row.pop('extra_nutrients_json')
                row['extra_nutrients']=None if nutrients is None else json.loads(nutrients,parse_constant=bad_json)
                must(row['extra_nutrients'] is None or isinstance(row['extra_nutrients'],dict),'Extra nutrients must be a JSON object')
                for k in FIELDS[6:]:
                    if row[k] is not None:
                        val=float(row[k]);must(math.isfinite(val) and val>=0,f'Invalid nutrient amount {k}')
                        row[k]=val
                if callback:
                    callback(format_record(ID,row,'json-zlib',packed(row)))
                n+=1
        shards.append({'path':path.relative_to(root).as_posix(),'sha256':h.hexdigest(),'bytes':size[0],'rows':n})
        total+=n
    return {'format_version':1,'dataset_id':ID,'version':spec['version'],'row_count':total,'shards':shards,
            'source_spec_sha256':hashlib.sha256((root/'source.json').read_bytes()).hexdigest()}

def bad_json(v):
    raise ValueError(f'Non-finite value in extra nutrients: {v}')

def refresh(root,check=False):
    root=Path(root);manifest=root/'manifest.json'
    content=(json.dumps(summarize(root),indent=2,sort_keys=True,ensure_ascii=False)+'\n').encode()
    if check:
        must(manifest.read_bytes()==content,'Community manifest has changed; validate source edits and run refresh_community.py')
    elif not manifest.exists() or manifest.read_bytes()!=content:
        with tempfile.NamedTemporaryFile(dir=root,delete=False) as f:
            tmp=Path(f.name);f.write(content)
        try:os.replace(tmp,manifest)
        finally:tmp.unlink(missing_ok=True)
    return content

def load_into_db(db,root):
    spec=json.loads((root/'source.json').read_bytes()); manifest=json.loads((root/'manifest.json').read_bytes())
    db.execute('insert into datasets values(?,?,?,?,?,?,?,?,?)',(ID,spec['title'],spec['homepage_url'],None,spec['version'],spec['license'],spec['description'],manifest['row_count'],json.dumps({'entity_kind':'food','format':'community-tsv','source_spec_sha256':manifest['source_spec_sha256']})))
    m=summarize(root, lambda values:db.execute(INSERT,values))
    must(m==manifest,'Community manifest is stale; inspect and explicitly refresh the manifest')
    db.commit()
    return m['row_count']

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('community',type=Path,nargs='?',default=Path('community'));p.add_argument('--check',action='store_true')
    a=p.parse_args()
    try:refresh(a.community,a.check)
    except (ValueError,OSError,KeyError) as ex:p.exit(1,f'Community validation failed: {ex}\n')
if __name__=='__main__':main()
