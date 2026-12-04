import hashlib
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
import zipfile
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import export_rows as e


class ExportTest(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.db.row_factory=sqlite3.Row
        self.db.executescript("""
        CREATE TABLE datasets (dataset_id TEXT PRIMARY KEY,title TEXT,homepage_url TEXT,download_url TEXT,version TEXT,license TEXT,description TEXT,expected_rows INTEGER,extra_json TEXT);
        CREATE TABLE records (id INTEGER PRIMARY KEY,dataset_id TEXT,source_row INTEGER,source_id TEXT,name TEXT,barcode TEXT,record_url TEXT,basis TEXT,kcal REAL,protein_g REAL,carbs_g REAL,fat_g REAL,payload_format TEXT,payload BLOB);
        CREATE INDEX ix_dataset_row ON records(dataset_id,source_row);
        CREATE TABLE coverage(subject TEXT, status TEXT);
        INSERT INTO coverage VALUES ('licensed feed','requires credentials');
        """)
        self.tmp=tempfile.TemporaryDirectory()
        self.dir=Path(self.tmp.name)

    def tearDown(self):
        self.db.close();self.tmp.cleanup()

    def dataset(self, key, n, extra=None):
        self.db.execute("INSERT INTO datasets VALUES(?,?,?,?,?,?,?,?,?)",(key,key,"https://example.org/s","https://example.org/data","r1","CC0","fixture",n,json.dumps(extra or {})))

    def food(self, key, ordinal, obj, name="Food", kind="json-zlib"):
        if kind=="json-zlib": b=json.dumps(obj,ensure_ascii=False,separators=(",",":")).encode()
        else:b=obj
        self.db.execute("INSERT INTO records VALUES(NULL,?,?,?,?,?,?,?,?,?,?,?,?,?)",(key,ordinal,None,name,"000123","https://example.org/food","100g",0,None,2.0,3.0,kind,zlib.compress(b)))

    def test_all_typed_duplicates_shards_and_zip_parity(self):
        self.dataset("nested",3)
        raw={"nested":[0,None,"0",{"line":"A\nB"}],"bar":"001"}
        for i in [4,4,7]:self.food("nested",i,raw)
        self.dataset("katori_india",1)
        self.food("katori_india",1,{"one":"", "two":"\\N", "three":"x\ty\nz\r☕"},name=None)
        tree=self.dir/'tree';tree.mkdir()
        d=e.run(self.db,None,e.Sink(directory=tree),span=2)
        self.assertEqual(d["rows"],4)
        lines=list((tree/'data/nested').rglob("*.jsonl"))
        self.assertEqual(sorted(len(p.read_text().splitlines()) for p in lines),[1,2])
        for f in lines:
            for line in f.read_text().splitlines():self.assertEqual(json.loads(line)["raw"],raw)
        tsv=next((tree/'data/katori_india').rglob("*.tsv")).read_text().splitlines()
        self.assertEqual(len(tsv),2)
        cells=tsv[1].split("\t")
        self.assertEqual(cells[1],r"\N")
        self.assertEqual(cells[-3:],["",r"\\N",r"x\ty\nz\r☕"])
        self.assertTrue((tree/'metadata/coverage.json').exists())
        zs=[]
        for i in range(2):
            loc=self.dir/str(i)
            with zipfile.ZipFile(loc,"w") as archive:e.run(self.db,None,e.Sink(archive=archive),2)
            with zipfile.ZipFile(loc) as z:
                self.assertIsNone(z.testzip())
                for member in z.namelist():self.assertEqual((tree/member).read_bytes(),z.read(member))
            zs.append(loc.read_bytes())
        self.assertEqual(zs[0],zs[1])

    def test_original_native_tsv_replay_and_sharding(self):
        lines=[b"001\tA\r\n",b"002\tB\r\n",b"002\tB"]
        original=b"code\tname\r\n"+b"".join(lines)
        self.dataset("off_world_tsv",3,{"columns":["code","name"],"header_terminator":"CRLF","sha256_decompressed":hashlib.sha256(original).hexdigest()})
        for i,ln in enumerate(lines,1):self.food("off_world_tsv",i,ln,kind="tsv-zlib")
        buf=io.BytesIO();self.assertEqual(e.original_off(self.db,buf),hashlib.sha256(original).hexdigest())
        self.assertEqual(buf.getvalue(),original)
        e.run(self.db,None,e.Sink(directory=self.dir),span=2)
        shards=sorted(self.dir.rglob('*.tsv'))
        self.assertEqual(shards[0].read_bytes(),b"code\tname\r\n"+b"".join(lines[:2]))
        self.assertEqual(shards[1].read_bytes(),b"code\tname\r\n"+lines[2])
        manifest=json.loads((self.dir/'data/off_world_tsv/dataset.json').read_text())
        self.assertEqual([s["rows"] for s in manifest["shards"]],[2,1])

    def test_detect_missing_rows_and_unsafe_names(self):
        self.dataset("nested",1)
        with self.assertRaises(ValueError):e.run(self.db,None,e.Sink(directory=self.dir))
        with self.assertRaises(ValueError):e.safe_part("../bad")

if __name__=="__main__": unittest.main()
