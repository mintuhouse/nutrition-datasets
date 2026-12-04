"""SQLite contract used for both published and locally rebuilt indexes."""
SCHEMA = """
CREATE TABLE datasets(dataset_id TEXT PRIMARY KEY,title TEXT NOT NULL,homepage_url TEXT NOT NULL,download_url TEXT,version TEXT,license TEXT,description TEXT,expected_rows INTEGER,extra_json TEXT NOT NULL);
CREATE TABLE records(id INTEGER PRIMARY KEY,dataset_id TEXT NOT NULL REFERENCES datasets(dataset_id),source_row INTEGER NOT NULL,source_id TEXT,name TEXT,barcode TEXT,record_url TEXT NOT NULL,basis TEXT,kcal REAL,protein_g REAL,carbs_g REAL,fat_g REAL,payload_format TEXT NOT NULL,payload BLOB NOT NULL);
CREATE TABLE source_files(dataset_id TEXT NOT NULL,file_name TEXT NOT NULL,url TEXT NOT NULL,sha256 TEXT NOT NULL,size_bytes INTEGER NOT NULL,description TEXT,PRIMARY KEY(dataset_id,file_name));
CREATE TABLE source_file_chunks(dataset_id TEXT NOT NULL,file_name TEXT NOT NULL,chunk_no INTEGER NOT NULL,data BLOB NOT NULL,PRIMARY KEY(dataset_id,file_name,chunk_no)) WITHOUT ROWID;
CREATE TABLE coverage(subject TEXT NOT NULL,status TEXT NOT NULL,source_url TEXT NOT NULL,detail TEXT NOT NULL);
CREATE TABLE audit_links(page INTEGER NOT NULL,label TEXT,url TEXT NOT NULL);
CREATE TABLE archive_info(key TEXT PRIMARY KEY,value TEXT NOT NULL);
"""
INDEX = """
CREATE INDEX ix_barcode ON records(barcode) WHERE barcode IS NOT NULL;
CREATE INDEX ix_dataset_row ON records(dataset_id,source_row);
CREATE INDEX ix_dataset_source ON records(dataset_id,source_id);
CREATE VIRTUAL TABLE name_fts USING fts5(name,content='',detail=none,columnsize=0,tokenize='unicode61 remove_diacritics 2');
INSERT INTO name_fts(rowid,name) SELECT id,name FROM records WHERE name IS NOT NULL AND length(name)>0;
CREATE TABLE dataset_totals AS SELECT dataset_id,COUNT(*) AS rows FROM records GROUP BY dataset_id;
CREATE UNIQUE INDEX ix_dataset_totals ON dataset_totals(dataset_id);
CREATE VIEW dataset_inventory AS SELECT d.dataset_id,d.title,COALESCE(t.rows,0) AS rows,d.version,d.license,d.homepage_url,d.download_url,d.description,d.expected_rows FROM datasets d LEFT JOIN dataset_totals t USING(dataset_id);
CREATE VIEW provenance AS SELECT r.id,r.dataset_id,r.source_row,r.source_id,r.record_url,d.homepage_url,d.download_url,d.version,d.license FROM records r JOIN datasets d USING(dataset_id);
CREATE VIEW food_index AS SELECT id,dataset_id,source_row,source_id,name,barcode,basis,kcal,protein_g,carbs_g,fat_g,record_url FROM records;
"""
FIELDS = ("source_row","source_id","name","barcode","record_url","basis","kcal","protein_g","carbs_g","fat_g")
INSERT = "INSERT INTO records(dataset_id,"+",".join(FIELDS)+",payload_format,payload) VALUES("+",".join(["?"]*13)+")"
