import hashlib
import json
import pathlib
import sqlite3
import sys
import tempfile
import unittest
import zlib

sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/"scripts"))
from apply import build
from correction import create_pair, decode_zstd_frame, open_archive, pairs, parse, sha

class TestCorrection(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root=pathlib.Path(self.tmp.name)
        self.db=self.root/"archive.sqlite"; self.overlay=self.root/"reviewed.sqlite"
        for folder in ["witnesses","corrections"]:(self.root/folder).mkdir()
        db=sqlite3.connect(self.db)
        db.executescript("""
        CREATE TABLE datasets(dataset_id TEXT PRIMARY KEY,version TEXT,download_url TEXT,extra_json TEXT);
        CREATE TABLE records(id INTEGER PRIMARY KEY,dataset_id TEXT,source_row INTEGER,source_id TEXT,name TEXT,
            barcode TEXT,record_url TEXT,basis TEXT,kcal REAL,protein_g REAL,carbs_g REAL,fat_g REAL,
            payload_format TEXT,payload BLOB);
        """)
        for ds in ("a","b"):
            db.execute("INSERT INTO datasets VALUES(?,?,?,?)",(ds,"v1","https://example.org/foods.csv","{}"))
            for row in (1,2):
                raw={"nutrients":{"energy_kcal":70,"estimate":None,"a/b":[{"~q":4}]}}
                payload=zlib.compress(json.dumps(raw).encode())
                db.execute("""INSERT INTO records(dataset_id,source_row,source_id,name,barcode,record_url,basis,
                           kcal,protein_g,carbs_g,fat_g,payload_format,payload) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                           (ds,row,"same","Example milk","00001234","https://example.org/food","100mL",70,4,4,3,"json-zlib",payload))
        db.commit(); db.close()
    def test_locked_zstandard_dependency_decodes_dictionary_frame(self):
        import zstandard

        dictionary = b"barcode\tname\tprotein\tenergy\n"
        row = b"8901262150064\tMilk\t3.1\t60\n"
        compressor = zstandard.ZstdCompressor(dict_data=zstandard.ZstdCompressionDict(dictionary))
        self.assertEqual(decode_zstd_frame(compressor.compress(row), dictionary), row)

    def proposal(self,row=1,edits=None):
        if edits is None:edits=[("/index/kcal",{"exists":True,"value":55}),("/source/nutrients/energy_kcal",{"exists":True,"value":55})]
        db=open_archive(self.db)
        try:
            return create_pair(self.root,db,"a",row,edits,["https://example.org/panel"],"Synthetic fixture for release tests.")
        finally:db.close()
    def test_duplicate_occurrences_release_and_idempotence(self):
        digest=hashlib.sha256(self.db.read_bytes()).hexdigest()
        self.proposal()
        for _ in range(2):
            self.assertEqual(build(self.root,self.db,self.overlay),1)
        c=sqlite3.connect(self.overlay)
        try:
            saved=c.execute("SELECT dataset_id,source_row,kcal,barcode,source_json FROM corrected_records").fetchall()
        finally:c.close()
        self.assertEqual(saved[0][:4],("a",1,55,"00001234"));self.assertEqual(len(saved),1)
        self.assertEqual(json.loads(saved[0][4])["nutrients"]["energy_kcal"],55)
        reader=sqlite3.connect(self.db)
        reader.execute("ATTACH DATABASE ? AS review",(str(self.overlay),))
        resolved=reader.execute("""SELECT CASE WHEN o.dataset_id IS NULL THEN r.kcal ELSE o.kcal END
          FROM records r LEFT JOIN review.corrected_records o
          ON (r.dataset_id,r.source_row)=(o.dataset_id,o.source_row) ORDER BY r.id""").fetchall()
        reader.close()
        self.assertEqual(resolved,[(55,),(70,),(70,),(70,)])
        self.assertEqual(hashlib.sha256(self.db.read_bytes()).hexdigest(),digest)
        c=sqlite3.connect(self.db);self.assertEqual(c.execute("SELECT count(*) FROM records WHERE kcal=70").fetchone()[0],4);c.close()
    def test_tampering_offline_online_and_source_rebase(self):
        witness_path,patch_path=self.proposal()
        original=witness_path.read_bytes()
        w=json.loads(original);w["fields"]["/index/kcal"]["value"]=71
        witness_path.write_text(json.dumps(w))
        with self.assertRaisesRegex(ValueError,"hash"):list(pairs(self.root))
        p=json.loads(patch_path.read_bytes());p["witness_sha256"]=sha(w);patch_path.write_text(json.dumps(p))
        self.assertEqual(len(list(pairs(self.root))),1)
        with self.assertRaisesRegex(ValueError,"Original value"):build(self.root,self.db,self.overlay)
        self.assertFalse(self.overlay.exists())
        c=sqlite3.connect(self.db);c.execute("UPDATE datasets SET version='v2'");c.commit();c.close()
        with self.assertRaisesRegex(ValueError,"release"):build(self.root,self.db,self.overlay)
    def test_escaped_paths_null_add_delete_and_projections(self):
        edits=[("/source/nutrients/a~1b/0/~0q",{"exists":True,"value":7}),
               ("/source/nutrients/estimate",{"exists":False}),("/source/nutrients/new",{"exists":True,"value":None}),
               ("/index/name",{"exists":True,"value":None})]
        self.proposal(edits=edits);build(self.root,self.db,self.overlay)
        c=sqlite3.connect(self.overlay);row=c.execute("SELECT name,source_json FROM corrected_records").fetchone();c.close()
        result=json.loads(row[1])["nutrients"]
        self.assertIsNone(row[0]);self.assertIsNone(result["new"]);self.assertNotIn("estimate",result);self.assertEqual(result["a/b"][0]["~q"],7)
    def test_stale_second_record_keeps_previous_sidecar(self):
        self.proposal(); build(self.root,self.db,self.overlay);old=self.overlay.read_bytes()
        self.proposal(2)
        c=sqlite3.connect(self.db);c.execute("UPDATE records SET name='new observation' WHERE dataset_id='a' AND source_row=2");c.commit();c.close()
        with self.assertRaisesRegex(ValueError,"digest"):build(self.root,self.db,self.overlay)
        self.assertEqual(old,self.overlay.read_bytes())
    def test_invalid_edits_and_protect_original(self):
        for paths in [[("/index/kcal",{"exists":True,"value":70})],
                      [("/index/kcal",{"exists":True,"value":True})],
                      [("/source/nutrients",{"exists":True,"value":{}}),("/source/nutrients/energy_kcal",{"exists":True,"value":101})],
                      [("/index/source_id",{"exists":True,"value":"bad"})]]:
            with self.assertRaises(ValueError):self.proposal(edits=paths)
        with self.assertRaisesRegex(ValueError,"separate"):build(self.root,self.db,self.db)
        with self.assertRaises(ValueError):parse('{"a":1,"a":2}')
        with self.assertRaises(ValueError):parse('{"a":NaN}')
    def test_removed_proposal_rebuilds_clean_empty_sidecar(self):
        p=self.proposal()
        build(self.root,self.db,self.overlay)
        for f in p:f.unlink()
        self.assertEqual(build(self.root,self.db,self.overlay),0)
