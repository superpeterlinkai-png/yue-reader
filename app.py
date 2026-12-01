"""Local academic PDF library. Originals stay untouched; derived state lives in data/."""
from __future__ import annotations

import hashlib
import io
import json
import logging
import mimetypes
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
import uuid
import zipfile
from datetime import datetime, timezone
from urllib.parse import urlparse

from flask import Flask, abort, has_request_context, jsonify, request, send_file, send_from_directory
from werkzeug.exceptions import HTTPException
from werkzeug.utils import secure_filename

import pdf_engine
import translator
import document_translation
from metadata_clean import clean_title, clean_author
from readerconfig import data_dir
from chinese_search import query_variants

ROOT = Path(__file__).resolve().parent
DEFAULT_SOURCES = []
DATA = data_dir()
DATA.mkdir(parents=True, exist_ok=True)
DB = DATA / "library.sqlite3"
app = Flask(__name__, static_folder=str(ROOT / "static"))
app.config["MAX_CONTENT_LENGTH"] = 512 * 1024 * 1024
app.json.ensure_ascii = False
scan_lock = threading.Lock()
ingest_lock = threading.Lock()
state_lock = threading.Lock()
ocr_job_lock = threading.Lock()
ocr_submit_lock = threading.Lock()
scan_state = {"running": False, "done": 0, "total": 0, "current": "", "errors": []}
FTS = False


class ClosingConnection(sqlite3.Connection):
    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect():
    con = sqlite3.connect(DB, timeout=30, factory=ClosingConnection)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA busy_timeout=30000")
    return con


def init_db():
    global FTS
    with connect() as con:
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript("""
        CREATE TABLE IF NOT EXISTS docs (
          id INTEGER PRIMARY KEY, sha256 TEXT, path TEXT NOT NULL, filename TEXT NOT NULL,
          source TEXT NOT NULL, title TEXT NOT NULL, author TEXT DEFAULT '', year TEXT DEFAULT '',
          journal TEXT DEFAULT '', doi TEXT DEFAULT '', publisher TEXT DEFAULT '', tags TEXT DEFAULT '[]',
          favorite INTEGER DEFAULT 0, read_page INTEGER DEFAULT 0, page_count INTEGER NOT NULL,
          has_text INTEGER DEFAULT 0, outline TEXT DEFAULT '[]', outline_source TEXT DEFAULT 'none',
          page_offset INTEGER, mtime REAL, size INTEGER, created_at TEXT, last_read TEXT,
          status TEXT DEFAULT 'unread', metadata_edited INTEGER DEFAULT 0, content_changed INTEGER DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS docs_hash ON docs(sha256);
        CREATE TABLE IF NOT EXISTS files (
          path TEXT PRIMARY KEY, doc_id INTEGER NOT NULL REFERENCES docs(id) ON DELETE CASCADE,
          source TEXT, mtime REAL, size INTEGER
        );
        CREATE TABLE IF NOT EXISTS pages (
          id INTEGER PRIMARY KEY, doc_id INTEGER NOT NULL REFERENCES docs(id) ON DELETE CASCADE,
          page INTEGER NOT NULL, text TEXT DEFAULT '', label TEXT, ocr INTEGER DEFAULT 0,
          UNIQUE(doc_id,page)
        );
        CREATE INDEX IF NOT EXISTS pages_doc ON pages(doc_id);
        CREATE TABLE IF NOT EXISTS notes (
          id INTEGER PRIMARY KEY, doc_id INTEGER NOT NULL REFERENCES docs(id) ON DELETE CASCADE,
          page INTEGER NOT NULL, quote TEXT DEFAULT '', note TEXT DEFAULT '', color TEXT DEFAULT 'yellow',
          rects TEXT DEFAULT '[]', kind TEXT DEFAULT 'highlight', tags TEXT DEFAULT '[]', created_at TEXT
        );
        CREATE INDEX IF NOT EXISTS notes_doc ON notes(doc_id);
        CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE IF NOT EXISTS collections (
          id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL COLLATE NOCASE UNIQUE,
          created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS doc_collections (
          doc_id INTEGER NOT NULL REFERENCES docs(id) ON DELETE CASCADE,
          collection_id INTEGER NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
          PRIMARY KEY(doc_id,collection_id)
        );
        CREATE INDEX IF NOT EXISTS doc_collections_collection ON doc_collections(collection_id,doc_id);
        CREATE INDEX IF NOT EXISTS files_doc ON files(doc_id);
        CREATE TABLE IF NOT EXISTS ocr_jobs (
          id TEXT PRIMARY KEY, doc_id INTEGER NOT NULL REFERENCES docs(id) ON DELETE CASCADE,
          start_page INTEGER NOT NULL, end_page INTEGER NOT NULL, total INTEGER NOT NULL,
          done INTEGER DEFAULT 0, skipped INTEGER DEFAULT 0, current_page INTEGER,
          status TEXT NOT NULL DEFAULT 'queued', force INTEGER DEFAULT 0,
          cancel_requested INTEGER DEFAULT 0, errors TEXT DEFAULT '[]',
          created_at TEXT, updated_at TEXT
        );
        """)
        columns={r[1] for r in con.execute('PRAGMA table_info(pages)')}
        for name,typ in [('ocr_words','TEXT'),('ocr_width','INTEGER'),('ocr_height','INTEGER'),('ocr_engine','TEXT')]:
            if name not in columns:
                con.execute(f'ALTER TABLE pages ADD COLUMN {name} {typ}')
        con.execute("UPDATE ocr_jobs SET status='interrupted',updated_at=? WHERE status IN ('queued','running')",(now(),))
        con.execute("INSERT OR IGNORE INTO settings VALUES ('sources',?)", (json.dumps(DEFAULT_SOURCES, ensure_ascii=False),))
        try:
            con.executescript("""
            CREATE VIRTUAL TABLE IF NOT EXISTS pages_fts USING fts5(text,content='pages',content_rowid='id',tokenize='trigram');
            CREATE TRIGGER IF NOT EXISTS pages_ai AFTER INSERT ON pages BEGIN
              INSERT INTO pages_fts(rowid,text) VALUES(new.id,new.text);
            END;
            CREATE TRIGGER IF NOT EXISTS pages_ad AFTER DELETE ON pages BEGIN
              INSERT INTO pages_fts(pages_fts,rowid,text) VALUES('delete',old.id,old.text);
            END;
            CREATE TRIGGER IF NOT EXISTS pages_au AFTER UPDATE ON pages BEGIN
              INSERT INTO pages_fts(pages_fts,rowid,text) VALUES('delete',old.id,old.text);
              INSERT INTO pages_fts(rowid,text) VALUES(new.id,new.text);
            END;
            """)
            FTS = True
        except sqlite3.OperationalError:
            FTS = False


def sources():
    with connect() as con:
        return json.loads(con.execute("SELECT value FROM settings WHERE key='sources'").fetchone()[0])


def set_scan(**kwargs):
    with state_lock:
        scan_state.update(kwargs)


def add_scan_error(text):
    with state_lock:
        scan_state["errors"] = (scan_state["errors"] + [text])[-40:]


def fingerprint(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def ingest(path, source):
    path = Path(path).resolve()
    stat = path.stat()
    with ingest_lock:
        with connect() as con:
            existing = con.execute("SELECT * FROM files WHERE path=?", (str(path),)).fetchone()
            if existing and existing["mtime"] == stat.st_mtime and existing["size"] == stat.st_size:
                return existing["doc_id"]
        sha = fingerprint(path)
        with connect() as con:
            duplicate = con.execute("SELECT id FROM docs WHERE sha256=? LIMIT 1", (sha,)).fetchone()
            if duplicate:
                doc_id = duplicate[0]
                con.execute("INSERT OR REPLACE INTO files VALUES(?,?,?,?,?)", (str(path), doc_id, source, stat.st_mtime, stat.st_size))
                return doc_id
        info = pdf_engine.inspect_pdf(str(path))
        title = (info.get("title") or path.stem).strip() or path.stem
        with connect() as con:
            # Retain notes and reader state if this is the only path for a revised file.
            if existing and con.execute("SELECT COUNT(*) FROM files WHERE doc_id=?", (existing["doc_id"],)).fetchone()[0] == 1:
                doc_id = existing["doc_id"]
                con.execute("""UPDATE docs SET sha256=?,path=?,filename=?,source=?,page_count=?,has_text=?,mtime=?,size=?,content_changed=1,
                    title=CASE WHEN metadata_edited=0 THEN ? ELSE title END,
                    author=CASE WHEN metadata_edited=0 THEN ? ELSE author END,
                    outline=CASE WHEN outline_source='manual' THEN outline ELSE ? END,
                    outline_source=CASE WHEN outline_source='manual' THEN outline_source ELSE ? END WHERE id=?""",
                    (sha,str(path),path.name,source,info["page_count"],int(info.get("has_text",False)),stat.st_mtime,stat.st_size,
                     title,info.get("author", ""),json.dumps(info.get("outline",[]),ensure_ascii=False),info.get("outline_source","none"),doc_id))
                con.execute("DELETE FROM pages WHERE doc_id=?", (doc_id,))
            else:
                cur = con.execute("""INSERT INTO docs(sha256,path,filename,source,title,author,page_count,has_text,outline,outline_source,mtime,size,created_at)
                     VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""", (sha,str(path),path.name,source,title,info.get("author", ""),info["page_count"],
                     int(info.get("has_text",False)),json.dumps(info.get("outline",[]),ensure_ascii=False),info.get("outline_source","none"),stat.st_mtime,stat.st_size,now()))
                doc_id = cur.lastrowid
            con.execute("INSERT OR REPLACE INTO files VALUES(?,?,?,?,?)", (str(path),doc_id,source,stat.st_mtime,stat.st_size))
            con.executemany("INSERT INTO pages(doc_id,page,text,label) VALUES(?,?,?,?)",
                [(doc_id,p["page"],p.get("text", ""),p.get("label")) for p in info.get("pages",[])])
        return doc_id


def backfill_engine_v3():
    """One-time upgrade for cleanup and verified heading/contents candidates.

    Only derived, untouched fields are updated. Each PDF is handled in a short
    transaction, so browsing remains available and a manual edit made while the
    extraction is running wins over the migration.
    """
    with connect() as con:
        version=con.execute("SELECT value FROM settings WHERE key='engine_version'").fetchone()
        if version and int(version[0])>=3:
            return
        records=con.execute('SELECT id,title,author,filename FROM docs WHERE metadata_edited=0').fetchall()
        for row in records:
            title=clean_title(row['title'],row['filename'])
            author=clean_author(row['author'])
            if title!=row['title'] or author!=row['author']:
                con.execute('UPDATE docs SET title=?,author=? WHERE id=? AND metadata_edited=0 AND title=? AND author=?',
                    (title,author,row['id'],row['title'],row['author']))
        pending=con.execute("SELECT id,title FROM docs WHERE outline_source IN ('none','candidate','needs_ocr') ORDER BY id").fetchall()
    for i,row in enumerate(pending):
        set_scan(current=f"正在更新候选目录 {i+1}/{len(pending)}：{row['title']}",done=i,total=len(pending))
        try:
            result=pdf_engine.generate_outline(doc_path(row['id']))
            items=result.get('items',[])
            source=result.get('source','candidate' if items else 'none')
            with connect() as con:
                # Retain useful OCR-only candidates if the PDF still has no
                # embedded text, and do not overwrite a manual edit made now.
                if not items and source=='needs_ocr':
                    cached=con.execute('SELECT page,text FROM pages WHERE doc_id=? AND ocr=1 ORDER BY page',(row['id'],)).fetchall()
                    if cached:
                        items=outline_from_ocr(cached)
                        if items: source='candidate'
                con.execute("UPDATE docs SET outline=?,outline_source=? WHERE id=? AND outline_source IN ('none','candidate','needs_ocr')",
                    (json.dumps(items,ensure_ascii=False),source,row['id']))
        except Exception as exc:
            logging.exception('Cannot backfill outline for document %s',row['id'])
            add_scan_error(f"目录补充失败：{row['title']}：{str(exc)[:120]}")
    with connect() as con:
        con.execute("INSERT INTO settings(key,value) VALUES('engine_version','3') ON CONFLICT(key) DO UPDATE SET value='3'")


def clean_placeholder_metadata_once():
    """Refresh only untouched metadata fields; never re-extract text or outlines."""
    with connect() as con:
        if con.execute("SELECT 1 FROM settings WHERE key='metadata_cleanup_version' AND value='1'").fetchone(): return
        for row in con.execute('SELECT id,title,author,filename FROM docs WHERE metadata_edited=0').fetchall():
            title=clean_title(row['title'],row['filename']); author=clean_author(row['author'])
            if title!=row['title'] or author!=row['author']:
                con.execute('UPDATE docs SET title=?,author=? WHERE id=? AND metadata_edited=0',(title,author,row['id']))
        con.execute("INSERT INTO settings(key,value) VALUES('metadata_cleanup_version','1') ON CONFLICT(key) DO UPDATE SET value='1'")


def scan_worker():
    if not scan_lock.acquire(blocking=False):
        return
    try:
        set_scan(running=True, done=0, total=0, current="正在查找 PDF", errors=[])
        clean_placeholder_metadata_once()
        backfill_engine_v3()
        set_scan(current="正在查找 PDF",done=0,total=0)
        found = []
        seen = set()
        for source in sources():
            folder = Path(source)
            if not folder.is_dir():
                add_scan_error(f"目录不可用：{source}")
                continue
            for base, dirs, files in os.walk(folder, followlinks=False):
                dirs[:] = [d for d in dirs if not d.startswith('.') and d not in ('$RECYCLE.BIN', 'node_modules')]
                for name in files:
                    if name.lower().endswith('.pdf'):
                        path = str(Path(base, name).resolve())
                        key = os.path.normcase(path)
                        if key not in seen:
                            seen.add(key)
                            found.append((path, source))
        set_scan(total=len(found))
        for i, (path, source) in enumerate(found):
            set_scan(current=Path(path).name)
            try:
                ingest(path, source)
            except Exception as exc:
                logging.exception("Cannot index %s", path)
                add_scan_error(f"{Path(path).name}：{str(exc)[:180]}")
            set_scan(done=i+1)
    finally:
        set_scan(running=False, current="")
        scan_lock.release()


def launch_scan():
    if scan_lock.locked():
        return False
    threading.Thread(target=scan_worker, daemon=True, name="library-scan").start()
    return True


def periodic_scan():
    launch_scan()
    while True:
        time.sleep(300)
        launch_scan()


def parse_json(value, default):
    try:
        return json.loads(value)
    except (ValueError,TypeError):
        return default


def doc_json(row, con=None):
    d = dict(row)
    title=str(d.get('title') or '').strip()
    if not d.get('metadata_edited') and (title.casefold() in ('anonymous','(anonymous)','untitled')
            or re.fullmatch(r'\d+\.tif',title,re.IGNORECASE) or re.fullmatch(r'.+\.qxd',title,re.IGNORECASE)):
        d['title']=re.sub(r'\.pdf$','',d.get('filename') or '',flags=re.IGNORECASE)
    d.pop("sha256",None)
    d["tags"] = parse_json(d.get("tags"),[])
    d["favorite"] = bool(d.get("favorite"))
    d["has_text"] = bool(d.get("has_text"))
    d["outline"] = parse_json(d.get("outline"),[])
    if con:
        d["duplicate_count"] = max(0,con.execute("SELECT COUNT(*) FROM files WHERE doc_id=?",(d["id"],)).fetchone()[0]-1)
        d["note_count"] = con.execute("SELECT COUNT(*) FROM notes WHERE doc_id=?",(d["id"],)).fetchone()[0]
        d['collections']=[dict(r) for r in con.execute('SELECT c.id,c.name FROM collections c JOIN doc_collections dc ON dc.collection_id=c.id WHERE dc.doc_id=? ORDER BY c.name COLLATE NOCASE,c.id',(d['id'],))]
        files=con.execute('SELECT path,source FROM files WHERE doc_id=? ORDER BY CASE WHEN path=? THEN 0 ELSE 1 END,path',(d['id'],d['path'])).fetchall()
        chosen=files[0] if files else {'path':d['path'],'source':d['source']}
        if has_request_context():
            folder=request.args.get('folder','')
            selected_source=request.args.get('source','')
            if folder:
                chosen=next((f for f in files if path_is_within(Path(f['path']).parent,folder,exact=request.args.get('folder_exact')=='1')),chosen)
            elif selected_source:
                chosen=next((f for f in files if normalized_path(f['source'])==normalized_path(selected_source)),chosen)
        parent=Path(chosen['path']).parent
        d['folder_absolute']=str(parent)
        d['folder_source']=str(chosen['source'])
        try:
            relative=parent.relative_to(Path(chosen['source'])).as_posix()
            d['folder_path']='' if relative=='.' else relative
        except ValueError:
            d['folder_path']=str(parent)
    return d


def normalized_path(value):
    return os.path.normcase(os.path.abspath(os.path.normpath(str(value))))


def path_is_within(path,folder,exact=False):
    path=normalized_path(path); folder=normalized_path(folder)
    return path==folder or (not exact and path.startswith(folder.rstrip('\\/')+os.sep))


def folder_name_key(name):
    match=re.match(r'^([一二三四五六七八九]?十[一二三四五六七八九]?|[一二三四五六七八九])[、.．\s]',name)
    if not match: return (1,0,name.casefold())
    digits={char:value for value,char in enumerate('一二三四五六七八九',1)}
    prefix=match.group(1)
    if '十' in prefix:
        tens,ones=prefix.split('十')
        number=digits.get(tens,1)*10+digits.get(ones,0)
    else: number=digits[prefix]
    return (0,number,name.casefold())


def collection_json(row,con):
    value=dict(row)
    value['count']=con.execute('SELECT COUNT(*) FROM doc_collections WHERE collection_id=?',(value['id'],)).fetchone()[0]
    return value


def get_collection(collection_id,con):
    row=con.execute('SELECT * FROM collections WHERE id=?',(collection_id,)).fetchone()
    if not row: abort(404,description='文献集不存在')
    return row


def validated_doc_ids(value,con):
    if not isinstance(value,list) or not value or len(value)>5000:
        abort(400,description='请选择 1–5000 篇文献')
    ids=[]
    for item in value:
        if isinstance(item,bool) or not str(item).isdigit() or int(item)<1:
            abort(400,description='文献编号无效')
        if int(item) not in ids: ids.append(int(item))
    existing={r[0] for r in con.execute('SELECT id FROM docs WHERE id IN ('+','.join('?' for _ in ids)+')',ids)}
    if len(existing)!=len(ids): abort(404,description='部分文献已不存在，请刷新列表后重试')
    return ids


def validated_collection_name(value):
    if not isinstance(value,str) or not value.strip() or len(value.strip())>120:
        abort(400,description='文献集名称应为 1–120 个字符')
    return value.strip()


def note_json(row):
    d = dict(row)
    d["tags"] = parse_json(d.get("tags"),[])
    d["rects"] = parse_json(d.get("rects"),[])
    return d


def get_doc(doc_id, con=None):
    if con:
        row = con.execute("SELECT * FROM docs WHERE id=?",(doc_id,)).fetchone()
    else:
        with connect() as db:
            row = db.execute("SELECT * FROM docs WHERE id=?",(doc_id,)).fetchone()
    if not row:
        abort(404,description="找不到这篇文献")
    return row


def doc_path(doc_id):
    with connect() as con:
        d = get_doc(doc_id,con)
        paths = [r[0] for r in con.execute("SELECT path FROM files WHERE doc_id=? ORDER BY CASE WHEN path=? THEN 0 ELSE 1 END",(doc_id,d['path']))]
        canonical_mapping=con.execute('SELECT doc_id FROM files WHERE path=?',(d['path'],)).fetchone()
    for p in paths:
        if Path(p).is_file():
            return p
    # A canonical path can be reassigned after one duplicate is overwritten.
    # Never use it for the old record unless it is unclaimed (or still ours)
    # and its contents demonstrably match that old record.
    if not canonical_mapping or canonical_mapping['doc_id']==doc_id:
        fallback=Path(d['path'])
        if fallback.is_file() and d['sha256']:
            try:
                if fingerprint(fallback)==d['sha256']: return str(fallback)
            except OSError:
                pass
    abort(404,description="原 PDF 已移动或所在磁盘不可用，请重新扫描文献来源")


def page_number(d, n):
    try:
        n = int(n)
    except (TypeError,ValueError):
        abort(400,description="页码必须是整数")
    if n<1 or n>d["page_count"]:
        abort(400,description=f"页码应在 1–{d['page_count']} 之间")
    return n


def snippet(text, q, width=170):
    clean = re.sub(r"\s+"," ",text or "").strip()
    variants=q if isinstance(q,(tuple,list)) else (q,)
    found=[clean.lower().find(v.lower()) for v in variants]
    idx=min((i for i in found if i>=0),default=-1)
    start = max(0,idx-50) if idx>=0 else 0
    return ("…" if start else "")+clean[start:start+width]+("…" if len(clean)>start+width else "")


def text_query(q):
    # SQL LIKE fallback handles one/two Chinese characters; long phrases use trigram indexing.
    if FTS and len(q)>=3:
        return "SELECT p.doc_id,p.page,p.text FROM pages_fts JOIN pages p ON p.id=pages_fts.rowid WHERE pages_fts MATCH ?", ['"'+q.replace('"','""')+'"']
    return "SELECT doc_id,page,text FROM pages WHERE instr(lower(text),lower(?))>0", [q]


@app.before_request
def local_only():
    hostname = request.host.split(":")[0].lower()
    if hostname not in ("localhost","127.0.0.1"):
        abort(403,description="此阅读站仅接受本机访问")
    if request.method in ("POST","PUT","PATCH","DELETE"):
        origin = request.headers.get("Origin")
        if origin and origin.rstrip('/') != request.host_url.rstrip('/'):
            abort(403,description="拒绝来自其他网站的修改请求")
        if request.headers.get("Sec-Fetch-Site") == "cross-site":
            abort(403,description="拒绝跨站修改请求")


@app.after_request
def headers(response):
    response.headers["X-Content-Type-Options"]="nosniff"
    response.headers["Referrer-Policy"]="no-referrer"
    response.headers["X-Frame-Options"]="SAMEORIGIN"
    if request.path.startswith('/api/'):
        response.headers["Cache-Control"]="no-store"
    return response


@app.errorhandler(Exception)
def errors(exc):
    if isinstance(exc,HTTPException):
        return jsonify(error=exc.description),exc.code
    logging.exception("Request failed")
    return jsonify(error=str(exc)[:500] or "操作失败，请重试"),500


@app.get('/')
def home():
    return send_from_directory(app.static_folder,'index.html')


@app.get('/api/status')
def status():
    with connect() as con:
        counts={k:con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for k,table in [('documents','docs'),('notes','notes'),('pages','pages')]}
        source_counts=[{"path":s,"count":con.execute("SELECT COUNT(DISTINCT doc_id) FROM files WHERE source=?",(s,)).fetchone()[0],"available":Path(s).is_dir(),"error":"" if Path(s).is_dir() else "目录不存在或所在磁盘不可用"} for s in sources()]
        counts["unread"]=con.execute("SELECT COUNT(*) FROM docs WHERE status='unread'").fetchone()[0]
        counts["favorites"]=con.execute("SELECT COUNT(*) FROM docs WHERE favorite=1").fetchone()[0]
    with state_lock:
        scan=dict(scan_state)
    counts.update(sources=source_counts,scan=scan,ocr_available=pdf_engine.ocr_available(),fts=FTS,
                  app_id='local-academic-reader',app_dir=str(ROOT.resolve()),data_dir=str(DATA.resolve()),pid=os.getpid())
    return jsonify(counts)


@app.post('/api/scan')
def scan():
    data=request.get_json(silent=True) or {}
    if "paths" in data:
        if not isinstance(data['paths'],list):
            abort(400,description="目录必须为列表")
        paths=sources()
        for p in data['paths']:
            folder=Path(str(p)).expanduser().resolve()
            if not folder.is_dir():
                abort(400,description=f"目录不存在：{p}")
            if str(folder) not in paths:
                paths.append(str(folder))
        with connect() as con:
            con.execute("UPDATE settings SET value=? WHERE key='sources'",(json.dumps(paths,ensure_ascii=False),))
    return jsonify(started=launch_scan())


@app.get('/api/library-facets')
def library_facets():
    with connect() as con:
        configured=json.loads(con.execute("SELECT value FROM settings WHERE key='sources'").fetchone()[0])
        files=con.execute('SELECT path,doc_id FROM files').fetchall()
        roots=[]; known=set()
        for source in configured:
            root_path=Path(os.path.abspath(os.path.normpath(source)))
            key=normalized_path(root_path)
            if key in known: continue
            known.add(key)
            root={'path':str(root_path),'name':root_path.name or str(root_path),'_docs':set(),'_children':{}}
            for entry in files:
                parent=Path(entry['path']).parent
                if not path_is_within(parent,root_path): continue
                relative=parent.relative_to(root_path)
                node=root; node['_docs'].add(entry['doc_id']); current=root_path
                for part in relative.parts:
                    current=current/part
                    node=node['_children'].setdefault(os.path.normcase(part),{'path':str(current),'name':part,'_docs':set(),'_children':{}})
                    node['_docs'].add(entry['doc_id'])
            if root['_docs']: roots.append(root)
        def serialize(node):
            return {'path':node['path'],'name':node['name'],'count':len(node['_docs']),
                'children':[serialize(child) for child in sorted(node['_children'].values(),key=lambda n:folder_name_key(n['name']))]}
        tags=[dict(r) for r in con.execute("SELECT t.value AS name,COUNT(DISTINCT d.id) AS count FROM docs d,json_each(d.tags) t WHERE typeof(t.value)='text' AND t.value<>'' GROUP BY t.value ORDER BY t.value COLLATE NOCASE")]
        collections=[collection_json(r,con) for r in con.execute('SELECT * FROM collections ORDER BY name COLLATE NOCASE,id').fetchall()]
        loose_count=con.execute('SELECT COUNT(*) FROM docs d WHERE NOT EXISTS(SELECT 1 FROM doc_collections dc WHERE dc.doc_id=d.id)').fetchone()[0]
    return jsonify(roots=[serialize(root) for root in roots],tags=tags,collections=collections,loose_count=loose_count)


@app.route('/api/collections',methods=['GET','POST'])
def collection_list():
    with connect() as con:
        if request.method=='GET':
            return jsonify(items=[collection_json(r,con) for r in con.execute('SELECT * FROM collections ORDER BY name COLLATE NOCASE,id').fetchall()])
        name=validated_collection_name((request.get_json() or {}).get('name'))
        try:
            cur=con.execute('INSERT INTO collections(name,created_at,updated_at) VALUES(?,?,?)',(name,now(),now()))
        except sqlite3.IntegrityError:
            abort(409,description='已有同名文献集')
        result=collection_json(get_collection(cur.lastrowid,con),con)
    return jsonify(result),201


@app.route('/api/collections/<int:collection_id>',methods=['PATCH','DELETE'])
def collection_edit(collection_id):
    with connect() as con:
        get_collection(collection_id,con)
        if request.method=='DELETE':
            con.execute('DELETE FROM collections WHERE id=?',(collection_id,))
            return jsonify(ok=True)
        name=validated_collection_name((request.get_json() or {}).get('name'))
        try: con.execute('UPDATE collections SET name=?,updated_at=? WHERE id=?',(name,now(),collection_id))
        except sqlite3.IntegrityError: abort(409,description='已有同名文献集')
        result=collection_json(get_collection(collection_id,con),con)
    return jsonify(result)


@app.post('/api/collections/<int:collection_id>/documents')
def collection_documents(collection_id):
    data=request.get_json() or {}
    action=data.get('action')
    if action not in ('add','remove'): abort(400,description='请选择添加或移出文献集')
    with connect() as con:
        get_collection(collection_id,con)
        ids=validated_doc_ids(data.get('doc_ids'),con)
        before=con.total_changes
        if action=='add':
            con.executemany('INSERT OR IGNORE INTO doc_collections(doc_id,collection_id) VALUES(?,?)',[(doc_id,collection_id) for doc_id in ids])
        else:
            con.executemany('DELETE FROM doc_collections WHERE doc_id=? AND collection_id=?',[(doc_id,collection_id) for doc_id in ids])
        changed=con.total_changes-before
        result=collection_json(get_collection(collection_id,con),con); result['changed']=changed
    return jsonify(result)


@app.post('/api/docs/batch')
def batch_documents():
    data=request.get_json() or {}
    if not any(key in data for key in ('add_tags','remove_tags','status')): abort(400,description='请选择要修改的标签或阅读状态')
    add=validate_tags(data.get('add_tags',[])); remove=set(validate_tags(data.get('remove_tags',[])))
    status=data.get('status')
    if 'status' in data and status not in ('unread','reading','done'): abort(400,description='阅读状态无效')
    with connect() as con:
        ids=validated_doc_ids(data.get('doc_ids'),con)
        for doc_id in ids:
            row=get_doc(doc_id,con)
            tags=list(dict.fromkeys([tag for tag in parse_json(row['tags'],[]) if tag not in remove]+add))
            if len(tags)>30: abort(400,description='单篇文献最多保留 30 个标签，请减少本次添加数量')
            con.execute('UPDATE docs SET tags=?,status=? WHERE id=?',(json.dumps(tags,ensure_ascii=False),status if status is not None else row['status'],doc_id))
    return jsonify(updated=len(ids),doc_ids=ids)


@app.get('/api/docs')
def docs():
    q=request.args.get('q','').strip()[:500]
    scope=request.args.get('scope','all')
    search_in=request.args.get('search_in','all')
    if search_in not in ('all','metadata','fulltext','notes'): abort(400,description='检索范围无效')
    filter_by=request.args.get('filter','all')
    source=request.args.get('source','')
    tag=request.args.get('tag','')
    folder=request.args.get('folder','').strip()
    folder_exact=request.args.get('folder_exact')=='1'
    collection_id=request.args.get('collection_id','').strip()
    sort=request.args.get('sort','')
    sort_orders={
        'title':'title COLLATE NOCASE ASC,id ASC',
        'author':"CASE WHEN trim(COALESCE(author,''))='' THEN 1 ELSE 0 END,author COLLATE NOCASE ASC,title COLLATE NOCASE ASC,id ASC",
        'year':"CASE WHEN year GLOB '[0-9][0-9][0-9][0-9]*' THEN CAST(substr(year,1,4) AS INTEGER) ELSE NULL END DESC,year DESC,title COLLATE NOCASE ASC,id ASC",
        'recent':"COALESCE(last_read,'') DESC,id DESC",
        'added':"COALESCE(created_at,'') DESC,id DESC",
    }
    if sort and sort not in sort_orders: abort(400,description='排序方式无效')
    if folder and not Path(folder).is_absolute(): abort(400,description='文件夹路径应为绝对路径')
    limit=max(1,min(1000,request.args.get('limit',300,type=int)))
    offset=max(0,request.args.get('offset',0,type=int))
    terms=[]; args=[]; hits={}
    with connect() as con:
        if q:
            variants=query_variants(q)
            if search_in in ('all','fulltext'):
                for variant in variants:
                    sql,params=text_query(variant)
                    for row in con.execute(sql,params):
                        if row['doc_id'] not in hits:
                            hits[row['doc_id']]={"match_page":row['page'],"snippet":snippet(row['text'],variants),'match_kind':'fulltext'}
            if search_in in ('all','notes'):
                notes_condition=' OR '.join("instr(lower(quote||' '||note),lower(?))>0" for _ in variants)
                for row in con.execute('SELECT doc_id,page,quote,note FROM notes WHERE '+notes_condition+' ORDER BY id DESC',variants):
                    if row['doc_id'] not in hits:
                        hits[row['doc_id']]={"match_page":row['page'],"snippet":snippet(row['quote']+' '+row['note'],variants),"match_kind":"note"}
            query_terms=[]
            if search_in in ('all','metadata'):
                query_terms.extend("instr(lower(title||' '||filename||' '||author||' '||year||' '||tags||' '||doi||' '||journal||' '||publisher),lower(?))>0" for _ in variants)
                args.extend(variants)
                paths_condition=' OR '.join('instr(lower(f.path),lower(?))>0' for _ in variants)
                query_terms.append('EXISTS(SELECT 1 FROM files f WHERE f.doc_id=docs.id AND ('+paths_condition+'))')
                args.extend(variants)
            if hits:
                query_terms.append('id IN ('+','.join('?' for _ in hits)+')'); args.extend(hits)
            terms.append('('+' OR '.join(query_terms)+')' if query_terms else '0')
        if scope=='favorites': terms.append('favorite=1')
        elif scope=='recent': terms.append('read_page>0')
        elif scope=='unread': terms.append("status='unread'")
        elif scope=='reading': terms.append("status='reading'")
        elif scope=='done': terms.append("status='done'")
        elif scope=='notes': terms.append('EXISTS(SELECT 1 FROM notes WHERE notes.doc_id=docs.id)')
        if filter_by=='reading': terms.append("status='reading'")
        elif filter_by=='unread': terms.append("status='unread'")
        elif filter_by=='done': terms.append("status='done'")
        elif filter_by=='scanned': terms.append('has_text=0')
        elif filter_by=='duplicates': terms.append('(SELECT COUNT(*) FROM files WHERE files.doc_id=docs.id)>1')
        if source:
            terms.append('EXISTS(SELECT 1 FROM files WHERE files.doc_id=docs.id AND source=?)'); args.append(source)
        if tag:
            terms.append('EXISTS(SELECT 1 FROM json_each(docs.tags) WHERE value=?)'); args.append(tag)
        if folder:
            matching=sorted({row['doc_id'] for row in con.execute('SELECT path,doc_id FROM files')
                if path_is_within(Path(row['path']).parent,folder,exact=folder_exact)})
            terms.append('id IN ('+','.join('?' for _ in matching)+')' if matching else '0'); args.extend(matching)
        if collection_id=='none':
            terms.append('NOT EXISTS(SELECT 1 FROM doc_collections dc WHERE dc.doc_id=docs.id)')
        elif collection_id:
            if not collection_id.isdigit(): abort(400,description='文献集编号无效')
            get_collection(int(collection_id),con)
            terms.append('EXISTS(SELECT 1 FROM doc_collections dc WHERE dc.doc_id=docs.id AND dc.collection_id=?)'); args.append(int(collection_id))
        where=' WHERE '+' AND '.join(terms) if terms else ''
        total=con.execute('SELECT COUNT(*) FROM docs'+where,args).fetchone()[0]
        order=sort_orders.get(sort) or ("COALESCE(last_read,'') DESC,id DESC" if scope=='recent' else "favorite DESC,COALESCE(last_read,'') DESC,id DESC")
        rows=con.execute('SELECT * FROM docs'+where+' ORDER BY '+order+' LIMIT ? OFFSET ?',args+[limit,offset]).fetchall()
        result=[]
        for row in rows:
            d=doc_json(row,con); d.pop('outline',None); d.update(hits.get(row['id'],{})); result.append(d)
    return jsonify(items=result,total=total)


@app.get('/api/docs/<int:doc_id>')
def detail(doc_id):
    with connect() as con:
        d=doc_json(get_doc(doc_id,con),con)
        d['notes']=[note_json(r) for r in con.execute('SELECT * FROM notes WHERE doc_id=? ORDER BY page,id',(doc_id,))]
        d['copies']=[r[0] for r in con.execute('SELECT path FROM files WHERE doc_id=?',(doc_id,))]
    return jsonify(d)


@app.patch('/api/docs/<int:doc_id>')
def update_doc(doc_id):
    data=request.get_json() or {}; d=get_doc(doc_id)
    updates={}
    for key in ['title','author','year','journal','doi','publisher']:
        if key in data:
            updates[key]=str(data[key] or '').strip()[:2000]
            updates['metadata_edited']=1
    if 'title' in updates and not updates['title']: abort(400,description='标题不能为空')
    if 'tags' in data: updates['tags']=json.dumps(validate_tags(data['tags']),ensure_ascii=False)
    if 'favorite' in data: updates['favorite']=int(bool(data['favorite']))
    if 'content_changed' in data:
        if data['content_changed'] is not False: abort(400,description='文件更新提示只能在核对后清除')
        updates['content_changed']=0
    if 'page_offset' in data:
        try: updates['page_offset']=int(data['page_offset']) if data['page_offset'] not in (None,'') else None
        except (TypeError,ValueError): abort(400,description='页码偏移必须是整数')
    if 'read_page' in data:
        updates['read_page']=page_number(d,data['read_page']); updates['last_read']=now()
        if d['status']=='unread': updates['status']='reading'
    if 'status' in data:
        if data['status'] not in ['unread','reading','done']: abort(400,description='阅读状态无效')
        updates['status']=data['status']
    if updates:
        with connect() as con:
            con.execute('UPDATE docs SET '+','.join(k+'=?' for k in updates)+' WHERE id=?',list(updates.values())+[doc_id])
    return detail(doc_id)


@app.get('/api/docs/<int:doc_id>/file')
def pdf_file(doc_id):
    return send_file(doc_path(doc_id),mimetype='application/pdf',conditional=True)


@app.get('/api/docs/<int:doc_id>/thumbnail')
def thumb(doc_id):
    d=get_doc(doc_id); folder=DATA/'thumbnails'; folder.mkdir(exist_ok=True)
    dest=folder/f"{doc_id}-{d['sha256'][:12]}.png"
    if not dest.exists(): dest.write_bytes(pdf_engine.thumbnail(doc_path(doc_id)))
    return send_file(dest,mimetype='image/png')


@app.get('/api/docs/<int:doc_id>/text')
def page_text(doc_id):
    d=get_doc(doc_id); n=page_number(d,request.args.get('page',1))
    with connect() as con:
        p=con.execute('SELECT * FROM pages WHERE doc_id=? AND page=?',(doc_id,n)).fetchone()
    label=str(n-d['page_offset']) if d['page_offset'] is not None else f'PDF 第 {n} 页'
    return jsonify(text=p['text'] if p else '',page=n,label=label,ocr=bool(p['ocr']) if p else False,
        words=parse_json(p['ocr_words'],[]) if p else [],width=p['ocr_width'] if p else None,
        height=p['ocr_height'] if p else None,engine=p['ocr_engine'] if p else None)


@app.get('/api/docs/<int:doc_id>/search')
def search_doc(doc_id):
    get_doc(doc_id); q=request.args.get('q','').strip()[:500]
    if not q: return jsonify(hits=[])
    variants=query_variants(q)
    condition=' OR '.join('instr(lower(text),lower(?))>0' for _ in variants)
    with connect() as con:
        rows=con.execute('SELECT page,text FROM pages WHERE doc_id=? AND ('+condition+') ORDER BY page LIMIT 500',(doc_id,*variants)).fetchall()
    return jsonify(hits=[{'page':r['page'],'snippet':snippet(r['text'],variants)} for r in rows],
                   variants=variants)


@app.route('/api/docs/<int:doc_id>/outline',methods=['POST','PUT'])
def outline(doc_id):
    d=get_doc(doc_id)
    extra={}
    if request.method=='POST':
        result=pdf_engine.generate_outline(doc_path(doc_id)); items=result.get('items',[]); source=result.get('source','generated')
        if not items:
            with connect() as con:
                cached=con.execute('SELECT page,text,ocr_words,ocr_width,ocr_height FROM pages WHERE doc_id=? AND ocr=1 ORDER BY page',(doc_id,)).fetchall()
            if cached:
                helper=getattr(pdf_engine,'outline_from_ocr_pages',None)
                if helper:
                    payload=[{'page':p['page'],'text':p['text'],'words':parse_json(p['ocr_words'],[]),'width':p['ocr_width'],'height':p['ocr_height']} for p in cached]
                    detected=helper(payload,page_offset=d['page_offset'],page_count=d['page_count'])
                    items=detected.get('items',[]); source=detected.get('source','candidate' if items else 'needs_ocr')
                    if not items and not detected.get('printed_entries') and not detected.get('needs_page_calibration'):
                        # A recognized chapter-opening page is already a direct
                        # location; it needs no inference from printed TOC pages.
                        items=outline_from_ocr(cached)
                        if items:
                            source='candidate'; detected['notice']='从已识别页面的实际章节标题生成候选，跳转到该标题所在的 PDF 页，请核对。'
                else:
                    items=outline_from_ocr(cached); source='candidate' if items else 'needs_ocr'; detected={}
                extra={'basis':'ocr_pages','processed_pages':len(cached),'total_pages':d['page_count'],
                    'notice':detected.get('notice') or (f"仅根据已识别的 {len(cached)} 页提取标题候选；跳转位置为标题实际出现的 PDF 页，请核对和修改。" if items else '已识别页面没有可靠的章节标题，可识别章节起始页或手动添加目录。')}
                for key in ['printed_entries','needs_page_calibration']:
                    if key in detected: extra[key]=detected[key]
    else:
        items=(request.get_json() or {}).get('items',[]); source='manual'
        if not isinstance(items,list) or len(items)>1500: abort(400,description='目录条目无效')
        clean=[]
        for item in items:
            title=str(item.get('title','')).strip()[:500]
            if not title: continue
            clean.append({'title':title,'page':page_number(d,item.get('page')),'level':max(1,min(6,int(item.get('level',1))))})
        items=clean
    with connect() as con:
        con.execute('UPDATE docs SET outline=?,outline_source=? WHERE id=?',(json.dumps(items,ensure_ascii=False),source,doc_id))
    return jsonify(items=items,source=source,**extra)


def outline_from_ocr(pages):
    """Offer literal heading candidates anchored only to pages actually OCRed.

    Printed TOC page numbers are never interpreted as destination offsets.
    Restricting this to heading syntax avoids treating ordinary first sentences
    as evidence of section structure.
    """
    chapter=re.compile(r'^(?:第[一二三四五六七八九十百零〇两壹贰參肆伍陆柒捌玖拾\d]+[章节節編篇部卷]|(?:chapter|part|book|section)\s+(?:[ivxlcdm]+|\d+|one|two|three|four|five|six|seven|eight|nine|ten)\b)',re.I)
    named=re.compile(r'^(?:abstract|introduction|conclusions?|references|bibliography|preface|foreword|appendix|contents|绪论|緒論|导论|導論|引言|序言|前言|摘要|结论|結論|结语|結語|参考文献|參考文獻|附录|附錄|目录|目錄)(?:\s*[:：].{0,50}|\s*\d*)$',re.I)
    numbered=re.compile(r'^(?:\d{1,2}(?:\.\d{1,2}){0,3}[.、．]?\s+|[一二三四五六七八九十]+[、．])\S')
    items=[]; seen=set()
    for page in pages:
        lines=[re.sub(r'\s+',' ',line).strip() for line in page['text'].splitlines() if line.strip()]
        # OCR line order is page order; page headings are generally near the top.
        for text in lines[:18]:
            if len(text)<2 or len(text)>100 or re.search(r'[。！？!?；;]',text): continue
            if not (chapter.match(text) or named.match(text) or (len(text)<=70 and numbered.match(text))): continue
            key=(page['page'],text)
            if key in seen: continue
            seen.add(key)
            items.append({'title':text,'page':page['page'],'level':1})
    return items[:500]


@app.post('/api/docs/<int:doc_id>/ocr')
def ocr(doc_id):
    d=get_doc(doc_id); n=page_number(d,(request.get_json() or {}).get('page',1))
    result=pdf_engine.ocr_page(doc_path(doc_id),n)
    save_ocr_page(doc_id,n,result)
    return page_text_result(doc_id,n)


def save_ocr_page(doc_id,n,result):
    text=str(result.get('text',''))
    words=result.get('words',[]) or []
    with connect() as con:
        con.execute('''INSERT INTO pages(doc_id,page,text,ocr,ocr_words,ocr_width,ocr_height,ocr_engine) VALUES(?,?,?,1,?,?,?,?)
            ON CONFLICT(doc_id,page) DO UPDATE SET text=excluded.text,ocr=1,ocr_words=excluded.ocr_words,
            ocr_width=excluded.ocr_width,ocr_height=excluded.ocr_height,ocr_engine=excluded.ocr_engine''',
            (doc_id,n,text,json.dumps(words,ensure_ascii=False),result.get('width'),result.get('height'),result.get('engine','local')))
        if text.strip(): con.execute('UPDATE docs SET has_text=1 WHERE id=?',(doc_id,))


def page_text_result(doc_id,n):
    with connect() as con:
        d=get_doc(doc_id,con)
        p=con.execute('SELECT * FROM pages WHERE doc_id=? AND page=?',(doc_id,n)).fetchone()
    return jsonify(text=p['text'],page=n,ocr=bool(p['ocr']),words=parse_json(p['ocr_words'],[]),
        width=p['ocr_width'],height=p['ocr_height'],engine=p['ocr_engine'],
        label=str(n-d['page_offset']) if d['page_offset'] is not None else f'PDF 第 {n} 页')


def job_json(row):
    result=dict(row)
    result['start']=result.pop('start_page')
    result['end']=result.pop('end_page')
    result['errors']=parse_json(result['errors'],[])
    result['cancel_requested']=bool(result['cancel_requested'])
    result['force']=bool(result['force'])
    return result


def get_job(job_id,con):
    row=con.execute('SELECT * FROM ocr_jobs WHERE id=?',(job_id,)).fetchone()
    if not row: abort(404,description='找不到此 OCR 任务')
    return row


def run_ocr_job(job_id):
    with ocr_job_lock:
        with connect() as con:
            row=get_job(job_id,con)
            if row['cancel_requested'] or row['status']=='cancelled':
                con.execute("UPDATE ocr_jobs SET status='cancelled',updated_at=? WHERE id=?",(now(),job_id))
                return
            con.execute("UPDATE ocr_jobs SET status='running',updated_at=? WHERE id=?",(now(),job_id))
        failures=[]; done=0; skipped=0
        try:
            path=doc_path(row['doc_id'])
            for page in range(row['start_page'],row['end_page']+1):
                with connect() as con:
                    current=get_job(job_id,con)
                    if current['cancel_requested']:
                        con.execute("UPDATE ocr_jobs SET status='cancelled',current_page=NULL,updated_at=? WHERE id=?",(now(),job_id))
                        return
                    con.execute('UPDATE ocr_jobs SET current_page=?,updated_at=? WHERE id=?',(page,now(),job_id))
                    cached=con.execute('SELECT ocr,ocr_words FROM pages WHERE doc_id=? AND page=?',(row['doc_id'],page)).fetchone()
                if not row['force'] and cached and cached['ocr'] and cached['ocr_words'] is not None:
                    skipped+=1
                else:
                    try:
                        result=pdf_engine.ocr_page(path,page)
                        save_ocr_page(row['doc_id'],page,result)
                    except Exception as exc:
                        failures.append({'page':page,'error':str(exc)[:300]})
                done+=1
                with connect() as con:
                    con.execute('UPDATE ocr_jobs SET done=?,skipped=?,errors=?,updated_at=? WHERE id=?',
                        (done,skipped,json.dumps(failures,ensure_ascii=False),now(),job_id))
            with connect() as con:
                current=get_job(job_id,con)
                status='cancelled' if current['cancel_requested'] else ('failed' if len(failures)==row['total'] else 'completed')
                con.execute('UPDATE ocr_jobs SET status=?,current_page=NULL,updated_at=? WHERE id=?',(status,now(),job_id))
        except Exception as exc:
            failures.append({'page':None,'error':str(exc)[:300]})
            with connect() as con:
                con.execute("UPDATE ocr_jobs SET status='failed',current_page=NULL,errors=?,updated_at=? WHERE id=?",
                    (json.dumps(failures,ensure_ascii=False),now(),job_id))


@app.post('/api/docs/<int:doc_id>/ocr-job')
def create_ocr_job(doc_id):
    d=get_doc(doc_id); data=request.get_json() or {}
    start=page_number(d,data.get('start',1)); end=page_number(d,data.get('end',start))
    if end<start: abort(400,description='结束页不能小于开始页')
    with ocr_submit_lock:
        with connect() as con:
            active=con.execute("SELECT * FROM ocr_jobs WHERE doc_id=? AND status IN ('queued','running') ORDER BY created_at DESC LIMIT 1",(doc_id,)).fetchone()
            if active:
                existing=job_json(active); existing['existing']=True
                return jsonify(existing),202
            job_id=uuid.uuid4().hex
            con.execute('INSERT INTO ocr_jobs(id,doc_id,start_page,end_page,total,force,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)',
                (job_id,doc_id,start,end,end-start+1,int(bool(data.get('force',False))),now(),now()))
            job=job_json(get_job(job_id,con))
        threading.Thread(target=run_ocr_job,args=(job_id,),daemon=True,name='ocr-'+job_id[:8]).start()
    return jsonify(job),202


@app.get('/api/jobs')
def list_jobs():
    doc_id=request.args.get('doc_id',type=int)
    with connect() as con:
        rows=con.execute('SELECT * FROM ocr_jobs'+(' WHERE doc_id=?' if doc_id else '')+' ORDER BY created_at DESC,rowid DESC LIMIT 30',
            (doc_id,) if doc_id else ()).fetchall()
    return jsonify(items=[job_json(r) for r in rows])


@app.get('/api/jobs/<job_id>')
def job_status(job_id):
    with connect() as con: result=job_json(get_job(job_id,con))
    return jsonify(result)


@app.post('/api/jobs/<job_id>/cancel')
def cancel_job(job_id):
    with connect() as con:
        row=get_job(job_id,con)
        if row['status'] in ['queued','running']:
            con.execute("UPDATE ocr_jobs SET cancel_requested=1,status=CASE WHEN status='queued' THEN 'cancelled' ELSE status END,updated_at=? WHERE id=?",(now(),job_id))
        result=job_json(get_job(job_id,con))
    return jsonify(result)


@app.post('/api/import')
def upload():
    imported=[]; errors=[]; folder=DATA/'imports'; folder.mkdir(exist_ok=True)
    files=request.files.getlist('files') or request.files.getlist('file')
    for f in files:
        filename=Path(f.filename or '').name
        if not filename.lower().endswith('.pdf'):
            errors.append(f'{filename}：仅支持 PDF'); continue
        # A private UUID directory avoids collisions while preserving the readable filename.
        target_folder=folder/uuid.uuid4().hex
        target_folder.mkdir()
        target=target_folder/re.sub(r'[<>:"/\\|?*\x00-\x1f]','_',filename)
        try:
            f.save(target)
            with open(target,'rb') as stream:
                if b'%PDF-' not in stream.read(1024): raise ValueError('文件不是有效的 PDF')
            doc_id=ingest(target,str(folder)); imported.append(doc_id)
        except Exception as exc:
            if target.exists(): target.unlink()
            target_folder.rmdir()
            errors.append(f'{filename}：{str(exc)[:160]}')
    return jsonify(imported=imported,errors=errors)


@app.post('/api/translate')
def translate_selection():
    data=request.get_json() or {}
    try:
        return jsonify(translator.translate(data.get('text',''),data.get('source','en'),
                                           data.get('target','zh-CN'),data.get('doc_id')))
    except translator.TranslationError as exc:
        return jsonify(error=str(exc),code=exc.code),exc.http_status


@app.route('/api/translation-settings',methods=['GET','PUT'])
def translation_settings():
    try:
        result=translator.get_settings() if request.method=='GET' else translator.save_settings(request.get_json() or {})
        return jsonify(result)
    except translator.TranslationError as exc:
        return jsonify(error=str(exc),code=exc.code),exc.http_status


def validate_tags(tags):
    if not isinstance(tags,list): abort(400,description='标签须为列表')
    return list(dict.fromkeys(str(t).strip()[:80] for t in tags if str(t).strip()))[:30]


def validate_rects(rects):
    if not isinstance(rects,list) or len(rects)>2000: abort(400,description='高亮坐标无效')
    clean=[]
    for r in rects:
        if not isinstance(r,(list,tuple)) or len(r)!=4: abort(400,description='高亮坐标无效')
        try: values=[float(v) for v in r]
        except (TypeError,ValueError): abort(400,description='高亮坐标无效')
        if not all(0<=v<=1 for v in values): abort(400,description='高亮坐标超出页面')
        clean.append(values)
    return clean


@app.get('/api/notes')
def notes():
    q=request.args.get('q','').strip()[:500]; tag=request.args.get('tag','')
    terms=[]; args=[]
    if q:
        variants=query_variants(q)
        terms.append('('+' OR '.join("instr(lower(n.quote||' '||n.note||' '||d.title||' '||d.author),lower(?))>0" for _ in variants)+')')
        args.extend(variants)
    if tag: terms.append('EXISTS(SELECT 1 FROM json_each(n.tags) WHERE value=?)'); args.append(tag)
    sql="SELECT n.*,d.title,d.author,d.year,d.page_offset FROM notes n JOIN docs d ON d.id=n.doc_id"
    if terms: sql+=' WHERE '+' AND '.join(terms)
    with connect() as con: rows=con.execute(sql+' ORDER BY n.id DESC',args).fetchall()
    return jsonify(items=[note_json(r) for r in rows])


@app.post('/api/docs/<int:doc_id>/notes')
def add_note(doc_id):
    d=get_doc(doc_id); data=request.get_json() or {}; n=page_number(d,data.get('page',1))
    quote=str(data.get('quote',''))[:100000]; note=str(data.get('note',''))[:100000]
    kind=data.get('kind','highlight')
    if kind not in ['highlight','note','bookmark']: abort(400,description='批注类型无效')
    if not quote.strip() and not note.strip() and kind!='bookmark': abort(400,description='请先选中文字或填写笔记')
    color=str(data.get('color','yellow'))[:30]
    with connect() as con:
        cur=con.execute('INSERT INTO notes(doc_id,page,quote,note,color,rects,kind,tags,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
            (doc_id,n,quote,note,color,json.dumps(validate_rects(data.get('rects',[]))),kind,json.dumps(validate_tags(data.get('tags',[])),ensure_ascii=False),now()))
        row=con.execute('SELECT * FROM notes WHERE id=?',(cur.lastrowid,)).fetchone()
    return jsonify(note_json(row)),201


@app.route('/api/notes/<int:note_id>',methods=['PATCH','DELETE'])
def edit_note(note_id):
    with connect() as con:
        if not con.execute('SELECT id FROM notes WHERE id=?',(note_id,)).fetchone(): abort(404,description='批注不存在')
        if request.method=='DELETE':
            con.execute('DELETE FROM notes WHERE id=?',(note_id,)); return jsonify(ok=True)
        data=request.get_json() or {}; updates={}
        if 'note' in data: updates['note']=str(data['note'])[:100000]
        if 'color' in data: updates['color']=str(data['color'])[:30]
        if 'tags' in data: updates['tags']=json.dumps(validate_tags(data['tags']),ensure_ascii=False)
        if updates: con.execute('UPDATE notes SET '+','.join(k+'=?' for k in updates)+' WHERE id=?',list(updates.values())+[note_id])
        row=con.execute('SELECT * FROM notes WHERE id=?',(note_id,)).fetchone()
    return jsonify(note_json(row))


def page_citation(doc,page):
    if doc['page_offset'] is None: return f'PDF 第 {page} 页'
    return f"第 {page-doc['page_offset']} 页（PDF 第 {page} 页）"


def notes_markdown(doc, rows):
    bibliographic='；'.join(str(doc[k]) for k in ['author','year','journal','publisher','doi'] if doc[k])
    result=[f"# {doc['title']}",bibliographic,'']
    for row in rows:
        n=note_json(row) if isinstance(row,sqlite3.Row) else row
        result.extend([f"## {page_citation(doc,n['page'])}",f"[返回原文](http://127.0.0.1:8765/#doc={doc['id']}&page={n['page']})",''])
        if n['quote']: result.extend(['> '+n['quote'].replace('\n','\n> '),''])
        if n['note']: result.extend(['我的笔记：'+n['note'],''])
        if n.get('tags'): result.extend(['标签：'+' · '.join(n['tags']),''])
    if not rows: result.append('暂无摘录或批注。')
    return '\n'.join(result)


def bibtex(doc):
    def esc(s): return str(s).replace('\\',r'\textbackslash{}').replace('{',r'\{').replace('}',r'\}').replace('\n',' ')
    fields={k:doc[k] for k in ['title','author','year','journal','publisher','doi'] if doc[k]}
    typ='article' if doc['journal'] else 'misc'
    return '@'+typ+'{reader'+str(doc['id'])+',\n'+',\n'.join('  '+k+' = {'+esc(v)+'}' for k,v in fields.items())+'\n}\n'


def ris(doc):
    fields=[('TY','JOUR' if doc['journal'] else 'GEN'),('TI',doc['title']),('AU',doc['author']),('PY',doc['year']),('JO',doc['journal']),('PB',doc['publisher']),('DO',doc['doi'])]
    return '\r\n'.join(k+'  - '+str(v).replace('\n',' ') for k,v in fields if v)+'\r\nER  - \r\n'


def download(data,filename,mimetype):
    if isinstance(data,str): data=data.encode('utf-8-sig' if filename.endswith('.md') else 'utf-8')
    return send_file(io.BytesIO(data),mimetype=mimetype,as_attachment=True,download_name=filename)


@app.get('/api/docs/<int:doc_id>/export')
def export_doc(doc_id):
    fmt=request.args.get('format','md')
    with connect() as con:
        d=get_doc(doc_id,con); rows=con.execute('SELECT * FROM notes WHERE doc_id=? ORDER BY page,id',(doc_id,)).fetchall()
    title=re.sub(r'[<>:"/\\|?*\x00-\x1f]','_',d['title'])[:130]
    if fmt=='md': return download(notes_markdown(d,rows),title+'_摘录.md','text/markdown')
    if fmt=='bib': return download(bibtex(d),title+'.bib','application/x-bibtex')
    if fmt=='ris': return download(ris(d),title+'.ris','application/x-research-info-systems')
    if fmt=='pdf':
        kwargs={}
        if request.args.get('ocr')=='1':
            with connect() as con:
                cached=con.execute('SELECT page,text,ocr_words,ocr_width,ocr_height FROM pages WHERE doc_id=? AND ocr=1 ORDER BY page',(doc_id,)).fetchall()
            kwargs['ocr_pages']=[{'page':p['page'],'text':p['text'],'words':parse_json(p['ocr_words'],[]),'width':p['ocr_width'],'height':p['ocr_height']} for p in cached]
        result=pdf_engine.export_pdf(doc_path(doc_id),parse_json(d['outline'],[]),[note_json(r) for r in rows],**kwargs)
        return download(result,title+'_批注与目录.pdf','application/pdf')
    abort(400,description='不支持的导出格式')


@app.get('/api/export')
def export_all():
    fmt=request.args.get('format','md')
    q=request.args.get('q','').strip()[:500]; tag=request.args.get('tag','')
    with connect() as con:
        ds=con.execute('SELECT * FROM docs ORDER BY id').fetchall()
        ns=con.execute('SELECT * FROM notes ORDER BY doc_id,page,id').fetchall()
        if fmt=='md':
            groups={}
            titles={d['id']:d['title'] for d in ds}
            authors={d['id']:d['author'] for d in ds}
            variants=query_variants(q) if q else ()
            for n in ns:
                if q and not any(v.lower() in (n['quote']+' '+n['note']+' '+titles[n['doc_id']]+' '+authors[n['doc_id']]).lower() for v in variants): continue
                if tag and tag not in parse_json(n['tags'],[]): continue
                groups.setdefault(n['doc_id'],[]).append(n)
            text='\n\n---\n\n'.join(notes_markdown(d,groups[d['id']]) for d in ds if d['id'] in groups)
            return download(text or '# 摘录工作台\n\n暂无摘录。','文献摘录.md','text/markdown')
        data={'version':1,'exported_at':now(),'sources':sources(),'documents':[doc_json(d,con) for d in ds],'notes':[note_json(n) for n in ns],
              'collections':[collection_json(c,con) for c in con.execute('SELECT * FROM collections ORDER BY id').fetchall()]}
        if fmt=='json': return download(json.dumps(data,ensure_ascii=False,indent=2),'文献库数据.json','application/json')
        if fmt=='backup':
            temp=DATA/('backup-'+uuid.uuid4().hex+'.sqlite3')
            destination=sqlite3.connect(temp)
            con.backup(destination); destination.close()
            try:
                stream=io.BytesIO()
                with zipfile.ZipFile(stream,'w',zipfile.ZIP_DEFLATED) as z:
                    z.write(temp,'library.sqlite3')
                    z.writestr('library.json',json.dumps(data,ensure_ascii=False,indent=2))
                    z.writestr('恢复说明.txt','先完全停止阅读站，将 data 目录现有 library.sqlite3 及同名 -wal、-shm 文件（若存在）一并移入另一个备份文件夹，再将本备份的 library.sqlite3 放入 data，最后启动。不要保留旧 WAL 文件与恢复库混用。\n此备份包含目录、元数据、全文索引与批注，不包含原 PDF。请另行备份原文献文件夹。\n导入上传的 PDF 保存在阅读站 data/imports，请另外备份该文件夹。')
                return download(stream.getvalue(),'文献库备份.zip','application/zip')
            finally:
                temp.unlink(missing_ok=True)
    abort(400,description='不支持的导出格式')


init_db()
document_translation.register_document_translation(app, DATA, doc_path, connect, save_ocr_page)

if __name__=='__main__':
    mimetypes.add_type('text/javascript','.mjs')
    logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s')
    if os.environ.get('READER_NO_SCAN')!='1':
        threading.Thread(target=periodic_scan,daemon=True,name='library-watcher').start()
    app.run(host='127.0.0.1',port=int(os.environ.get('READER_PORT','8765')),threaded=True,debug=False)
