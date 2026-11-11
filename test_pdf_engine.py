"""Meaningful PDF round-trip and rotated/cropped-coordinate regression checks."""
from pathlib import Path
import hashlib
import unittest

import pymupdf as fitz
import pdf_engine

WORK = Path(__file__).resolve().parent / '.test-work' / 'pdf_engine'


class PDFEngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        WORK.mkdir(parents=True, exist_ok=True)
        cls.source = WORK / "source.pdf"
        with fitz.open() as doc:
            p = doc.new_page(width=600, height=800)
            p.insert_text((65, 95), "Chapter 1 Introduction", fontsize=20)
            p.insert_text((65, 145), "A source quotation survives PDF export.", fontsize=12)
            p.insert_text((65, 180), "A source quotation survives PDF export again.", fontsize=12)
            p2 = doc.new_page(width=600, height=800)
            p2.insert_text((100, 150), "Chapter 2 Discussion", fontsize=20)
            p2.insert_text((100, 200), "Rotated and cropped text remains selectable.", fontsize=12)
            p2.set_cropbox(fitz.Rect(50, 80, 550, 720))
            p2.set_rotation(90)
            doc.set_metadata({"title": "Test reading document", "author": "Test Author"})
            doc.save(cls.source)

    def test_inspect_and_candidate(self):
        result = pdf_engine.inspect_pdf(self.source)
        self.assertEqual(result["title"], "Test reading document")
        self.assertEqual(result["author"], "Test Author")
        self.assertEqual(result["page_count"], 2)
        self.assertTrue(result["has_text"])
        self.assertEqual(result["outline_source"], "candidate")
        self.assertTrue(result["outline"])
        self.assertEqual(result["pages"][0]["label"], "")
        self.assertIn("quotation survives", result["pages"][0]["text"])
        toc = pdf_engine.generate_outline(self.source)
        self.assertEqual(toc["source"], "candidate")
        self.assertIn({"title": "Chapter 2 Discussion", "page": 2, "level": 1}, toc["items"])

    def test_export_preserves_content_and_original(self):
        digest = hashlib.sha256(self.source.read_bytes()).hexdigest()
        with fitz.open(self.source) as doc:
            page = doc[1]
            text_rect = page.search_for("Rotated and cropped")[0]
            visual = text_rect * page.rotation_matrix
            bounds = page.rect
            normalized = [visual.x0 / bounds.width, visual.y0 / bounds.height,
                          visual.width / bounds.width, visual.height / bounds.height]
            original_text = [p.get_text() for p in doc]
        outline = [{"title": "引言 / Introduction", "page": 1, "level": 1},
                   {"title": "Discussion", "page": 2, "level": 2}]
        notes = [{"page": 2, "rects": [normalized], "quote": "Rotated and cropped",
                  "note": "中文批注", "color": "blue"}]
        exported = pdf_engine.export_pdf(self.source, outline, notes)
        (WORK / "exported.pdf").write_bytes(exported)
        with fitz.open(stream=exported, filetype="pdf") as doc:
            self.assertEqual([p.get_text() for p in doc], original_text)
            self.assertEqual(doc.get_toc(), [[1, "引言 / Introduction", 1], [2, "Discussion", 2]])
            page = doc[1]
            annotations = list(page.annots())
            self.assertEqual(len(annotations), 1)
            self.assertIn("中文批注", annotations[0].info["content"])
            quad = fitz.Quad(annotations[0].vertices).rect
            self.assertAlmostEqual(quad.x0, text_rect.x0, places=2)
            self.assertAlmostEqual(quad.y0, text_rect.y0, places=2)
            self.assertAlmostEqual(quad.x1, text_rect.x1, places=2)
            self.assertAlmostEqual(quad.y1, text_rect.y1, places=2)
            page.get_pixmap(matrix=fitz.Matrix(1, 1), alpha=False).save(WORK / "exported-rotated.png")
            doc[0].get_pixmap(matrix=fitz.Matrix(.8, .8), alpha=False).save(WORK / "exported-page1.png")
        self.assertEqual(hashlib.sha256(self.source.read_bytes()).hexdigest(), digest)
        self.assertTrue(pdf_engine.thumbnail(self.source).startswith(b"\x89PNG"))
        self.assertEqual(pdf_engine.generate_outline(WORK / "exported.pdf")["source"], "embedded")

    def test_ocr_bounds(self):
        with self.assertRaisesRegex(ValueError, "页码"):
            pdf_engine.ocr_page(self.source, 0)

    def test_clear_two_column_ocr_order(self):
        lines = []
        for n in range(6):
            for label, x in (("left", 50), ("right", 550)):
                lines.append({"text": f"{label} {n}",
                              "box": [[x, n * 30], [x + 390, n * 30],
                                      [x + 390, n * 30 + 20], [x, n * 30 + 20]]})
        text = pdf_engine._ocr_lines_to_text(lines, 1000)
        self.assertLess(text.index("left 5"), text.index("right 0"))

    def test_contents_maps_real_headings_without_guessing_page_offset(self):
        pages = [{"page": i, "text": "ordinary body prose"} for i in range(1, 15)]
        pages[0]["text"] = "Digitized by the Internet Archive\nin 2020\nhttps://archive.org/example"
        pages[1]["text"] = "CONTENTS\n1. Alpha and Culture, 10\n2. Beta and Society, 20\n3. vGamma and Religion, 30"
        # These destinations intentionally have no consistent printed/PDF offset.
        pages[4]["text"] = "Alpha and Culture\nThe actual first chapter begins here."
        pages[8]["text"] = "Beta and Society\nThe second chapter begins here."
        pages[11]["text"] = "Gamma and Religion:\nThe final chapter begins here."
        toc = pdf_engine._contents_outline(pages)
        self.assertEqual([x["page"] for x in toc], [5, 9, 12])
        self.assertEqual(toc[-1]["title"], "3. Gamma and Religion")
        self.assertFalse(any("Digitized" in x["title"] for x in toc))

    def test_scan_font_sizes_do_not_create_frontmatter_headings(self):
        lines = [{"text": text, "size": 30, "bold": False, "page": 1}
                 for text in ["Example Author", "Digitized by the Internet Archive", "in 2018 with funding from"]]
        lines.append({"text": "Chapter 1 Introduction", "size": 12, "bold": False, "page": 15})
        headings = pdf_engine._heading_candidates(lines, pdf_engine.Counter({12: 5000}), pdf_engine.Counter(), 300,
                                                 trust_typography=False)
        self.assertEqual(headings, [{"title": "Chapter 1 Introduction", "page": 15, "level": 1}])

    def test_ocr_contents_requires_user_page_calibration(self):
        cached = [{"page": 5, "text": "CONTENTS\nPreface ... v\n1. Introduction ... 1\n2. Conclusion ... 20"}]
        uncalibrated = pdf_engine.outline_from_ocr_pages(cached, page_count=40)
        self.assertTrue(uncalibrated["needs_page_calibration"])
        self.assertEqual(uncalibrated["items"], [])
        self.assertEqual(len(uncalibrated["printed_entries"]), 3)
        calibrated = pdf_engine.outline_from_ocr_pages(cached, page_offset=8, page_count=40)
        self.assertFalse(calibrated["needs_page_calibration"])
        self.assertEqual([x["page"] for x in calibrated["items"]], [9, 28])
        self.assertIn("罗马页码", calibrated["notice"])

    def test_ocr_contents_rejoins_separate_page_number_boxes(self):
        words = [{"text": "CONTENTS", "bbox": [.3, .1, .3, .04]}]
        for y, title, page in ((.2, "1. Introduction", "1"), (.3, "2. Conclusion", "20")):
            words.extend([{"text": title, "bbox": [.15, y, .4, .03]},
                          {"text": page, "bbox": [.83, y, .04, .03]}])
        result = pdf_engine.outline_from_ocr_pages(
            [{"page": 5, "text": "CONTENTS\n1. Introduction\n1\n2. Conclusion\n20", "words": words}],
            page_offset=8, page_count=40)
        self.assertEqual([x["page"] for x in result["items"]], [9, 28])

    def test_invisible_chinese_ocr_layer_preserves_pixels_and_rotation(self):
        source = WORK / "scanned-source.pdf"
        records, expected = [], []
        with fitz.open() as vector, fitz.open() as scanned:
            for index in range(2):
                page = vector.new_page(width=600, height=800)
                page.insert_text((110, 180), "Religious experience", fontsize=16)
                page.insert_text((110, 220), "宗教经验与文本解释", fontsize=18, fontname="china-s")
                pixels = page.get_pixmap(alpha=False).tobytes("png")
                scan = scanned.new_page(width=600, height=800)
                scan.insert_image(scan.rect, stream=pixels)
                if index:
                    for target in (page, scan):
                        target.set_cropbox(fitz.Rect(50, 80, 550, 720))
                        target.set_rotation(90)
                words = []
                for quote in ("Religious experience", "宗教经验与文本解释"):
                    rectangle = page.search_for(quote)[0] * page.rotation_matrix
                    words.append({"text": quote, "bbox": [rectangle.x0 / page.rect.width,
                                  rectangle.y0 / page.rect.height, rectangle.width / page.rect.width,
                                  rectangle.height / page.rect.height], "confidence": 1})
                records.append({"page": index + 1, "text": "\n".join(x["text"] for x in words), "words": words})
                expected.append(scan.get_pixmap(alpha=False).samples)
            scanned.save(source)
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        result = pdf_engine.export_pdf(source, [], [], ocr_pages=records)
        (WORK / "scanned-searchable.pdf").write_bytes(result)
        with fitz.open(stream=result, filetype="pdf") as doc:
            for index, page in enumerate(doc):
                self.assertEqual(page.get_pixmap(alpha=False).samples, expected[index])
                text = page.get_text()
                self.assertIn("宗教经验与文本解释", text)
                self.assertIn("Religious experience", text)
                self.assertEqual(len(page.search_for("宗教经验")), 1)
                actual = page.search_for("宗教经验与文本解释")[0] * page.rotation_matrix
                x, y, w, h = records[index]["words"][1]["bbox"]
                expected_rect = fitz.Rect(x * page.rect.width, y * page.rect.height,
                                          (x + w) * page.rect.width, (y + h) * page.rect.height)
                self.assertGreater((actual & expected_rect).get_area() / max(1, actual.get_area()), .8)
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), digest)

    def test_export_does_not_stack_ocr_over_native_text(self):
        records = [{"page": 1, "words": [{"text": "A source quotation survives PDF export.", "bbox": [.1, .1, .7, .1]}]}]
        result = pdf_engine.export_pdf(self.source, [], [], ocr_pages=records)
        with fitz.open(self.source) as original, fitz.open(stream=result, filetype="pdf") as exported:
            self.assertEqual(original[0].get_text(), exported[0].get_text())


if __name__ == "__main__":
    unittest.main()
