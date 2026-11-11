"""Local PDF extraction, navigation, OCR and non-destructive export.

Page numbers are one-based. Rectangle coordinates are fractions of the visible,
rotated PDF page, matching the browser canvas. Source files are always read-only.
"""
from __future__ import annotations

from collections import Counter
from difflib import SequenceMatcher
import math
from pathlib import Path
import re
import threading

import pymupdf as fitz
from metadata_clean import clean_title, clean_author


_OCR_LOCK = threading.Lock()
_PDF_LOCK = threading.RLock()  # MuPDF is not safe for parallel threads.


def _open(path):
    doc = fitz.open(str(path))
    if not doc.is_pdf:
        doc.close()
        raise ValueError("文件不是 PDF")
    if doc.needs_pass:
        doc.close()
        raise ValueError("PDF 受密码保护，请先解锁后导入")
    if not doc.page_count:
        doc.close()
        raise ValueError("PDF 没有可阅读的页面")
    return doc


def _native_outline(doc):
    items = []
    for entry in doc.get_toc(simple=True):
        level, title, page = entry[:3]
        if not (1 <= page <= doc.page_count) or not str(title).strip():
            continue
        level = min(max(1, int(level)), (items[-1]["level"] + 1) if items else 1)
        items.append({"title": str(title).strip(), "page": int(page), "level": level})
    return items


def inspect_pdf(path):
    """Extract embedded text and native bookmarks, without speculative metadata."""
    with _PDF_LOCK, _open(path) as doc:
        metadata = doc.metadata or {}
        title = clean_title(metadata.get("title"), Path(path).name)
        author = clean_author(metadata.get("author"))
        pages = []
        outline = _native_outline(doc)
        outline_lines, font_weights, occurrences = [], Counter(), Counter()
        text_pages = 0
        # Empty labels remain empty. The browser must not treat PDF order as a
        # verified printed page number when the document has no label dictionary.
        has_labels = bool(doc.get_page_labels())
        for i, page in enumerate(doc):
            # Reuse a single MuPDF textpage for full text and heading typography.
            # This avoids parsing every page twice during the first library scan.
            textpage = page.get_textpage(flags=fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES)
            text = page.get_text("text", textpage=textpage, sort=True).replace("\x00", "")
            if len(text.strip()) >= 20:
                text_pages += 1
            if not outline and text.strip():
                _collect_outline_lines(page, i + 1, outline_lines, font_weights, occurrences, textpage)
            pages.append({"page": i + 1, "text": text,
                          "label": page.get_label() if has_labels else ""})
        outline_source = "embedded" if outline else "none"
        if not outline and font_weights:
            outline = _contents_outline(pages)
            if not outline:
                outline = _heading_candidates(outline_lines, font_weights, occurrences, doc.page_count,
                                              trust_typography=not _scan_like(doc))
            outline_source = "candidate" if outline else "none"
        elif not outline and not text_pages:
            outline_source = "needs_ocr"
        return {
            "title": title, "author": author,
            "page_count": doc.page_count, "has_text": bool(text_pages),
            "text_pages": text_pages, "pages": pages, "outline": outline,
            "outline_source": outline_source,
        }


_CHAPTER = re.compile(
    r"^(?:第[一二三四五六七八九十百零〇两壹贰參參肆伍陆柒捌玖拾\d]+[章节編篇部卷講讲回]|"
    r"(?:chapter|part|book|section)\s+(?:[ivxlcdm]+|\d+|one|two|three|four|five|six|seven|eight|nine|ten)\b)",
    re.I,
)
_NUMBERED = re.compile(r"^(?:\d{1,2}(?:\.\d{1,2}){0,3}[.、．]?\s+|[一二三四五六七八九十]+[、．]|[（(][一二三四五六七八九十\d]+[)）])\S")
_NAMED = re.compile(r"^(?:abstract|introduction|conclusion(?:s)?|references|bibliography|acknowledg(?:e)?ments?|appendi[xces]+|preface|foreword|contents|绪论|緒論|导论|導論|引言|序言|前言|摘要|結語|结语|結論|结论|參考文獻|参考文献|附录|附錄|目录|目錄)(?:\s|[:：]|$)", re.I)
_JUNK_HEADING = re.compile(r"(?:https?://|www\.|archive\.org|digitized|digitised|internet archive|funding from|kahle/austin|copyright|all rights reserved|isbn\b|cataloging.in.publication|published by|printed in|university press|出版社|版权所有|版權所有|数字化|數字化)", re.I)


def _scan_like(doc):
    """Invisible OCR's estimated font sizes are not reliable heading evidence."""
    sampled = list(range(min(5, doc.page_count)))
    if doc.page_count > 30:
        sampled.extend([min(20, doc.page_count - 1), doc.page_count // 2])
    full_images = 0
    for number in sampled:
        page = doc[number]
        area = page.rect.get_area()
        if area and any(fitz.Rect(image["bbox"]).get_area() >= area * .75 for image in page.get_image_info()):
            full_images += 1
    return full_images >= max(2, len(sampled) // 2)


def _heading_key(text):
    text = re.sub(r"^[^\w\u3400-\u9fff]+", "", text)
    text = re.sub(r"第\s*[-—]\s*([講讲章节])", r"第一\1", text)
    text = re.sub(r"^\s*\d{1,3}(?:\.\d+)*[.、．]?\s*", "", text)
    return re.sub(r"[^\w\u3400-\u9fff]+", "", text.casefold())


def _parse_contents_entries(pages):
    entries, contents_pages = [], set()
    contents_heading = re.compile(r"^\s*(?:(?:table\s+of\s+)?contents|目\s*[錄录])\s*$", re.I)
    for index, p in enumerate(pages[:25]):
        lines = [s.strip() for s in p["text"].splitlines() if s.strip()]
        if not any(contents_heading.fullmatch(line) for line in lines[:12]):
            continue
        # A continued contents page may omit its heading; inspect the following
        # two pages too, but only accept pages with at least three numbered rows.
        for cp in pages[index:index + 3]:
            if cp["page"] > p["page"] + 2:
                break  # Cached OCR pages can be sparse, not a contiguous book.
            found = []
            for raw in cp["text"].splitlines():
                match = re.match(r"^\s*(.{3,150}?)\s*[,，.．·…\s]\s*(\d{1,4}|[ivxlcdm]{1,8})\s*$", raw, re.I)
                if not match:
                    continue
                title = re.sub(r"\s+", " ", re.sub(r"[\s,，.．·…]+$", "", match.group(1)).strip())
                title = re.split(r"[.．·…•*\"'](?:[\s.．·…•*\"']{2,})", title, maxsplit=1)[0].strip()
                key = _heading_key(title)
                if len(key) < 3 or _JUNK_HEADING.search(title) or not re.search(r"[A-Za-z\u3400-\u9fff]", title):
                    continue
                # A year-ending sentence is not a table-of-contents row.
                if len(title.split()) > 18 or re.search(r"[;；。]", title):
                    continue
                found.append({"title": title, "key": key, "printed": match.group(2), "source_page": cp["page"]})
            minimum = 2 if cp["page"] == p["page"] else max(3, len(cp["text"].splitlines()) * .2)
            if len(found) >= minimum:
                entries.extend(found)
                contents_pages.add(cp["page"])
    seen, unique = set(), []
    for entry in entries:
        if entry["key"] not in seen:
            seen.add(entry["key"])
            unique.append(entry)
    return unique, contents_pages


def _contents_outline(pages):
    """Map a printed contents list to actual chapter text, never a guessed offset.

    Contents page numbers are read only as entry delimiters. Every returned PDF
    destination has independently matched heading text near the top of that page.
    Minor OCR errors can match fuzzily; short generic titles require exact text.
    """
    unique, contents_pages = _parse_contents_entries(pages)
    if len(unique) < 2:
        return []
    # Match only opening lines, avoiding chapter names mentioned mid-paragraph.
    openings = []
    for p in pages:
        if p["page"] in contents_pages:
            continue
        lines = [s.strip() for s in p["text"].splitlines() if s.strip()][:10]
        chunks = []
        for i, line in enumerate(lines):
            if len(line) > 150:
                continue
            for n in (1, 2, 3):
                text = " ".join(lines[i:i + n])
                if len(text) <= 190:
                    chunks.append((i, text, _heading_key(text)))
        openings.append((p["page"], chunks))
    mapped = []
    previous = max(contents_pages)
    for entry in unique:
        wanted = entry["key"]
        match_result = None
        for page_number, chunks in openings:
            if page_number <= previous:
                continue
            for line_index, raw, candidate in chunks:
                if len(candidate) < len(wanted) * .8:
                    continue
                exact = candidate.startswith(wanted)
                score = 1.0 if exact else 0.0
                if not exact and len(wanted) >= 12:
                    score = max(SequenceMatcher(None, wanted, candidate[:length]).ratio()
                                for length in range(max(1, len(wanted) - 2), len(wanted) + 3))
                if score >= .9 and line_index < 7:
                    match_result = (page_number, raw)
                    break
            if match_result:
                break
        if match_result:
            page_number, matched_title = match_result
            display = entry["title"]
            # Correct small OCR noise only using the matched printed heading.
            if not _heading_key(matched_title).startswith(wanted):
                prefix = re.match(r"^(\d{1,3}[.、．]?\s*)", display)
                body = matched_title.split(":", 1)[0].strip()
                if len(body) <= len(display) + 12:
                    display = (prefix.group(1) if prefix else "") + body
            mapped.append({"title": display, "page": page_number, "level": 1})
            previous = page_number
    return mapped if len(mapped) >= 2 and len(mapped) >= len(unique) * .6 else []


def _ocr_contents_text(record):
    """Rejoin titles and separately detected right-aligned page numbers."""
    words = []
    for word in record.get("words") or []:
        box = word.get("bbox")
        if isinstance(box, (list, tuple)) and len(box) == 4 and word.get("text"):
            try:
                x, y, w, h = (float(v) for v in box)
                if w > 0 and h > 0:
                    words.append({"text": str(word["text"]), "x": x, "y": y, "w": w, "h": h})
            except (ValueError, TypeError):
                pass
    if not words:
        return str(record.get("text") or "")
    left = [w for w in words if w["x"] + w["w"] < .515]
    right = [w for w in words if w["x"] > .485]
    numeric_right = sum(bool(re.fullmatch(r"[\divxlcdm .·…]+", w["text"], re.I)) for w in right)
    columns = [words]
    # Keep actual facing pages separate, but not a TOC's numeric right column.
    if (len(left) >= 5 and len(right) >= 5 and numeric_right < len(right) * .5
            and len(left) + len(right) >= len(words) * .9):
        columns = [left, right]
    output = []
    for column in columns:
        rows = []
        for word in sorted(column, key=lambda w: (w["y"] + w["h"] / 2, w["x"])):
            center = word["y"] + word["h"] / 2
            row = next((r for r in reversed(rows[-3:])
                        if abs(center - r["center"]) < max(.004, min(word["h"], r["height"]) * .6)), None)
            if row is None:
                rows.append({"center": center, "height": word["h"], "words": [word]})
            else:
                row["words"].append(word)
        output.extend(" ".join(w["text"] for w in sorted(r["words"], key=lambda w: w["x"]))
                      for r in rows)
    return "\n".join(output)


def outline_from_ocr_pages(ocr_pages, page_offset=None, page_count=None):
    """Build navigation from actual OCR contents rows and verified page mapping.

    A user-supplied fixed offset is explicit evidence, not an inferred offset.
    Roman-numbered front matter is never mapped with that Arabic-page offset.
    """
    pages = sorted(({"page": int(p["page"]), "text": _ocr_contents_text(p)}
                    for p in ocr_pages if p.get("page") and p.get("text")), key=lambda p: p["page"])
    entries, _ = _parse_contents_entries(pages)
    printed = [{"title": x["title"], "printed_page": x["printed"],
                "source_page": x["source_page"], "level": 1} for x in entries]
    verified = _contents_outline(pages) if entries else []
    if verified:
        return {"items": verified, "source": "candidate", "printed_entries": printed,
                "needs_page_calibration": False,
                "notice": f"已从目录页识别并在已 OCR 的章节正文中匹配 {len(verified)} 项，请核对跳转。"}
    if not entries:
        return {"items": [], "source": "needs_ocr", "printed_entries": [],
                "needs_page_calibration": False,
                "notice": "尚未找到可解析的目录表。请识别实际目录页（含标题与印刷页码），再生成目录。"}
    if page_offset is None:
        return {"items": [], "source": "needs_page_calibration", "printed_entries": printed,
                "needs_page_calibration": True,
                "notice": f"已读出 {len(entries)} 条印刷目录。请在书目信息中校准一个正文页的印刷页码，再生成跳转；当前没有猜测 PDF 页码。"}
    items, skipped = [], 0
    for entry in entries:
        if not entry["printed"].isdigit():
            skipped += 1
            continue
        destination = int(entry["printed"]) + int(page_offset)
        if destination < 1 or (page_count and destination > int(page_count)):
            skipped += 1
            continue
        items.append({"title": entry["title"], "page": destination, "level": 1})
    notice = f"按你校准的印刷页差生成 {len(items)} 项候选目录，请逐项核对。"
    if skipped:
        notice += f" {skipped} 项使用罗马页码或超出文献范围，未自动映射。"
    return {"items": items, "source": "candidate" if items else "needs_page_calibration",
            "printed_entries": printed, "needs_page_calibration": not bool(items), "notice": notice}


def _collect_outline_lines(page, page_number, lines, font_weights, occurrences, textpage=None):
    page_lines = []
    flags = fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES
    for block in page.get_text("dict", flags=flags, textpage=textpage, sort=True).get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            spans = line.get("spans", [])
            text = "".join(span.get("text", "") for span in spans).strip()
            if not text:
                continue
            for span in spans:
                font_weights[round(span.get("size", 10) * 2) / 2] += len(span.get("text", "").strip())
            if not 2 <= len(text) <= 140:
                continue
            page_lines.append({"text": text, "size": max((s.get("size", 10) for s in spans), default=10),
                               "bold": any(s.get("flags", 0) & 16 for s in spans), "page": page_number})
    combined = " ".join(x["text"] for x in page_lines)
    publication_page = bool(re.search(r"(?:出版品預行編目|Cataloging.in.Publication|ISBN)", combined, re.I)) and bool(
        re.search(r"(?:出版|印刷|copyright|rights reserved|printed|cataloging)", combined, re.I))
    if publication_page:
        return
    lines.extend(page_lines)
    occurrences.update(set(re.sub(r"\s+", "", x["text"]) for x in page_lines))


def _heading_candidates(lines, font_weights, occurrences, page_count, trust_typography=True):
    if not font_weights:
        return []
    body_size = font_weights.most_common(1)[0][0]
    candidates, used = [], set()
    for line in lines:
        text = line["text"]
        key = re.sub(r"\s+", "", text)
        if _JUNK_HEADING.search(text):
            continue
        if re.fullmatch(r"[\divxlcdmIVXLCDM\s.·—-]+", text):
            continue
        if re.search(r"[.．·…]{3,}\s*\d+\s*$", text):
            continue
        if occurrences[key] >= max(3, math.ceil(page_count * .12)):
            continue
        chapter = bool(_CHAPTER.match(text))
        named_match = _NAMED.match(text)
        large = line["size"] >= body_size * 1.18
        named = bool(named_match) and (named_match.end() == len(text) or
                (trust_typography and (large or line["bold"])) or
                (":" in text[:named_match.end()] and len(text) < 100))
        numbered = bool(_NUMBERED.match(text))
        # Footnote indices resemble section numbers; require body-size type and
        # an actual heading marker or emphasis rather than accepting every short
        # number-led line. A plain body sentence starting 'conclusion' is not a
        # section heading either.
        if trust_typography and line["size"] < body_size * .97:
            continue
        explicit_number = bool(re.match(r"^(?:\d{1,2}(?:\.\d{1,2})*[.、．]|[一二三四五六七八九十]+[、．]|[（(][一二三四五六七八九十\d]+[)）])", text))
        semantic = chapter or named or (numbered and (explicit_number or (trust_typography and (large or line["bold"]))))
        font_heading = trust_typography and large and len(text) <= 95 and not (page_count > 40 and line["page"] <= 4)
        if not (semantic or font_heading):
            continue
        if not trust_typography and (not semantic or key in {re.sub(r"\s+", "", x["title"]) for x in candidates}):
            continue
        if not trust_typography and numbered and not chapter:
            if text.rstrip().endswith(".") or (page_count > 40 and line["page"] <= 4):
                continue
        if not (chapter or named) and re.search(r"[。；;！？!?]", text):
            continue
        if (line["page"], key) in used:
            continue
        used.add((line["page"], key))
        number = re.match(r"^(\d+(?:\.\d+)+)", text)
        level = min(3, number.group(1).count(".") + 1) if number else 1
        if line["size"] < body_size * 1.35 and line["bold"] and not (chapter or named):
            level = max(level, 2)
        level = min(level, candidates[-1]["level"] + 1) if candidates else 1
        candidates.append({"title": text, "page": line["page"], "level": level})
        if len(candidates) >= 250:
            break
    return candidates


def generate_outline(path):
    """Use embedded bookmarks or return visible heading candidates for review.

    This detects typography and heading syntax. It does not invent chapters,
    infer printed page offsets, or claim an uncertain candidate is authoritative.
    """
    with _PDF_LOCK, _open(path) as doc:
        native = _native_outline(doc)
        if native:
            return {"items": native, "source": "embedded"}
        lines = []
        font_weights = Counter()
        occurrences = Counter()
        pages = []
        for pno, page in enumerate(doc):
            textpage = page.get_textpage(flags=fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES)
            _collect_outline_lines(page, pno + 1, lines, font_weights, occurrences, textpage)
            pages.append({"page": pno + 1, "text": page.get_text("text", textpage=textpage, sort=True)})
        if not font_weights:
            return {"items": [], "source": "needs_ocr"}
        candidates = _contents_outline(pages)
        if not candidates:
            candidates = _heading_candidates(lines, font_weights, occurrences, doc.page_count,
                                             trust_typography=not _scan_like(doc))
        return {"items": candidates, "source": "candidate" if candidates else "none"}


def thumbnail(path):
    with _PDF_LOCK, _open(path) as doc:
        page = doc[0]
        scale = min(280 / page.rect.width, 380 / page.rect.height)
        return page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False).tobytes("png")


def ocr_available():
    try:
        from standalone_ocr import is_available
        return bool(is_available())
    except (ImportError, OSError, ValueError):
        return False


def _ocr_lines_to_text(items, image_width):
    """Keep clear two-column / facing-page scans in column reading order."""
    lines = []
    for item in items:
        box = item.get("box", [])
        if not box or not item.get("text", "").strip():
            continue
        xs, ys = [p[0] for p in box], [p[1] for p in box]
        lines.append({"text": item["text"], "x0": min(xs), "x1": max(xs),
                      "y0": min(ys), "y1": max(ys)})
    if not lines:
        return "\n".join(item.get("text", "") for item in items)
    middle = image_width / 2
    left = [x for x in lines if x["x1"] < middle + image_width * .015]
    right = [x for x in lines if x["x0"] > middle - image_width * .015]
    spanning = [x for x in lines if x not in left and x not in right]
    if len(left) >= 5 and len(right) >= 5 and len(spanning) <= max(2, len(lines) * .1):
        # Full-width titles divide the page into independent horizontal bands.
        output = []
        prior = -1
        for full in sorted(spanning, key=lambda x: x["y0"]) + [None]:
            boundary = full["y0"] if full else float("inf")
            for column in (left, right):
                band = [x for x in column if prior <= x["y0"] < boundary]
                output.extend(x["text"] for x in sorted(band, key=lambda x: (x["y0"], x["x0"])))
                if band:
                    output.append("")
            if full:
                output.append(full["text"])
                prior = full["y0"]
        return "\n".join(output).strip()
    return "\n".join(x["text"] for x in sorted(lines, key=lambda x: (x["y0"], x["x0"])))


def ocr_page(path, page):
    with _PDF_LOCK, _open(path) as doc:
        page = int(page)
        if not 1 <= page <= doc.page_count:
            raise ValueError("页码超出文献范围")
        pdf_page = doc[page - 1]
        # Bound the image size for large posters / exceptionally large pages.
        scale = min(2.5, 2000 / max(pdf_page.rect.width, pdf_page.rect.height))
        png = pdf_page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False).tobytes("png")
    with _OCR_LOCK:
        from standalone_ocr import ocr_image
        result = ocr_image(png)
    if not isinstance(result.get("text"), str) or not isinstance(result.get("words"), list):
        raise RuntimeError("本地 OCR 返回了不支持的数据格式")
    return {**result, "page": page, "ocr": True}


_COLORS = {"yellow": (1, .83, .2), "green": (.45, .82, .55),
           "blue": (.38, .68, 1), "pink": (1, .48, .66), "purple": (.72, .55, .95)}


def _color(value):
    if value in _COLORS:
        return _COLORS[value]
    if isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", value):
        return tuple(int(value[i:i + 2], 16) / 255 for i in (1, 3, 5))
    return _COLORS["yellow"]


def _insert_ocr_text_layer(doc, ocr_pages):
    """Add invisible Unicode text only to pages without a useful native layer."""
    font = None
    for record in ocr_pages or []:
        number = int(record.get("page", 0))
        if not 1 <= number <= doc.page_count:
            continue
        page = doc[number - 1]
        # Re-OCR can be useful for the reading panel, but stacking it over an
        # existing selectable layer would duplicate quotes when copied.
        recognized_size = max(len(str(record.get("text") or "")),
                              sum(len(str(w.get("text") or "")) for w in record.get("words") or []))
        if len(page.get_text("text").strip()) >= max(20, recognized_size * .5):
            continue
        words = record.get("words") or []
        if not words:
            continue  # Old text-only OCR has no trustworthy page coordinates.
        if font is None:
            # This Unicode CJK font ships with MuPDF itself; no installed system
            # font or external font service is needed for Chinese copy/search.
            font = fitz.Font("cjk")
        page.insert_font(fontname="OCRUnicode", fontbuffer=font.buffer)
        bounds = page.rect
        for word in words:
            text = str(word.get("text") or "").replace("\x00", "").replace("\n", " ").strip()
            box = word.get("bbox")
            if not text or not isinstance(box, (list, tuple)) or len(box) != 4:
                continue
            try:
                x, y, width, height = (float(c) for c in box)
            except (ValueError, TypeError):
                continue
            if not all(math.isfinite(c) for c in (x, y, width, height)) or width <= 0 or height <= 0:
                continue
            visual = fitz.Rect(x * bounds.width, y * bounds.height,
                               (x + width) * bounds.width, (y + height) * bounds.height) & bounds
            if visual.is_empty:
                continue
            vertical = visual.height > visual.width * 1.7 and len(text) >= 3
            cross_axis = visual.width if vertical else visual.height
            along_axis = visual.height if vertical else visual.width
            glyph_length = max(.01, font.text_length(text, fontsize=1))
            size = min(cross_axis / (font.ascender - font.descender), along_axis / glyph_length)
            if size <= 0:
                continue
            if vertical:
                baseline = fitz.Point(visual.x0 - font.descender * size, visual.y0)
            else:
                baseline = fitz.Point(visual.x0, visual.y0 + font.ascender * size)
            baseline = baseline * page.derotation_matrix
            page.insert_text(baseline, text, fontname="OCRUnicode", fontsize=size,
                             render_mode=3, rotate=(page.rotation + (270 if vertical else 0)) % 360,
                             overlay=True)
    if font is not None:
        # Retain Unicode mappings while avoiding embedding a full CJK font for
        # every export. MuPDF performs the subset without external font tools.
        doc.subset_fonts()


def export_pdf(path, outline, notes, ocr_pages=None):
    """Return a separate PDF with bookmarks, annotations and optional OCR text."""
    with _PDF_LOCK, _open(path) as doc:
        _insert_ocr_text_layer(doc, ocr_pages)
        if outline is not None:
            toc = []
            previous = 0
            for item in outline:
                page = int(item.get("page", 0))
                title = str(item.get("title", "")).strip()
                if not 1 <= page <= doc.page_count or not title:
                    continue
                level = min(max(1, int(item.get("level", 1))), previous + 1)
                toc.append([level, title, page])
                previous = level
            doc.set_toc(toc)
        for note in notes:
            pno = int(note.get("page", 0))
            if not 1 <= pno <= doc.page_count:
                continue
            page = doc[pno - 1]
            bounds = page.rect
            rects = []
            for coordinates in note.get("rects", []) or []:
                if not isinstance(coordinates, (list, tuple)) or len(coordinates) != 4:
                    continue
                try:
                    x, y, width, height = (float(c) for c in coordinates)
                except (TypeError, ValueError):
                    continue
                if not all(math.isfinite(c) for c in (x, y, width, height)) or width <= 0 or height <= 0:
                    continue
                visual = fitz.Rect(x * bounds.width, y * bounds.height,
                                   (x + width) * bounds.width, (y + height) * bounds.height) & bounds
                if visual.is_empty:
                    continue
                # PDF.js displays crop-relative, rotated coordinates. MuPDF's
                # annotation API expects the unrotated crop-relative page.
                rects.append(visual * page.derotation_matrix)
            contents = "\n\n".join(str(note.get(field) or "").strip() for field in ("quote", "note") if note.get(field))
            if rects:
                annot = page.add_highlight_annot(rects)
            else:
                point = fitz.Point(24, 24) * page.derotation_matrix
                annot = page.add_text_annot(point, contents or "书签", icon="Note")
            annot.set_colors(stroke=_color(note.get("color", "yellow")))
            annot.set_info(title="阅读批注", content=contents or "书签")
            annot.update(opacity=.38 if rects else 1)
        return doc.tobytes(garbage=3, deflate=True)
