"""Read paragraph positions and insert translations in a copy of a Word package."""
from collections import defaultdict
from datetime import datetime, timezone
import re
import shutil
import zipfile
from xml.dom import Node, minidom
from xml.sax.saxutils import escape


W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
PKG = "http://schemas.openxmlformats.org/package/2006/relationships"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
CT = "http://schemas.openxmlformats.org/package/2006/content-types"
CORE = "http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
DC = "http://purl.org/dc/elements/1.1/"
DCT = "http://purl.org/dc/terms/"
XML = "http://www.w3.org/XML/1998/namespace"
WORD_NAMESPACES = {W, "http://purl.oclc.org/ooxml/wordprocessingml/main"}
PART = re.compile(r"word/(document|endnotes|footnotes|header\d+|footer\d+)\.xml$")


def iso_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def xml_doc(data):
    if b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
        raise ValueError("不支援含 DTD 的 Word 文件。")
    return minidom.parseString(data)


def parts(path):
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        if len(entries) > 12000 or sum(entry.file_size for entry in entries) > 1024**3:
            raise ValueError("Word 文件展開後太大，請拆成較短的文件。")
        if any(e.file_size > 32 * 1024**2 for e in entries if PART.fullmatch(e.filename)):
            raise ValueError("Word 文字內容太大，請拆成較短的文件。")
        names = archive.namelist()
        if len(set(names)) != len(names) or "word/document.xml" not in names:
            raise ValueError("無法辨識這份 DOCX 的正文。")
        if any(n.lower().startswith("_xmlsignatures/") for n in names):
            raise ValueError("這份 Word 已加數碼簽署，請另存一份未簽署的副本後翻譯。")
        if any(e.flag_bits & 1 for e in entries):
            raise ValueError("請先解除文件密碼，再匯入副本。")
        return ["word/document.xml"] + [n for n in names if PART.fullmatch(n) and n != "word/document.xml"]


def ancestors(element):
    node = element.parentNode
    while node and node.nodeType == Node.ELEMENT_NODE:
        yield node
        node = node.parentNode


def paragraph_text(para):
    ns = para.namespaceURI
    pieces = []

    def walk(node):
        for item in node.childNodes:
            if item.nodeType != Node.ELEMENT_NODE:
                continue
            name = item.localName if item.namespaceURI == ns else ""
            if name in {"p", "del", "moveFrom", "pPr", "rPr"}:
                continue
            if name == "t":
                pieces.extend(child.data for child in item.childNodes if child.nodeType == Node.TEXT_NODE)
            elif name in {"br", "cr", "tab"}:
                pieces.append("\t" if name == "tab" else "\n")
            else:
                walk(item)
    walk(para)
    return "".join(pieces).strip()


def paragraph_info(dom, part):
    ns = dom.documentElement.namespaceURI
    if ns not in WORD_NAMESPACES:
        raise ValueError("無法辨識 Word 文件的文字格式。")
    tables = {node: i for i, node in enumerate(dom.getElementsByTagNameNS(ns, "tbl"), 1)}
    for index, p in enumerate(dom.getElementsByTagNameNS(ns, "p"), 1):
        parents = [n for n in ancestors(p) if n.namespaceURI == ns]
        if any(n.localName in {"del", "moveFrom"} for n in parents):
            continue
        text = paragraph_text(p)
        if not text:
            continue
        parents_by_name = {}
        for node in parents:
            parents_by_name.setdefault(node.localName, node)
        note = next((p for p in parents if p.localName in {"footnote", "endnote"}), None)
        if note is not None:
            if note.getAttributeNS(ns, "type") in {"separator", "continuationSeparator", "continuationNotice"}:
                continue
            place = ("腳註" if note.localName == "footnote" else "尾註") + " ID " + note.getAttributeNS(ns, "id")
        elif "tbl" in parents_by_name and "tr" in parents_by_name and "tc" in parents_by_name:
            row, cell = parents_by_name["tr"], parents_by_name["tc"]
            def ordinal(n):
                return 1 + sum(1 for c in n.parentNode.childNodes[:list(n.parentNode.childNodes).index(n)]
                               if c.nodeType == Node.ELEMENT_NODE and c.namespaceURI == ns and c.localName == n.localName)
            place = f"表 {tables[parents_by_name['tbl']]} · 第 {ordinal(row)} 行第 {ordinal(cell)} 格"
        elif "header" in part or "footer" in part:
            place = "頁首" if "header" in part else "頁尾"
        else:
            style = next(iter(p.getElementsByTagNameNS(ns, "pStyle")), None)
            style_name = style.getAttributeNS(ns, "val") if style else ""
            place = "標題" if re.search("heading|title|标题|標題", style_name, re.I) else "正文"
        yield index, p, text, f"{place} · 段 {index}"


def read_part(path, part):
    with zipfile.ZipFile(path) as archive, xml_doc(archive.read(part)) as dom:
        rows = [(f"{part}#{index}", place, text, "") for index, _, text, place in paragraph_info(dom, part)]
        unsupported = []
        for name, label in [("blip", "圖片"), ("imagedata", "圖片"), ("chart", "圖表"),
                            ("oMath", "公式"), ("altChunk", "嵌入文件"), ("OLEObject", "嵌入物件"),
                            ("del", "刪除修訂"), ("moveFrom", "移動修訂"), ("txbxContent", "文字方塊")]:
            if dom.getElementsByTagNameNS("*", name) and label not in unsupported:
                unsupported.append(label)
        if unsupported:
            rows.append((part + "#0", {"word/document.xml": "正文", "word/footnotes.xml": "腳註",
                         "word/endnotes.xml": "尾註"}.get(part, part), "",
                         "Word 副本保留原有" + "、".join(unsupported) + "。請另行核對其中未翻譯的內容。"))
        return rows


def word_text(value):
    return re.sub(r"[^\x09\x0A\x0D\x20-\uD7FF\uE000-\uFFFD\U00010000-\U0010FFFF]", "", value)


def append_translation(dom, p, text):
    ns, prefix = p.namespaceURI, (p.prefix + ":" if p.prefix else "")
    def element(name):
        return dom.createElementNS(ns, prefix + name)
    translated = element("p")
    props = next((n for n in p.childNodes if n.nodeType == Node.ELEMENT_NODE and n.localName == "pPr"), None)
    if props:
        newprops = element("pPr")
        for n in list(props.childNodes):
            if n.nodeType != Node.ELEMENT_NODE:
                continue
            if n.localName in {"pStyle", "bidi", "spacing", "ind", "jc"}:
                newprops.appendChild(n.cloneNode(True))
            elif n.localName == "sectPr":
                newprops.appendChild(n)
        if newprops.hasChildNodes():
            translated.appendChild(newprops)
    run = element("r")
    translated.appendChild(run)
    for index, line in enumerate(word_text(text).split("\n")):
        if index:
            run.appendChild(element("br"))
        value = element("t")
        value.setAttributeNS(XML, "xml:space", "preserve")
        value.appendChild(dom.createTextNode(line))
        run.appendChild(value)
    p.parentNode.insertBefore(translated, p.nextSibling)


def updated_metadata(data):
    with xml_doc(data) as dom:
        root = dom.documentElement
        modified = next(iter(dom.getElementsByTagNameNS(DCT, "modified")), None)
        if modified is None:
            modified = dom.createElementNS(DCT, "dcterms:modified")
            modified.setAttribute("xmlns:dcterms", DCT)
            modified.setAttribute("xmlns:xsi", "http://www.w3.org/2001/XMLSchema-instance")
            modified.setAttribute("xsi:type", "dcterms:W3CDTF")
            root.appendChild(modified)
        while modified.firstChild:
            modified.removeChild(modified.firstChild)
        modified.appendChild(dom.createTextNode(iso_now()))
        return dom.toxml(encoding="utf-8")


def bilingual_copy(path, segments, output):
    by_part = defaultdict(lambda: defaultdict(list))
    notices = []
    for s in segments:
        if s["status"] == "review":
            notices.append(s["position"] + "　" + s["error"])
            continue
        part, index = s["anchor"].rsplit("#", 1)
        by_part[part][int(index)].append(s["translated"])
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as dest:
        for info in src.infolist():
            with src.open(info) as src_entry:
                if info.filename in by_part or (notices and info.filename == "word/document.xml"):
                    with xml_doc(src_entry.read()) as dom:
                        for idx, p, _, _ in list(paragraph_info(dom, info.filename)):
                            translations = by_part[info.filename].get(idx)
                            if translations:
                                append_translation(dom, p, "\n".join(translations))
                        if notices and info.filename == "word/document.xml":
                            body = dom.getElementsByTagNameNS(dom.documentElement.namespaceURI, "body")[0]
                            ns = body.namespaceURI
                            pref = body.prefix + ":" if body.prefix else ""
                            last_section = next((el for el in body.childNodes if el.localName == "sectPr"), None)
                            for line in ["待核對位置", *notices]:
                                p = dom.createElementNS(ns, pref + "p")
                                r = dom.createElementNS(ns, pref + "r")
                                t = dom.createElementNS(ns, pref + "t")
                                t.appendChild(dom.createTextNode(line))
                                r.appendChild(t)
                                p.appendChild(r)
                                body.insertBefore(p, last_section)
                        dest.writestr(info.filename, dom.toxml(encoding="utf-8"))
                elif info.filename == "docProps/core.xml":
                    dest.writestr(info.filename, updated_metadata(src_entry.read()))
                else:
                    with dest.open(info.filename, "w") as dst_entry:
                        shutil.copyfileobj(src_entry, dst_entry, length=1024 * 1024)


def pdf_to_word(title, segments, output):
    def para(text, style=""):
        properties = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
        lines = "</w:t><w:br/><w:t xml:space=\"preserve\">".join(escape(word_text(text)).split("\n"))
        return f'<w:p>{properties}<w:r><w:t xml:space="preserve">{lines}</w:t></w:r></w:p>'
    body = [para(title, "Title")]
    previous = None
    for s in segments:
        pg = s["anchor"].split("#")[0]
        if pg != previous:
            body.append(para(pg, "Heading1"))
            previous = pg
        if s["original"]:
            body.append(para(s["original"]))
        if s["translated"]:
            body.append(para(s["translated"], "Translation"))
        elif s["status"] == "review":
            body.append(para(s["error"], "Translation"))
    body.append('<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1250" w:right="1350" w:bottom="1250" w:left="1350"/></w:sectPr>')
    main = f'<w:document xmlns:w="{W}"><w:body>{"".join(body)}</w:body></w:document>'
    styles = f'''<w:styles xmlns:w="{W}"><w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="Microsoft JhengHei"/><w:sz w:val="22"/></w:rPr></w:rPrDefault><w:pPrDefault><w:pPr><w:spacing w:after="80" w:line="300" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults>
<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>
<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:basedOn w:val="Normal"/><w:pPr><w:keepNext/></w:pPr><w:rPr><w:b/><w:sz w:val="36"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="Heading 1"/><w:basedOn w:val="Normal"/><w:pPr><w:keepNext/><w:spacing w:before="220"/><w:outlineLvl w:val="0"/></w:pPr><w:rPr><w:b/><w:sz w:val="26"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Translation"><w:name w:val="Translation"/><w:basedOn w:val="Normal"/><w:pPr><w:spacing w:after="160"/><w:ind w:left="180"/></w:pPr><w:rPr><w:color w:val="214C4B"/></w:rPr></w:style></w:styles>'''
    ts = iso_now()
    core = f'<cp:coreProperties xmlns:cp="{CORE}" xmlns:dc="{DC}" xmlns:dcterms="{DCT}" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"><dc:title>{escape(word_text(title))}</dc:title><dcterms:created xsi:type="dcterms:W3CDTF">{ts}</dcterms:created><dcterms:modified xsi:type="dcterms:W3CDTF">{ts}</dcterms:modified></cp:coreProperties>'
    content = f'<Types xmlns="{CT}"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/><Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/><Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/></Types>'
    package_rels = f'<Relationships xmlns="{PKG}"><Relationship Id="rId1" Type="{REL}/officeDocument" Target="word/document.xml"/><Relationship Id="rId2" Type="{PKG}/metadata/core-properties" Target="docProps/core.xml"/></Relationships>'
    word_rels = f'<Relationships xmlns="{PKG}"><Relationship Id="rId1" Type="{REL}/styles" Target="styles.xml"/></Relationships>'
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, value in [("[Content_Types].xml", content), ("_rels/.rels", package_rels), ("word/document.xml", main),
                            ("word/_rels/document.xml.rels", word_rels), ("word/styles.xml", styles), ("docProps/core.xml", core)]:
            archive.writestr(path, value.encode("utf-8"))
