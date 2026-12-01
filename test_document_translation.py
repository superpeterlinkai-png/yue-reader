"""Exercise file import, local jobs, durable state and bilingual Word output."""
from contextlib import contextmanager
from hashlib import sha256
import io
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch
import zipfile

from flask import Flask
import pymupdf

import document_translation
import document_word


def test_pdf(as_image=False):
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((55, 60), "Faith and reason", fontsize=16)
        page.insert_text((55, 140), "Read this paragraph before the next chapter.")
        if as_image:
            image = page.get_pixmap().tobytes("png")
            with pymupdf.open() as scanned:
                scanned.new_page().insert_image(page.rect, stream=image)
                return scanned.tobytes(deflate=True)
        second = doc.new_page()
        second.insert_text((55, 80), "A second page.")
        return doc.tobytes()


def test_word():
    initial = io.BytesIO()
    document_word.pdf_to_word("Fixture", [], initial)
    w = document_word.W
    def paragraph(text, props=""):
        return f"<w:p>{props}<w:r><w:t>{text}</w:t></w:r></w:p>"
    main = f'<w:document xmlns:w="{w}"><w:body>' + paragraph("A heading", '<w:pPr><w:pStyle w:val="Heading1"/></w:pPr>') + (
        '<w:p><w:r><w:t>Body text</w:t></w:r><w:r><w:footnoteReference w:id="2"/></w:r></w:p>'
        '<w:tbl><w:tblPr/><w:tblGrid><w:gridCol w:w="4000"/></w:tblGrid><w:tr><w:tc>' +
        paragraph("Table cell") + '</w:tc></w:tr></w:tbl><w:sectPr/></w:body></w:document>')
    footer = f'<w:footnotes xmlns:w="{w}"><w:footnote w:id="2">' + paragraph("Note text") + '</w:footnote></w:footnotes>'
    output = io.BytesIO()
    with zipfile.ZipFile(initial) as src, zipfile.ZipFile(output, "w") as dst:
        for name in src.namelist():
            raw = src.read(name)
            if name == "word/document.xml":
                raw = main.encode()
            elif name == "[Content_Types].xml":
                raw = raw.replace(b'</Types>', b'<Override PartName="/word/footnotes.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"/></Types>')
            elif name == "word/_rels/document.xml.rels":
                raw = raw.replace(b'</Relationships>', f'<Relationship Id="rId4" Type="{document_word.REL}/footnotes" Target="footnotes.xml"/></Relationships>'.encode())
            dst.writestr(name, raw)
        dst.writestr("word/footnotes.xml", footer)
    return output.getvalue()


class DocumentTranslationTests(unittest.TestCase):
    def setUp(self):
        test_root = Path(__file__).parent / ".test-work"
        test_root.mkdir(exist_ok=True)
        self.work = tempfile.TemporaryDirectory(dir=test_root)
        self.root = Path(self.work.name)
        self.profile = "local-profile-A"
        self.calls = []
        self.hook = None
        self.setup_app()

    def setup_app(self):
        self.app = Flask("document-tests")
        def translate(text, source, target, **kwargs):
            self.calls.append((text, source, target, kwargs))
            if self.hook:
                self.hook(text)
            return "譯文 " + text
        self.jobs = document_translation.register_document_translation(
            self.app, self.root, lambda key: self.root / "library.pdf", self.library,
            None, segment_translator=translate, profile=lambda *a: self.profile)
        self.client = self.app.test_client()
        self.api = "/api/document-translations"

    def tearDown(self):
        self.join()
        self.work.cleanup()

    def join(self):
        worker = self.jobs.worker
        if worker:
            worker.join(8)
            self.assertFalse(worker.is_alive())

    @contextmanager
    def library(self):
        db = sqlite3.connect(self.root / "fixture-library.sqlite3")
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def create(self, filename, data):
        result = self.client.post(self.api, data={"file": (io.BytesIO(data), filename), "source": "auto", "target": "zh-TW"})
        self.assertEqual(result.status_code, 201, result.get_data(as_text=True))
        return self.api + "/" + result.json["id"]

    def download(self, url):
        with self.client.get(url) as response:
            self.assertEqual(response.status_code, 200)
            return response.get_data()

    def test_word_structure_edit_export_and_restart(self):
        data = test_word()
        url = self.create("樣本.docx", data)
        self.join()
        job = self.client.get(url).json
        self.assertEqual((job["status"], job["done"], job["total"]), ("completed", 4, 4), job)
        rows = self.client.get(url + "/segments").json["items"]
        self.assertIn("表 1 · 第 1 行第 1 格", rows[2]["position"])
        self.assertIn("腳註", rows[3]["position"])
        self.assertIn("標題", rows[0]["position"])
        saved = self.client.patch(url + "/segments/" + str(rows[2]["id"]), json={"translated": "我修訂的譯文"})
        self.assertEqual(saved.json["status"], "edited")
        self.assertEqual(saved.json["machine"], "譯文 Table cell")
        binary = self.download(url + "/export")
        with zipfile.ZipFile(io.BytesIO(binary)) as archive:
            with document_word.xml_doc(archive.read("word/document.xml")) as dom:
                self.assertEqual(len(dom.getElementsByTagNameNS(document_word.W, "footnoteReference")), 1)
                cell = dom.getElementsByTagNameNS(document_word.W, "tc")[0]
                self.assertEqual([document_word.paragraph_text(p) for p in cell.getElementsByTagNameNS(document_word.W, "p")],
                                 ["Table cell", "我修訂的譯文"])
            footnotes = archive.read("word/footnotes.xml").decode()
            self.assertIn("譯文 Note text", footnotes)
        self.assertEqual(self.jobs.input_path(job).read_bytes(), data)
        self.assertIn("我修訂的譯文", self.download(url + "/export?format=md").decode())
        self.setup_app()
        self.assertEqual(self.client.get(url).json["done"], 4)
        self.assertEqual(self.client.get(url + "/segments?offset=2&limit=1").json["items"][0]["translated"], "我修訂的譯文")
        self.profile = "changed"
        self.client.post(url + "/restart")
        self.join()
        self.assertEqual(self.client.get(url).json["done"], 4)
        self.assertEqual(self.client.get(url + "/segments?offset=2&limit=1").json["items"][0]["translated"], "我修訂的譯文")

    def test_resume_retry_profile_change_and_no_repeated_completed_work(self):
        blocked = threading.Event()
        release = threading.Event()
        def hold_second(text):
            if text == "Body text":
                blocked.set()
                release.wait(6)
        self.hook = hold_second
        url = self.create("sample.docx", test_word())
        self.assertTrue(blocked.wait(4))
        self.assertEqual(self.client.post(url + "/pause").json["status"], "paused")
        release.set()
        self.join()
        self.assertEqual(self.client.get(url).json["done"], 1)
        self.assertEqual(self.client.get(url + "/export").status_code, 409)
        self.profile = "local-profile-B"
        self.assertEqual(self.client.post(url + "/resume").status_code, 409)
        self.profile = "local-profile-A"
        def fail(text):
            raise RuntimeError("測試模型暫時離線")
        self.hook = fail
        self.client.post(url + "/resume")
        self.join()
        self.assertEqual(self.client.get(url).json["status"], "failed")
        self.assertIn("暫時離線", self.client.get(url).json["error"])
        self.hook = None
        self.client.post(url + "/retry")
        self.join()
        self.assertEqual(self.client.get(url).json["done"], 4)
        self.assertEqual([c[0] for c in self.calls].count("A heading"), 1)
        self.profile = "local-profile-B"
        self.client.post(url + "/restart")
        self.join()
        self.assertEqual(self.client.get(url).json["done"], 4)
        self.assertEqual([c[0] for c in self.calls].count("A heading"), 2)

    def test_pdf_page_labels_library_ocr_and_external_scan(self):
        url = self.create("paper.pdf", test_pdf())
        self.join()
        self.assertEqual(self.client.get(url).json["status"], "completed")
        rows = self.client.get(url + "/segments").json["items"]
        self.assertIn("PDF 第 2 頁", rows[-1]["position"])
        with zipfile.ZipFile(io.BytesIO(self.download(url + "/export"))) as archive:
            self.assertIn("PDF 第 2 頁", archive.read("word/document.xml").decode())
            self.assertIn("譯文", archive.read("word/document.xml").decode())
        scan = test_pdf(as_image=True)
        (self.root / "library.pdf").write_bytes(scan)
        with self.library() as db:
            db.executescript("CREATE TABLE docs(id INTEGER, title TEXT, sha256 TEXT,page_offset INTEGER); CREATE TABLE pages(doc_id INTEGER,page INTEGER,text TEXT,ocr INTEGER);")
            db.execute("INSERT INTO docs VALUES(1,'我的書',?,0)", (sha256(scan).hexdigest(),))
            db.execute("INSERT INTO pages VALUES(1,1,'已校正的 OCR 文字',1)")
        with patch("pdf_engine.ocr_page", side_effect=AssertionError("should use cache")):
            job = self.client.post(self.api, json={"doc_id": 1, "source": "zh-TW", "target": "en"}).json
            self.join()
            result = self.client.get(self.api + "/" + job["id"] + "/segments").json["items"][0]
            self.assertEqual(result["original"], "已校正的 OCR 文字")
            self.assertEqual(self.calls[-1][3]["doc_id"], 1)
        with patch("pdf_engine.ocr_page", return_value={"text": "Scanned paragraph", "words": []}) as ocr:
            url = self.create("scan.pdf", scan)
            self.join()
            ocr.assert_called_once()
            self.assertEqual(self.client.get(url + "/segments").json["items"][0]["translated"], "譯文 Scanned paragraph")

    def test_pdf_range_and_real_page_numbers(self):
        for value in ("0", "3", "2.4"):
            self.assertEqual(self.client.post(self.api, data={"file": (io.BytesIO(test_pdf()), "paper.pdf"),
                                                              "start_page": value}).status_code, 400)
        job = self.client.post(self.api, data={"file": (io.BytesIO(test_pdf()), "paper.pdf"),
                                               "start_page": "2", "end_page": "2"}).json
        self.join()
        self.assertEqual((job["start_page"], job["end_page"], job["units"]), (2, 2, 1))
        url = self.api + "/" + job["id"]
        saved = self.client.get(url + "/segments").json["items"]
        self.assertEqual([s["page"] for s in saved], [2])
        self.assertNotIn("PDF 第 1 頁", self.download(url + "/export?format=md").decode())

    def test_columns_and_cross_page_sentence(self):
        with pymupdf.open() as doc:
            p = doc.new_page()
            for x,y,text in [(50,100,"Left first."),(315,100,"Right first."),(50,180,"Left second."),(315,180,"Right second.")]:
                p.insert_text((x,y),text)
            blocks, warnings = document_translation.ordered_pdf_text(p)
            self.assertEqual(blocks, ["Left first.", "Left second.", "Right first.", "Right second."])
            self.assertTrue(warnings)
        with pymupdf.open() as doc:
            doc.new_page().insert_text((50,300),"The text may have been revised by")
            doc.new_page().insert_text((50,100),"a later editor of this work.")
            original = doc.tobytes()
        url = self.create("joined.pdf",original)
        self.join()
        got = self.client.get(url + "/segments").json["items"]
        self.assertEqual(len(got),1)
        self.assertEqual((got[0]["page"],got[0]["end_page"]),(1,2))
        self.assertIn("a later editor",got[0]["original"])
        self.assertEqual(self.download(url + "/source"),original)

    def test_bad_upload_and_unrecognised_page_are_explicit(self):
        self.assertEqual(self.client.post(self.api, data={"file": (io.BytesIO(b"not a file"), "fake.docx")}).status_code, 400)
        with patch("pdf_engine.ocr_page", return_value={"text": "", "words": []}):
            url = self.create("scan.pdf", test_pdf(as_image=True))
            self.join()
            job = self.client.get(url).json
            self.assertEqual(job["status"], "failed")
            self.assertEqual(job["warnings"], 1)
            self.assertEqual(self.client.get(url + "/segments").json["items"][0]["status"], "review")


if __name__ == "__main__":
    unittest.main()
