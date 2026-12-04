import contextlib
import hashlib
import io
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import unittest
import zipfile
import zlib
SCRIPTS=Path(__file__).resolve().parents[1]/"scripts"
sys.path.insert(0,str(SCRIPTS))
from correction import read_document
from export_rows import Sink, run as export, original_off
from index_schema import SCHEMA, INSERT
from nutrition import decode, read_payload
from rebuild import packed, rebuild
from refresh_community import refresh

class RebuildTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.p=Path(self.tmp.name)
        self.src=sqlite3.connect(self.p/'source.sqlite')
        self.addCleanup(self.src.close);self.src.row_factory=sqlite3.Row
        self.src.executescript(SCHEMA)
        dataset='source_a'; url='https://example.org/source_a/1'
        self.src.execute('INSERT INTO datasets VALUES(?,?,?,?,?,?,?,?,?)',(dataset,'Original A',url,url,'edition','CC0','Test release',2,'{}'))
        for n in (1,2):
            self.src.execute(INSERT,(dataset,n,'same','Tea','0012345678905',url,'100mL',None,0.0,2.25,1.0,'json-zlib',packed({'study':{'names':['Tea','茶'],'string':'1.00','numeric':1.0,'nc':None}})))
        # Tabular source requires strings in the complete original row.
        self.src.execute('INSERT INTO datasets VALUES(?,?,?,?,?,?,?,?,?)',('packsense_india','Data B',url,url,'edition','ODbL','Fixture',1,'{}'))
        self.src.execute(INSERT,('packsense_india',1,None,'Tab\tfood','00012',url,None,None,None,None,None,'json-zlib',packed({'x':'\\N','note':'actual tab\t newline\n slash\\ x','empty':''})))
        original=b'original release bytes'
        sha=hashlib.sha256(original).hexdigest()
        self.src.execute('INSERT INTO source_files VALUES(?,?,?,?,?,?)',(dataset,'release.zip',url,sha,len(original),'Fixture'))
        self.src.execute("INSERT INTO source_file_chunks VALUES(?,?,?,?)",(dataset,'release.zip',0,original))
        self.src.execute("INSERT INTO coverage VALUES (?,?,?,?)",('Reference','partial','https://example.org','example'))
        self.src.execute("INSERT INTO audit_links VALUES (?,?,?)",(1,'Example','https://example.org'))
        self.src.commit()

    def export_to(self,dest):
        dest.mkdir()
        export(self.src,None,Sink(directory=dest),span=1)
    def test_duplicate_archive_and_source_bytes_survive(self):
        path=self.p/'data.zip'
        with zipfile.ZipFile(path,'w',allowZip64=True) as z:export(self.src,None,Sink(archive=z),span=1)
        output=self.p/'fresh.sqlite'
        self.assertEqual(rebuild(path,output),3)
        with contextlib.closing(sqlite3.connect(output)) as c:
            c.row_factory=sqlite3.Row
            self.assertEqual(c.execute("SELECT count(*) FROM food_index WHERE barcode='0012345678905'").fetchone()[0],2)
            self.assertEqual(c.execute("SELECT count(*) FROM name_fts WHERE name_fts MATCH 'tea'").fetchone()[0],2)
            for k,r in [('source_a',1),('source_a',2),('packsense_india',1)]:
                target={'dataset':k,'row':r}
                self.assertEqual(read_document(self.src,target),read_document(c,target))
            self.assertEqual(c.execute("select data from source_file_chunks").fetchone()[0],b'original release bytes')
            self.assertEqual(c.execute("SELECT count(*) from coverage").fetchone()[0],1)
            self.assertEqual(c.execute("SELECT count(*) from audit_links").fetchone()[0],1)
    def test_compact_builds_use_their_own_dictionary(self):
        url = 'https://example.org/source-a/1'
        for name in ('compact-first', 'compact-second'):
            with self.subTest(name=name):
                self.src.execute("DELETE FROM records WHERE dataset_id='source_a'")
                for n in range(1, 701):
                    raw = {f'{name}-publisher-field-{i}': f'{name} repeated phrase {n % 7} {i}' for i in range(24)}
                    self.src.execute(INSERT, ('source_a', n, 'same', 'Tea', '0012345678905', url,
                                              '100mL', None, 0.0, 2.25, 1.0, 'json-zlib', packed(raw)))
                self.src.execute("UPDATE datasets SET expected_rows=700 WHERE dataset_id='source_a'")
                path = self.p / (name + '.zip')
                with zipfile.ZipFile(path, 'w') as archive:
                    export(self.src, None, Sink(archive=archive), span=500)
                db_path = self.p / (name + '.sqlite')
                self.assertEqual(rebuild(path, db_path, compact=True), 701)
                with contextlib.closing(sqlite3.connect(db_path)) as db:
                    db.row_factory = sqlite3.Row
                    row = db.execute("SELECT * FROM records WHERE dataset_id='source_a' AND source_row=700").fetchone()
                    self.assertEqual(row['payload_format'], 'json-zstd-dict')
                    self.assertEqual(decode(db, row), raw)
                    self.assertEqual(read_payload(db, 'source_a', row['payload_format'], row['payload']), zlib.decompress(packed(raw)))
                    target = {'dataset': 'source_a', 'row': 700}
                    self.assertEqual(read_document(self.src, target), read_document(db, target))

    def test_world_native_tsv_and_hashes(self):
        url='https://example.org/foods.tsv'
        cols=['code','url','product_name','energy-kcal_100g','proteins_100g','carbohydrates_100g','fat_100g']
        header='\t'.join(cols).encode()+b'\r\n'
        line=b'00012\thttps://example.org/00012\tMilk\t58\t3\t4.8\t3\r\n'
        extra={'columns':cols,'header_terminator':'CRLF','sha256_decompressed':hashlib.sha256(header+line*2).hexdigest()}
        self.src.execute('INSERT INTO datasets VALUES(?,?,?,?,?,?,?,?,?)',('off_world_tsv','World',url,url,'edition','ODbL','Test release',2,json.dumps(extra)))
        for i in (1,2):
            self.src.execute(INSERT,('off_world_tsv',i,'00012','Milk','00012','https://example.org/00012','100g_or_100ml',58,3,4.8,3,'tsv-zlib',zlib.compress(line)))
        d=self.p/'data';self.export_to(d)
        q=self.p/'fresh.sqlite';self.assertEqual(rebuild(d,q),5)
        with contextlib.closing(sqlite3.connect(q)) as c:
            c.row_factory=sqlite3.Row
            for i in (1,2):
                target={'dataset':'off_world_tsv','row':i};self.assertEqual(read_document(self.src,target),read_document(c,target))
            buf=io.BytesIO();self.assertEqual(original_off(c,buf),extra['sha256_decompressed']);self.assertEqual(buf.getvalue(),header+line*2)
    def test_bad_shard_keeps_existing_file(self):
        d=self.p/'export';self.export_to(d)
        q=self.p/'db';rebuild(d,q);original=q.read_bytes()
        shard=next((d/'data/source_a').rglob('*.jsonl'))
        shard.write_bytes(shard.read_bytes().replace(b'Tea',b'Pea'))
        with self.assertRaisesRegex(ValueError,'verification'):rebuild(d,q,replace=True)
        self.assertEqual(q.read_bytes(),original)
        self.assertFalse(list(q.parent.glob('*.building')))
    def test_direct_community_edits_are_explicit_and_update_sql_and_provenance(self):
        d=self.p/'export';self.export_to(d)
        community=self.p/'community';shutil.copytree(SCRIPTS.parent/'community',community)
        p=next((community/'rows').glob('*.tsv'))
        line='1\tmy-1\tBrewed tea\t000123\thttps://example.org/evidence\t100mL\t47.5\t0\t2\t\\N\t{"sodium_mg":2.0}\tPackage panel shows 47.5 kcal per 100 mL.\n'
        with p.open('a') as f:f.write(line)
        q=self.p/'db'
        with self.assertRaisesRegex(ValueError,'manifest'):rebuild(d,q,community=community)
        self.assertFalse(q.exists());refresh(community)
        rebuild(d,q,community=community)
        p.write_text(p.read_text().replace('47.5','45.5'));refresh(community)
        rebuild(d,q,replace=True,community=community)
        with contextlib.closing(sqlite3.connect(q)) as c:
            row=c.execute("SELECT kcal,barcode,record_url,payload FROM records WHERE dataset_id='community_contributions'").fetchone()
            self.assertEqual(row[:3],(45.5,'000123','https://example.org/evidence'))
            raw=json.loads(zlib.decompress(row[3]));self.assertEqual(raw['kcal'],45.5)
            self.assertIsNone(raw['fat_g']);self.assertEqual(raw['extra_nutrients'],{'sodium_mg':2.0})
if __name__=='__main__':unittest.main()
