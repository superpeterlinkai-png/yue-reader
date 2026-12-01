"""Persistent local document translation for YueReader."""
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
import uuid
from xml.parsers.expat import ExpatError
import zipfile

from flask import abort, jsonify, request, send_file

import document_word
import pdf_engine
import translator


LANGUAGES = {"zh-TW", "zh-CN", "en", "ja", "fr", "it", "de"}
PUBLIC = ("id", "title", "kind", "doc_id", "source", "target", "status", "stage",
          "total", "done", "error", "current_position", "created_at", "updated_at",
          "extracted", "units", "warnings", "start_page", "end_page", "source_hash")
SEGMENT = "id,position,original,translated,status,error,page,end_page,machine"


def chunks(text, limit=1050):
    """Keep paragraphs intact until a model-sized cut is necessary."""
    remaining = text.strip()
    while len(remaining) > limit:
        boundaries = list(re.finditer(r"(?<=[。！？.!?])\s*|\n+|\s+", remaining[:limit]))
        cut = next((m.end() for m in reversed(boundaries) if m.end() >= limit // 2), limit)
        yield remaining[:cut].rstrip()
        remaining = remaining[cut:].lstrip()
    if remaining:
        yield remaining


def public(job):
    return {name: job[name] for name in PUBLIC}


def ordered_pdf_text(page):
    """Read obvious two-column bands down each column, preserving spanning headings."""
    raw = page.get_text("dict", flags=pdf_engine.fitz.TEXTFLAGS_DICT & ~pdf_engine.fitz.TEXT_PRESERVE_IMAGES)
    center = page.rect.width / 2
    boxes = []
    vertical = False
    for block in raw.get("blocks", []):
        if block.get("type") != 0:
            continue
        group = []
        for line in block["lines"]:
            x, y, r, bottom = line["bbox"]
            value = "".join(s["text"] for s in line["spans"]).strip()
            if not value:
                continue
            vertical |= bool(line.get("wmode")) or abs(line.get("dir", (1, 0))[1]) > .35
            side = -1 if r <= center + 2 else 1 if x >= center - 2 else 0
            if group and group[-1][5] * side == -1:
                boxes.append(group)
                group = []
            group.append((x, y, r, bottom, value, side))
        if group:
            boxes.append(group)
    blocks = [(min(t[0] for t in box), min(t[1] for t in box), max(t[2] for t in box),
               max(t[3] for t in box), "\n".join(t[4] for t in box), len(box)) for box in boxes]
    blocks.sort(key=lambda b: (b[1], b[0]))
    left = [b for b in blocks if b[2] <= center + 2]
    right = [b for b in blocks if b[0] >= center - 2]
    columns = sum(b[5] for b in left) >= 2 and sum(b[5] for b in right) >= 2 and any(
        min(a[3], b[3]) - max(a[1], b[1]) > 3 for a in left for b in right)
    warnings = []
    if columns:
        ordered = []
        band = []
        for b in blocks:
            if b[0] < center - 2 and b[2] > center + 2:
                ordered.extend(sorted(band, key=lambda x: (x[0] >= center - 2, x[1], x[0])))
                band.clear()
                ordered.append(b)
            else:
                band.append(b)
        ordered.extend(sorted(band, key=lambda x: (x[0] >= center - 2, x[1], x[0])))
        blocks = ordered
        warnings.append("偵測到分欄，本頁按欄排列。請對照原頁確認欄序、頁腳及腳註歸屬。")
    if vertical:
        warnings.append("本頁包含直排或旋轉文字，請對照原頁確認行序與夾注。")
    return [b[4] for b in blocks], warnings


def continuation(before, after):
    """Join only clear alphabetic continuations; keep source line breaks for comparison."""
    if not after or len(before) + len(after) > 1050 or len(before.split()) < 5 or len(after.split()) < 3:
        return False
    return bool(re.search(r"[A-Za-zÀ-ÿ][,\-]?$", before.rstrip()) and re.match(r"[a-zà-ÿ]", after.lstrip()))


class DocumentJobs:
    def __init__(self, data, doc_path, library, save_ocr, segment_translator, profile):
        self.root = Path(data) / "document-translations"
        self.files = self.root / "sources"
        self.files.mkdir(parents=True, exist_ok=True)
        self.database = self.root / "jobs.sqlite3"
        self.doc_path = doc_path
        self.library = library
        self.save_ocr = save_ocr
        self.translate = segment_translator
        self.profile = profile
        self.lock = threading.Lock()
        self.worker = None
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, title TEXT NOT NULL, kind TEXT NOT NULL, doc_id INTEGER,
                source TEXT NOT NULL, target TEXT NOT NULL, status TEXT NOT NULL,
                stage TEXT NOT NULL, total INTEGER DEFAULT 0, done INTEGER DEFAULT 0,
                error TEXT DEFAULT '', current_position TEXT DEFAULT '',
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                extracted INTEGER DEFAULT 0, units INTEGER NOT NULL, warnings INTEGER DEFAULT 0,
                generation INTEGER DEFAULT 0, profile TEXT DEFAULT '',start_page INTEGER,end_page INTEGER);
            CREATE TABLE IF NOT EXISTS segments (
                id INTEGER PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(id),
                anchor TEXT NOT NULL, position TEXT NOT NULL, original TEXT NOT NULL,
                translated TEXT DEFAULT '', status TEXT DEFAULT 'pending', error TEXT DEFAULT '',page INTEGER);
            CREATE INDEX IF NOT EXISTS seg_job ON segments(job_id,id);
            CREATE INDEX IF NOT EXISTS seg_work ON segments(job_id,status,id);
            """)
            columns = {r["name"] for r in db.execute("PRAGMA table_info(jobs)")}
            if "start_page" not in columns:
                db.execute("ALTER TABLE jobs ADD COLUMN start_page INTEGER")
                db.execute("ALTER TABLE jobs ADD COLUMN end_page INTEGER")
                db.execute("UPDATE jobs SET start_page=1,end_page=units WHERE kind='pdf'")
            if "page" not in {r["name"] for r in db.execute("PRAGMA table_info(segments)")}:
                db.execute("ALTER TABLE segments ADD COLUMN page INTEGER")
                db.execute("UPDATE segments SET page=CAST(substr(anchor,7) AS INTEGER) WHERE anchor LIKE 'PDF 第 %'")
            for table, extra in (("jobs", (("source_hash", "TEXT"), ("page_offset", "INTEGER"))),
                                 ("segments", (("machine", "TEXT DEFAULT ''"), ("end_page", "INTEGER")))):
                existing = {r["name"] for r in db.execute("PRAGMA table_info(" + table + ")")}
                for name, typ in extra:
                    if name not in existing:
                        db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {typ}")
            db.execute("UPDATE segments SET end_page=page WHERE page IS NOT NULL AND end_page IS NULL")
            db.execute("""UPDATE jobs SET status='paused',generation=generation+1,
                error='程式已關閉，按「繼續」可從上次進度接續。',updated_at=?
                WHERE status IN ('queued','running')""", (document_word.iso_now(),))

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.database, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def get(self, key):
        with self.connect() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (key,)).fetchone()
        if not row:
            abort(404, description="找不到這項文件翻譯。")
        return dict(row)

    def input_path(self, job):
        return self.files / (job["id"] + "." + job["kind"])

    def create(self, upload, data):
        source, target = data.get("source", "auto"), data.get("target", "zh-TW")
        if not isinstance(source, str) or not isinstance(target, str) or source not in LANGUAGES | {"auto"} or target not in LANGUAGES:
            abort(400, description="請選擇支援的來源語言和目標語言。")
        expected_hash = page_offset = None
        doc_id = data.get("doc_id")
        if upload and doc_id:
            abort(400, description="請選擇上載文件或目前文獻。")
        if upload:
            name = re.split(r"[\\/]", upload.filename or "")[-1]
            kind = Path(name).suffix.lower().lstrip(".")
            if kind not in {"pdf", "docx"}:
                abort(400, description="支援 PDF 和 DOCX 文件。")
            title, stream = Path(name).stem, upload.stream
        else:
            if isinstance(doc_id, bool) or not str(doc_id).isdigit():
                abort(400, description="請選擇一份 PDF 或 DOCX 文件。")
            doc_id = int(doc_id)
            path = Path(self.doc_path(doc_id))
            with self.library() as con:
                doc = con.execute("SELECT title,sha256,page_offset FROM docs WHERE id=?", (doc_id,)).fetchone()
            if not doc:
                abort(404, description="找不到這份文獻。")
            title, expected_hash = doc["title"] or path.stem, doc["sha256"]
            page_offset = doc["page_offset"]
            kind, stream = "pdf", path.open("rb")
        job_id = uuid.uuid4().hex
        output = self.files / (job_id + "." + kind)
        try:
            digest = sha256()
            with output.open("xb") as dest:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    dest.write(block)
                    digest.update(block)
            if expected_hash and digest.hexdigest() != expected_hash:
                abort(409, description="來源 PDF 已變更，請重新建立索引後再翻譯。")
            if kind == "pdf":
                with pdf_engine._PDF_LOCK, pdf_engine._open(output) as pdf:
                    pages = pdf.page_count
                def bound(name, default):
                    value = data.get(name)
                    if value is None or value == "":
                        return default
                    if not re.fullmatch(r"[0-9]+", str(value)):
                        raise ValueError("PDF 頁碼須填正整數。")
                    return int(value)
                first, last = bound("start_page", 1), bound("end_page", pages)
                if not 1 <= first <= last <= pages:
                    raise ValueError(f"請在 PDF 第 1 至 {pages} 頁之間設定翻譯範圍。")
                units = last - first + 1
            else:
                if any(data.get(k) not in ("", None) for k in ("start_page", "end_page")):
                    raise ValueError("Word 除了頁面版面還有腳註和表格，請按整份文件匯入。")
                first = last = None
                units = len(document_word.parts(output))
            now = document_word.iso_now()
            with self.connect() as db:
                db.execute("""INSERT INTO jobs(id,title,kind,doc_id,source,target,status,stage,units,created_at,updated_at,start_page,end_page,source_hash,page_offset)
                    VALUES(?,?,?,?,?,?,'queued','extracting',?,?,?,?,?,?,?)""",
                           (job_id, title[:300], kind, doc_id, source, target, units, now, now, first, last,
                            digest.hexdigest(), page_offset))
        except (zipfile.BadZipFile, ValueError, RuntimeError, ExpatError) as err:
            output.unlink(missing_ok=True)
            abort(400, description="無法開啟文件：" + str(err))
        except BaseException:
            output.unlink(missing_ok=True)
            raise
        finally:
            if not upload:
                stream.close()
        self.kick()
        return self.get(job_id)

    def kick(self):
        with self.lock:
            if self.worker is None:
                self.worker = threading.Thread(target=self.run_queue, daemon=True, name="document-translation")
                self.worker.start()

    def run_queue(self):
        while True:
            with self.lock, self.connect() as db:
                job = db.execute("SELECT * FROM jobs WHERE status='queued' ORDER BY created_at,rowid LIMIT 1").fetchone()
                if not job:
                    self.worker = None
                    return
                db.execute("UPDATE jobs SET status='running',updated_at=? WHERE id=?", (document_word.iso_now(), job["id"]))
            try:
                self.run_job(dict(job))
            except Exception as err:
                message = str(err).strip()[:1600] or "翻譯中斷，請重試。"
                with self.connect() as db:
                    db.execute("""UPDATE jobs SET status='failed',error=?,updated_at=?
                        WHERE id=? AND generation=? AND status='running'""",
                               (message, document_word.iso_now(), job["id"], job["generation"]))

    def alive(self, job, db):
        return db.execute("SELECT 1 FROM jobs WHERE id=? AND generation=? AND status='running'",
                          (job["id"], job["generation"])).fetchone() is not None

    def pdf_blocks(self, job, path, number):
        pg = f"PDF 第 {number} 頁"
        if job["page_offset"] is not None:
            pg += f"（校準頁碼 {number - job['page_offset']}）"
        cached = None
        warnings = []
        if job["doc_id"]:
            with self.library() as con:
                cached = con.execute("SELECT text,ocr FROM pages WHERE doc_id=? AND page=?",
                                     (job["doc_id"], number)).fetchone()
        if cached and cached["ocr"] and cached["text"].strip():
            blocks = [p for p in re.split(r"\n\s*\n", cached["text"]) if p.strip()]
            warnings.append("此頁沿用已識別的 OCR 文字。請核對直排、夾注及頁腳。")
        else:
            with pdf_engine._PDF_LOCK, pdf_engine._open(path) as pdf:
                page = pdf[number - 1]
                blocks, warnings = ordered_pdf_text(page)
                length = sum(len(t) for t in blocks)
                big_image = length < 32 and any(
                    (pdf_engine.fitz.Rect(img["bbox"]) & page.rect).get_area() > .30 * page.rect.get_area()
                    for img in page.get_image_info())
                has_drawing = not blocks and bool(page.get_drawings())
            if not blocks and cached and cached["text"].strip():
                blocks = [cached["text"].strip()]
            if big_image or (not blocks and has_drawing):
                scanned = pdf_engine.ocr_page(path, number)
                recognized = scanned.get("text", "").strip()
                if recognized:
                    blocks = [p for p in re.split(r"\n\s*\n", recognized) if p.strip()]
                    warnings.append("此頁使用本機 OCR。請核對字形、直排和夾注的順序。")
                    if job["doc_id"] and self.save_ocr:
                        self.save_ocr(job["doc_id"], number, scanned)
                elif not blocks:
                    return [(pg + "#0", pg, "", "OCR 未能辨識這一頁的文字，請核對原頁。")]
        if not blocks:
            return [(pg + "#0", pg, "", "此頁無可提取文字，請核對原頁。")]
        return [(f"{pg}#{idx}", f"{pg} · 段 {idx}", text, "") for idx, text in enumerate(blocks, 1)] + [
            (pg + "#review", pg, "", warning) for warning in warnings]

    def extract(self, job):
        path, key = self.input_path(job), job["id"]
        parts = document_word.parts(path) if job["kind"] == "docx" else None
        for idx in range(job["extracted"], job["units"]):
            number = job["start_page"] + idx if parts is None else None
            where = f"PDF 第 {number} 頁" if parts is None else parts[idx]
            with self.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                if not self.alive(job, db):
                    return False
                db.execute("UPDATE jobs SET current_position=? WHERE id=?", (where, key))
            if parts is None:
                rows = self.pdf_blocks(job, path, number)
            else:
                rows = document_word.read_part(path, parts[idx])
            additions = []
            for anchor, position, text, warning in rows:
                if warning:
                    additions.append((key, anchor, position, "", "review", warning))
                    continue
                pieces = list(chunks(text))
                for n, piece in enumerate(pieces, 1):
                    label = position if len(pieces) == 1 else f"{position}（{n}/{len(pieces)}）"
                    additions.append((key, anchor, label, piece, "pending", ""))
            warnings = sum(1 for row in additions if row[-2] == "review")
            with self.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                if not self.alive(job, db):
                    return False
                if number and idx and additions and not warnings:
                    previous = db.execute("SELECT * FROM segments WHERE job_id=? ORDER BY id DESC LIMIT 1", (key,)).fetchone()
                    new = additions[0]
                    if previous and previous["end_page"] == number - 1 and previous["original"] and continuation(previous["original"], new[3]):
                        start = previous["page"]
                        label = f"PDF 第 {start}–{number} 頁"
                        if job["page_offset"] is not None:
                            label += f"（校準頁碼 {start-job['page_offset']}–{number-job['page_offset']}）"
                        text = previous["original"].rstrip() + "\n" + new[3]
                        db.execute("UPDATE segments SET anchor=?,position=?,original=?,end_page=? WHERE id=?",
                                   (label + "#continued", label + " · 跨頁段落", text, number, previous["id"]))
                        additions.pop(0)
                    elif previous and previous["original"] and re.search(r"[\u3040-\u9fff]$", previous["original"]) and re.match(r"[\u3040-\u9fff]", new[3]):
                        additions.append((key, new[1].split(" · ")[0] + "#review", new[1], "",
                                          "review", "可能承接上一頁未完的句子，請對照兩頁原文。"))
                        warnings += 1
                db.executemany("INSERT INTO segments(job_id,anchor,position,original,status,error,page,end_page) VALUES(?,?,?,?,?,?,?,?)",
                               ((*item, number, number) for item in additions))
                db.execute("""UPDATE jobs SET extracted=?, total=total+?, warnings=warnings+?, updated_at=?
                    WHERE id=?""", (idx + 1, len(additions) - warnings, warnings, document_word.iso_now(), key))
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if not self.alive(job, db):
                return False
            count = db.execute("SELECT total FROM jobs WHERE id=?", (key,)).fetchone()[0]
            if not count:
                raise ValueError("整份文件未取得可翻譯的文字。請核對檔案或 OCR 結果。")
            db.execute("UPDATE jobs SET stage='translating' WHERE id=?", (key,))
        return True

    def run_job(self, job):
        key = job["id"]
        if job["stage"] == "extracting" and not self.extract(job):
            return
        profile = self.profile(job["source"], job["target"], job["doc_id"])
        if job["profile"] and job["done"] and profile != job["profile"]:
            raise ValueError("模型或術語表已變更，請還原原設定以繼續，或選擇重新翻譯。")
        with self.connect() as db:
            db.execute("UPDATE jobs SET profile=? WHERE id=? AND generation=?", (profile, key, job["generation"]))
        while True:
            with self.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                if not self.alive(job, db):
                    return
                row = db.execute("""SELECT * FROM segments WHERE job_id=? AND status IN ('pending','failed')
                                    ORDER BY id LIMIT 1""", (key,)).fetchone()
                if not row:
                    db.execute("""UPDATE jobs SET status='completed',stage='complete',current_position='',error='',updated_at=?
                                  WHERE id=?""", (document_word.iso_now(), key))
                    return
                db.execute("UPDATE jobs SET current_position=? WHERE id=?", (row["position"], key))
            try:
                current_profile = self.profile(job["source"], job["target"], job["doc_id"])
                if current_profile != profile:
                    raise ValueError("模型或術語表已變更，請還原設定後重試，或重新翻譯。")
                result = self.translate(row["original"], job["source"], job["target"],
                                        doc_id=job["doc_id"])
                if not isinstance(result, str) or not result.strip():
                    raise ValueError("本機模型沒有回傳譯文。")
            except Exception as err:
                with self.connect() as db:
                    db.execute("BEGIN IMMEDIATE")
                    if self.alive(job, db):
                        db.execute("UPDATE segments SET status='failed',error=? WHERE id=?",
                                   (str(err)[:1600], row["id"]))
                raise
            with self.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                if not self.alive(job, db):
                    return
                db.execute("UPDATE segments SET status='done',error='',translated=?,machine=? WHERE id=?",
                           (result.strip(), result.strip(), row["id"]))
                db.execute("UPDATE jobs SET done=done+1,updated_at=? WHERE id=?", (document_word.iso_now(), key))

    def action(self, key, command):
        if command not in {"pause", "resume", "retry", "restart"}:
            abort(404)
        job = self.get(key)
        if command in {"resume", "retry"} and job["done"] and job["profile"]:
            if self.profile(job["source"], job["target"], job["doc_id"]) != job["profile"]:
                abort(409, description="模型或術語表已變更。請還原舊設定以繼續，或重新翻譯整份文件。")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            job = dict(db.execute("SELECT * FROM jobs WHERE id=?", (key,)).fetchone())
            if command == "pause":
                if job["status"] in {"running", "queued"}:
                    db.execute("UPDATE jobs SET status='paused',generation=generation+1,updated_at=? WHERE id=?",
                               (document_word.iso_now(), key))
            elif command == "restart":
                if job["stage"] == "extracting" and not job["total"] and job["extracted"] == job["units"]:
                    db.execute("DELETE FROM segments WHERE job_id=?", (key,))
                    db.execute("UPDATE jobs SET extracted=0,warnings=0 WHERE id=?", (key,))
                db.execute("UPDATE segments SET status='pending',error='',translated='',machine='' WHERE job_id=? AND status NOT IN ('review','edited')", (key,))
                retained = db.execute("SELECT COUNT(*) FROM segments WHERE job_id=? AND status='edited'", (key,)).fetchone()[0]
                stage = "translating" if job["extracted"] == job["units"] and job["total"] else "extracting"
                db.execute("""UPDATE jobs SET status='queued',stage=?,done=?,profile='',generation=generation+1,
                              error='',current_position='',updated_at=? WHERE id=?""", (stage, retained, document_word.iso_now(), key))
            elif job["status"] in {"paused", "failed"}:
                if job["stage"] == "extracting" and not job["total"] and job["extracted"] == job["units"]:
                    db.execute("DELETE FROM segments WHERE job_id=?", (key,))
                    db.execute("UPDATE jobs SET extracted=0,warnings=0 WHERE id=?", (key,))
                db.execute("UPDATE jobs SET status='queued',generation=generation+1,error='',updated_at=? WHERE id=?",
                           (document_word.iso_now(), key))
        if command != "pause":
            self.kick()
        return public(self.get(key))

    def export(self, key, fmt):
        if fmt not in {"docx", "md"}:
            abort(400, description="可匯出 Word 或 Markdown。")
        with self.connect() as db:
            db.execute("BEGIN")
            row = db.execute("SELECT * FROM jobs WHERE id=?", (key,)).fetchone()
            if not row:
                abort(404)
            job = dict(row)
            if job["status"] != "completed":
                abort(409, description="完成整份翻譯後即可匯出。")
            rows = [dict(s) for s in db.execute("SELECT * FROM segments WHERE job_id=? ORDER BY id", (key,))]
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", job["title"]).strip(" .")[:120] or "文件"
        title = name + " · 雙語對照"
        output = tempfile.SpooledTemporaryFile(max_size=6 * 1024 * 1024, mode="w+b", dir=self.root)
        try:
            if fmt == "md":
                output.write(("# " + title + "\n\n").encode("utf-8"))
                for s in rows:
                    section = f"## {s['position']}\n\n{s['original']}\n\n{s['translated'] or s['error']}\n\n"
                    output.write(section.encode("utf-8"))
                mime = "text/markdown"
            else:
                if job["kind"] == "docx":
                    document_word.bilingual_copy(self.input_path(job), rows, output)
                else:
                    document_word.pdf_to_word(title, rows, output)
                mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            output.seek(0)
            response = send_file(output, mimetype=mime, as_attachment=True, download_name=name + "-雙語." + fmt)
            response.call_on_close(output.close)
            return response
        except BaseException:
            output.close()
            raise


def register_document_translation(app, data, doc_path, library, save_ocr_page,
                                  *, segment_translator=None, profile=None):
    def local_translate(*args, **kwargs):
        return translator.translate_document_segment(*args, **kwargs)
    def local_profile(*args):
        return translator.document_profile(*args)
    jobs = DocumentJobs(data, doc_path, library, save_ocr_page, segment_translator or local_translate, profile or local_profile)
    address = "/api/document-translations"

    @app.route(address, methods=["GET", "POST"])
    def document_translations():
        if request.method == "GET":
            with jobs.connect() as db:
                return jsonify(items=[public(r) for r in db.execute("SELECT * FROM jobs ORDER BY created_at DESC,rowid DESC")])
        upload = request.files.get("file")
        fields = request.form if request.mimetype == "multipart/form-data" else request.get_json(silent=True)
        if fields is None or not hasattr(fields, "get"):
            abort(400, description="請選擇一份文件。")
        return jsonify(public(jobs.create(upload, fields))), 201

    @app.get(address + "/<key>")
    def document_translation_job(key):
        return jsonify(public(jobs.get(key)))

    @app.get(address + "/<key>/segments")
    def document_translation_segments(key):
        jobs.get(key)
        offset = max(0, request.args.get("offset", 0, type=int))
        limit = min(250, max(1, request.args.get("limit", 100, type=int)))
        with jobs.connect() as db:
            total = db.execute("SELECT COUNT(*) FROM segments WHERE job_id=?", (key,)).fetchone()[0]
            rows = db.execute("SELECT " + SEGMENT + " FROM segments WHERE job_id=? ORDER BY id LIMIT ? OFFSET ?",
                              (key, limit, offset))
            return jsonify(total=total, items=[dict(r) for r in rows])

    @app.patch(address + "/<key>/segments/<int:sid>")
    def document_translation_edit(key, sid):
        body = request.get_json(silent=True)
        value = body.get("translated") if isinstance(body, dict) else None
        if not isinstance(value, str) or not value.strip() or len(value) > 50000:
            abort(400, description="請填寫譯文（上限 50,000 字元）。")
        with jobs.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status FROM segments WHERE id=? AND job_id=?", (sid, key)).fetchone()
            if not row:
                abort(404)
            if row["status"] not in {"done","edited"}:
                abort(409, description="此段尚未譯完，請稍後再編輯。")
            db.execute("UPDATE segments SET translated=?,status='edited' WHERE id=?", (value.strip(), sid))
            db.execute("UPDATE jobs SET updated_at=? WHERE id=?", (document_word.iso_now(), key))
            return jsonify(dict(db.execute("SELECT " + SEGMENT + " FROM segments WHERE id=?", (sid,)).fetchone()))

    @app.post(address + "/<key>/<command>")
    def document_translation_action(key, command):
        return jsonify(jobs.action(key, command))

    @app.get(address + "/<key>/export")
    def document_translation_export(key):
        return jobs.export(key, request.args.get("format", "docx"))

    @app.get(address + "/<key>/source")
    def document_translation_source(key):
        job = jobs.get(key)
        return send_file(jobs.input_path(job), as_attachment=job["kind"] != "pdf",
                         download_name=Path(job["title"]).name + "." + job["kind"], conditional=True)

    return jobs
