"""Shared rules for source-occurrence corrections."""
import base64
import copy
import hashlib
import json
import math
import pathlib
import re
import sqlite3
import zlib
from urllib.parse import urlsplit

ROOT = pathlib.Path(__file__).resolve().parents[1]
INDEX = ("name", "barcode", "basis", "kcal", "protein_g", "carbs_g", "fat_g")
NUMERIC = {"kcal", "protein_g", "carbs_g", "fat_g"}
DIGEST = re.compile(r"[0-9a-f]{64}")
IDENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
APP_ID = 0x46444331
ABSENT = {"exists": False}

def need(condition, message):
    if not condition:
        raise ValueError(message)

def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        need(key not in result, f"Duplicate JSON key {key!r}")
        result[key] = value
    return result

def parse(text):
    def bad_number(value):
        raise ValueError(f"Non-finite JSON value {value}")
    return json.loads(text, object_pairs_hook=unique_keys, parse_constant=bad_number)

def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))

def pretty(value):
    return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"

def equivalent(a,b):
    if type(a) in (int,float) and type(b) in (int,float):
        return a==b
    if type(a) is not type(b):
        return False
    if isinstance(a,dict):
        return a.keys()==b.keys() and all(equivalent(a[k],b[k]) for k in a)
    if isinstance(a,list):
        return len(a)==len(b) and all(equivalent(x,y) for x,y in zip(a,b))
    return a==b

def sha(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()

def http_url(url):
    if not isinstance(url, str) or any(c.isspace() for c in url):
        return False
    parts = urlsplit(url)
    return parts.scheme in {"https", "http"} and bool(parts.hostname)

def pointer(path):
    need(isinstance(path, str) and path.startswith("/"), f"Invalid JSON pointer {path!r}")
    tokens = path[1:].split("/")
    need(all(not re.search(r"~(?:[^01]|$)", t) for t in tokens), f"Invalid JSON pointer escape in {path}")
    tokens = tuple(t.replace("~1", "/").replace("~0", "~") for t in tokens)
    need(len(tokens) >= 2, "Use /index/<field> or /source/<original field>")
    if tokens[0] == "index":
        need(len(tokens)==2 and tokens[1] in INDEX, f"Unsupported index field {path}")
    else:
        need(tokens[0]=="source", f"Unknown pointer root {path}")
    return tokens

def list_index(token, size):
    need(re.fullmatch(r"0|[1-9][0-9]*",token) is not None, f"Invalid array index {token!r}")
    at=int(token)
    need(at < size, f"Array index out of range: {token}")
    return at

def parent_and_key(document, tokens):
    current = document
    for token in tokens[:-1]:
        if isinstance(current, list):
            current = current[list_index(token,len(current))]
        else:
            need(isinstance(current,dict) and token in current, f"Missing object parent {token!r}")
            current = current[token]
    if isinstance(current,list):
        return current, list_index(tokens[-1],len(current))
    need(isinstance(current,dict), f"Pointer parent of {tokens[-1]!r} is not an object or array")
    return current,tokens[-1]

def value_at(document, path):
    parent,key=parent_and_key(document,pointer(path))
    if isinstance(parent,dict) and key not in parent:
        return ABSENT
    return {"exists":True,"value":parent[key]}

def valid_state(state):
    return (type(state) is dict and type(state.get("exists")) is bool and
            set(state)==({"exists","value"} if state["exists"] else {"exists"}))

def decode_zstd_frame(payload, dictionary):
    try:
        import zstandard
    except ImportError:
        pass
    else:
        decoder = zstandard.ZstdDecompressor(dict_data=zstandard.ZstdCompressionDict(dictionary))
        return decoder.decompress(payload)

    try:
        from compression import zstd
    except ImportError:
        import shutil
        import subprocess
        import tempfile

        need(shutil.which("zstd"), "Install the locked uv environment or zstd to decode a worldwide Open Food Facts row")
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder) / "dictionary"
            path.write_bytes(dictionary)
            return subprocess.run(
                ["zstd", "-q", "-d", "-D", str(path), "-c"], input=payload,
                stdout=subprocess.PIPE, check=True,
            ).stdout
    return zstd.decompress(payload, zstd_dict=zstd.ZstdDict(dictionary))


def read_document(db, target):
    args=[target["dataset"],target["row"]]
    query = ("SELECT r.*,d.version,d.download_url FROM records r JOIN datasets d USING(dataset_id) "
             "WHERE r.dataset_id=? AND r.source_row=?")
    if "source_id" in target:
        query += " AND r.source_id IS ?"
        args.append(target["source_id"])
    rows=db.execute(query+" LIMIT 2",args).fetchall()
    need(len(rows)==1, f"Source occurrence missing or ambiguous: {target['dataset']}/{target['row']}")
    row=rows[0]
    raw=row["payload"]
    if row["payload_format"]=="json-zlib":
        source=json.loads(zlib.decompress(raw))
    elif row["payload_format"] in ("json-zstd", "json-zstd-dict"):
        from payload_codec import unpack
        fmt = row["payload_format"]
        meta = json.loads(db.execute("SELECT extra_json FROM datasets WHERE dataset_id=?", (row["dataset_id"],)).fetchone()[0]) if fmt.endswith("-dict") else None
        source = json.loads(unpack(fmt, raw, meta))
    elif row["payload_format"] in ("tsv-zstd-dict","tsv-zlib","tsv-zstd"):
        meta=json.loads(db.execute("SELECT extra_json FROM datasets WHERE dataset_id=?",(row["dataset_id"],)).fetchone()[0])
        if row["payload_format"]=="tsv-zstd-dict":
            dictionary=base64.b64decode(meta["zstd_dict_base64"],validate=True)
            raw = decode_zstd_frame(raw, dictionary)
        elif row["payload_format"] == "tsv-zstd":
            from payload_codec import unpack
            raw = unpack("tsv-zstd", raw)
        else:
            raw=zlib.decompress(raw)
        values=raw.rstrip(b"\r\n").decode("utf-8").split("\t")
        need(len(values)==len(meta["columns"]),"The source TSV row does not match its column manifest")
        source=dict(zip(meta["columns"],values))
    else:
        raise ValueError(f"Unsupported payload encoding {row['payload_format']!r}")
    anchor={"dataset":row["dataset_id"],"row":row["source_row"],"source_id":row["source_id"],
            "version":row["version"],"record_url":row["record_url"],"download_url":row["download_url"]}
    doc={"index":{k:row[k] for k in INDEX},"source":source}
    anchor["record_sha256"]=sha({"identity":anchor.copy(),"record":doc})
    return anchor,doc

def open_archive(path):
    db=sqlite3.connect(pathlib.Path(path).resolve().as_uri()+"?mode=ro",uri=True)
    db.row_factory=sqlite3.Row
    return db

def check_target(target):
    need(type(target) is dict and set(target)=={"dataset","row","source_id","version","record_url","download_url","record_sha256"},"Invalid target fields")
    need(isinstance(target["dataset"],str) and IDENT.fullmatch(target["dataset"]),"Invalid dataset ID")
    need(type(target["row"]) is int and target["row"]>=0,"Invalid source row")
    for key in ("source_id","version","download_url"):
        need(target[key] is None or isinstance(target[key],str),f"Invalid {key}")
    need(isinstance(target["record_url"],str) and bool(target["record_url"]),"Missing original source link")
    need(isinstance(target["record_sha256"],str) and DIGEST.fullmatch(target["record_sha256"]),"Invalid record digest")

def check_change(path,state):
    tokens=pointer(path)
    need(valid_state(state),f"Invalid after value at {path}")
    if tokens[0]=="index":
        need(state["exists"],"Set a missing index value to null")
        value=state["value"]
        if value is None:
            return
        if tokens[1] in NUMERIC:
            need(type(value) in (float,int) and math.isfinite(value) and value>=0,f"Expected a nonnegative nutrient number at {path}")
        else:
            need(isinstance(value,str),f"Expected text at {path}")

def verify_pair(patch,witness):
    need(type(patch) is dict and set(patch)=={"format","target","witness_sha256","evidence","reason","changes"} and type(patch["format"]) is int and patch["format"]==1,"Invalid correction fields/format")
    need(type(witness) is dict and set(witness)=={"format","target","fields"} and type(witness["format"]) is int and witness["format"]==1,"Invalid witness fields/format")
    target=patch["target"];check_target(target)
    need(witness["target"]==target,"Witness refers to a different source occurrence")
    need(sha(witness)==patch["witness_sha256"],"Witness hash mismatch")
    need(isinstance(patch["reason"],str) and bool(patch["reason"].strip()),"Supply a correction reason")
    need(isinstance(patch["evidence"],list) and len(patch["evidence"])>0 and all(http_url(x) for x in patch["evidence"]),"Supply at least one HTTP(S) evidence URL")
    changes=patch["changes"];need(isinstance(changes,list) and changes,"A correction requires at least one change")
    seen=[]
    need(isinstance(witness["fields"],dict),"Invalid witness fields")
    for change in changes:
        need(type(change) is dict and set(change)=={"path","after"},"Invalid change entry")
        path=change["path"];tokens=pointer(path);after=change["after"]
        need(not any(tokens[:len(t)]==t or t[:len(tokens)]==tokens for t in seen),f"Repeated or overlapping pointer {path}")
        seen.append(tokens)
        need(path in witness["fields"] and valid_state(witness["fields"][path]),f"Missing valid original value for {path}")
        check_change(path,after)
        need(not equivalent(after,witness["fields"][path]),f"No value change at {path}")
    need(set(witness["fields"])=={c["path"] for c in changes},"Unrelated values in witness")

def corrected(document,anchor,patch,witness):
    verify_pair(patch,witness)
    need(anchor==patch["target"],"Source identity, release or full record digest changed; regenerate the witness")
    result=copy.deepcopy(document)
    for change in patch["changes"]:
        path=change["path"];after=change["after"]
        need(equivalent(value_at(document,path),witness["fields"][path]),f"Original value mismatch at {path}")
        parent,key=parent_and_key(result,pointer(path))
        if after["exists"]:
            parent[key]=after["value"]
        else:
            need(isinstance(parent,dict),"Remove an array item by replacing its parent array explicitly")
            del parent[key]
    return result

def pairs(repo):
    croot=pathlib.Path(repo)/"corrections";wroot=pathlib.Path(repo)/"witnesses"
    for folder in (croot, wroot):
        need(not folder.exists() or folder.is_dir(), f"Review path is not a directory: {folder}")
    paths=sorted(p.relative_to(croot) for p in croot.rglob("*.json"))
    wpaths={p.relative_to(wroot) for p in wroot.rglob("*.json")}
    need(set(paths)==wpaths,"Each correction requires a matching witness at the same relative path")
    for rel in paths:
        patch=parse((croot/rel).read_bytes());witness=parse((wroot/rel).read_bytes())
        verify_pair(patch,witness)
        target=patch["target"]
        need(rel==pathlib.Path(target["dataset"])/f"{target['row']}.json",f"Incorrect filename for target {rel}")
        yield patch,witness

def create_pair(repo, db, dataset, row, edits, evidence, reason):
    need(isinstance(dataset,str) and IDENT.fullmatch(dataset),"Invalid dataset ID")
    anchor,doc=read_document(db,{"dataset":dataset,"row":row})
    fields={p:value_at(doc,p) for p,_ in edits}
    witness={"format":1,"target":anchor,"fields":fields}
    patch={"format":1,"target":anchor,"witness_sha256":sha(witness),"evidence":evidence,
           "reason":reason,"changes":[{"path":p,"after":a} for p,a in edits]}
    corrected(doc,anchor,patch,witness)
    destinations=[(pathlib.Path(repo)/folder/dataset/f"{row}.json",obj) 
                  for folder,obj in (("witnesses",witness),("corrections",patch))]
    need(not any(p.exists() for p,_ in destinations),"Occurrence already has a proposal. Edit its existing correction file.")
    created=[]
    try:
        for p,obj in destinations:
            p.parent.mkdir(parents=True,exist_ok=True)
            with p.open("x",encoding="utf-8") as f:
                created.append(p)
                f.write(pretty(obj))
    except BaseException:
        for p in created:
            p.unlink(missing_ok=True)
        raise
    return created
