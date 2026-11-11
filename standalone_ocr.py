"""In-process, CPU-only OCR with RapidOCR's bundled PP-OCRv6 models.

No external service, executable, model download, or image upload is used at
runtime. Explicit model paths bypass RapidOCR's automatic download route.
"""
from __future__ import annotations

import hashlib
import importlib.util
import math
import os
from pathlib import Path
import re
import threading

MODEL_FILES = {
    "det": ("PP-OCRv6_det_small.onnx", "090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f"),
    "rec": ("PP-OCRv6_rec_small.onnx", "6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884"),
    "cls": ("ch_ppocr_mobile_v2.0_cls_mobile.onnx", "e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c"),
}
ENGINE_NAME = "RapidOCR PP-OCRv6 · 本地 CPU"
_ENGINE = None
_ENGINE_LOCK = threading.RLock()


def model_paths():
    spec = importlib.util.find_spec("rapidocr")
    if spec is None or not spec.origin:
        raise RuntimeError("内置 OCR 运行库尚未安装，请修复软件安装。")
    base = Path(os.environ.get("READER_OCR_MODEL_DIR") or (Path(spec.origin).parent / "models"))
    paths = {name: base / info[0] for name, info in MODEL_FILES.items()}
    for path in paths.values():
        if not path.is_file() or path.stat().st_size < 1024:
            raise RuntimeError("内置 OCR 模型缺失，请修复软件安装。识别时不会联网下载模型。")
    return paths


def is_available():
    try:
        if any(importlib.util.find_spec(name) is None for name in ("rapidocr", "onnxruntime", "cv2")):
            return False
        model_paths()
        return True
    except (ImportError, OSError, RuntimeError, ValueError):
        return False


def _engine():
    global _ENGINE
    if _ENGINE is not None:
        return _ENGINE
    with _ENGINE_LOCK:
        if _ENGINE is not None:
            return _ENGINE
        paths = model_paths()
        for name, path in paths.items():
            if hashlib.sha256(path.read_bytes()).hexdigest() != MODEL_FILES[name][1]:
                raise RuntimeError("内置 OCR 模型校验失败，请修复软件安装。")
        from rapidocr import RapidOCR
        threads = min(4, os.cpu_count() or 1)
        _ENGINE = RapidOCR(params={
            "Global.log_level": "error",
            "Global.text_score": 0.45,
            "Global.max_side_len": 2600,
            "Global.return_word_box": False,
            "Det.model_path": str(paths["det"]),
            "Rec.model_path": str(paths["rec"]),
            "Cls.model_path": str(paths["cls"]),
            "Det.limit_side_len": 2000,
            "Det.limit_type": "max",
            "EngineConfig.onnxruntime.intra_op_num_threads": threads,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
            "EngineConfig.onnxruntime.use_cuda": False,
            "EngineConfig.onnxruntime.use_dml": False,
            "EngineConfig.onnxruntime.use_cann": False,
            "EngineConfig.onnxruntime.use_coreml": False,
        })
        return _ENGINE


def _reading_order(lines):
    """Keep facing-page / clear two-column scans in left-then-right order."""
    if not lines:
        return []
    left = [line for line in lines if line["bbox"][0] + line["bbox"][2] < 0.515]
    left_ids = {id(line) for line in left}
    right = [line for line in lines if id(line) not in left_ids and line["bbox"][0] > 0.485]
    right_ids = {id(line) for line in right}
    spanning = [line for line in lines if id(line) not in left_ids | right_ids]
    key = lambda line: (line["bbox"][1], line["bbox"][0])
    number_column = right and sum(bool(re.fullmatch(r"[0-9ivxlcdmIVXLCDM]+", line["text"])) for line in right) >= len(right) * .8
    if len(left) < 5 or len(right) < 5 or number_column or len(spanning) > max(2, len(lines) * 0.1):
        return sorted(lines, key=key)
    result = []
    prior = -1.0
    for full_width in sorted(spanning, key=key) + [None]:
        boundary = full_width["bbox"][1] if full_width else float("inf")
        for column in (left, right):
            result.extend(sorted((line for line in column if prior <= line["bbox"][1] < boundary), key=key))
        if full_width:
            result.append(full_width)
            prior = full_width["bbox"][1]
    return result


def normalize_result(boxes, texts, scores, width, height):
    """Convert line quadrilaterals to normalized rectangles and reading order."""
    if width <= 0 or height <= 0:
        raise ValueError("OCR 图像尺寸无效")
    if boxes is None or texts is None or scores is None:
        return {"text": "", "words": [], "width": width, "height": height, "engine": ENGINE_NAME}
    lines = []
    for box, text, confidence in zip(boxes, texts, scores):
        text = str(text).strip()
        if not text:
            continue
        try:
            xs, ys = [float(point[0]) for point in box], [float(point[1]) for point in box]
            score = float(confidence)
            if not xs or not all(math.isfinite(x) for x in xs + ys + [score]):
                continue
            x0, x1 = max(0.0, min(xs) / width), min(1.0, max(xs) / width)
            y0, y1 = max(0.0, min(ys) / height), min(1.0, max(ys) / height)
            if x1 <= x0 or y1 <= y0:
                continue
        except (ValueError, TypeError, IndexError):
            continue
        lines.append({"text": text, "bbox": [x0, y0, x1 - x0, y1 - y0],
                      "confidence": max(0.0, min(1.0, score))})
    ordered = _reading_order(lines)
    return {"text": "\n".join(line["text"] for line in ordered), "words": ordered,
            "width": int(width), "height": int(height), "engine": ENGINE_NAME}


def _recover_contents_numbers(image, result, engine):
    """Read real right-column glyphs missed by detection on a contents page.

    This never infers a missing page number from a heading or sequence. It
    crops visible, character-height components and accepts only high-confidence
    numeric/Roman recognition. Recognition runs directly, without mutating the
    full-page engine's detection/classification flags.
    """
    words = result["words"]
    header = lambda text: re.fullmatch(r"(?:TABLEOF)?CONTENTS?|目[录錄次]", re.sub(r"[\s:：]+", "", text).upper())
    if not any(header(word["text"]) for word in words[:20]):
        return result
    import cv2
    from rapidocr.ch_ppocr_rec import TextRecInput
    height, width = image.shape[:2]
    crops, candidates = [], []
    for line in words[:150]:
        if header(line["text"]) or len(line["text"]) < 3 or re.fullmatch(r"[0-9ivxlcdmIVXLCDM]+", line["text"]):
            continue
        x, y, w, h = line["bbox"]
        line_height = max(8, h * height)
        left = int(max((x+w)*width + line_height*.5, width*.55))
        right = int(width*.98)
        top = max(0, int(y*height - line_height*.35))
        bottom = min(height, int((y+h)*height + line_height*.35))
        if right-left < line_height or bottom <= top:
            continue
        gray = cv2.cvtColor(image[top:bottom, left:right], cv2.COLOR_BGR2GRAY)
        _, ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
        _, _, stats, _ = cv2.connectedComponentsWithStats(ink, 8)
        chars = []
        for sx, sy, sw, sh, area in stats[1:]:
            if .45*line_height <= sh <= 1.7*line_height and 1 <= sw <= 1.5*line_height and area >= max(3, line_height**2*.02):
                chars.append((int(sx)+left, int(sy)+top, int(sw), int(sh)))
        if not chars:
            continue
        groups = []
        for char in sorted(chars):
            if not groups or char[0] - max(c[0]+c[2] for c in groups[-1]) > line_height:
                groups.append([char])
            else:
                groups[-1].append(char)
        group = groups[-1]
        gx0, gy0 = min(c[0] for c in group), min(c[1] for c in group)
        gx1, gy1 = max(c[0]+c[2] for c in group), max(c[1]+c[3] for c in group)
        if gx1-gx0 > min(width*.18, line_height*7):
            continue
        center_x, center_y = (gx0+gx1)/2/width, (gy0+gy1)/2/height
        if any(abs(center_x-(b[0]+b[2]/2)) < .005 and abs(center_y-(b[1]+b[3]/2)) < .005 for b in candidates):
            continue
        if any(b[0]-.003 <= center_x <= b[0]+b[2]+.003 and b[1]-.003 <= center_y <= b[1]+b[3]+.003
               for b in (word["bbox"] for word in words)):
            continue
        pad = max(4, int(line_height*.35))
        crops.append(image[max(0,gy0-pad):min(height,gy1+pad), max(0,gx0-pad):min(width,gx1+pad)])
        candidates.append([gx0/width, gy0/height, (gx1-gx0)/width, (gy1-gy0)/height])
    if not crops:
        return result
    recognition = engine._load_rec_model()(TextRecInput(img=crops, return_word_box=False))
    texts = getattr(recognition, "txts", None)
    scores = getattr(recognition, "scores", None)
    if texts is None or scores is None:
        return result
    for text, confidence, bbox in zip(texts, scores, candidates):
        text = str(text).strip()
        if float(confidence) >= .90 and re.fullmatch(r"(?:[0-9]{1,6}|[ivxlcdmIVXLCDM]{1,8})", text):
            words.append({"text": text, "bbox": bbox, "confidence": float(confidence)})
    result["words"] = _reading_order(words)
    result["text"] = "\n".join(word["text"] for word in result["words"])
    return result


def ocr_image(png_bytes):
    """Recognize encoded local image bytes; network URLs and paths are rejected."""
    if not isinstance(png_bytes, (bytes, bytearray)) or not png_bytes:
        raise ValueError("OCR 需要非空的本地图像数据")
    if len(png_bytes) > 50 * 1024 * 1024:
        raise ValueError("本页图像过大，请降低识别分辨率")
    import cv2
    import numpy as np
    encoded = np.frombuffer(png_bytes, dtype=np.uint8)
    image = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("无法读取本页图像")
    height, width = image.shape[:2]
    if width * height > 30_000_000:
        raise ValueError("本页图像尺寸过大，请降低识别分辨率")
    with _ENGINE_LOCK:
        engine = _engine()
        raw = engine(image)
        result = normalize_result(getattr(raw, "boxes", None), getattr(raw, "txts", None),
                                  getattr(raw, "scores", None), width, height)
        return _recover_contents_numbers(image, result, engine)
