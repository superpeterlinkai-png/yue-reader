# Third-party notices

YueReader is licensed under GNU AGPL-3.0. Dependencies retain their own notices and licenses. This file describes principal components; binary distributions must also retain the package license files collected by the Windows build.

| Component | Version | License / source |
| --- | --- | --- |
| PyMuPDF / MuPDF | 2.1 | GNU AGPL-3.0 or a separately obtained commercial license; [official licensing](https://pymupdf.readthedocs.io/en/latest/about.html#license-and-copyright), [source](https://github.com/pymupdf/PyMuPDF) |
| Mozilla PDF.js | 6.5.438 | Apache-2.0; [source](https://github.com/mozilla/pdf.js), [npm distribution](https://www.npmjs.com/package/pdfjs-dist/v/6.5.438) |
| Flask | 3.1.3 | BSD-3-Clause; [source](https://github.com/pallets/flask) |
| requests | 2.34.2 | Apache-2.0; [source](https://github.com/psf/requests) |
| OpenCC | 1.4.2 | Apache-2.0; offline dictionaries and Simplified/Traditional query conversion; [official source](https://github.com/BYVoid/OpenCC) |
| RapidOCR | 3.10.0 | Apache-2.0; [source and license](https://github.com/RapidAI/RapidOCR) |
| Bundled PP-OCRv6 detection / recognition and legacy text-angle models | Pinned by SHA-256 in `standalone_ocr.py` | Apache-2.0; copyright Baidu / PaddleOCR rights holders; [upstream](https://github.com/PaddlePaddle/PaddleOCR) |
| ONNX Runtime | 1.31.1 | MIT; [license](https://github.com/microsoft/onnxruntime/blob/main/LICENSE) |
| opencv-python-headless / OpenCV | 5.0.0.93 | OpenCV Apache-2.0; Python packaging scripts MIT, with bundled third-party notices; [packaging license](https://github.com/opencv/opencv-python/blob/master/LICENSE.txt) |
| pywebview | 6.2.1 | BSD-3-Clause; [source](https://github.com/r0x0r/pywebview) |
| Waitress | 3.0.2 | ZPL-2.1; [source](https://github.com/Pylons/waitress) |
| PyInstaller (build tool / bootloader) | 6.22.3 | GPL-2.0-or-later with the PyInstaller distribution exception; [license](https://github.com/pyinstaller/pyinstaller/blob/develop/COPYING.txt) |

`prepare_vendor.py` downloads the official PDF.js npm tarball and verifies its fixed SHA-512. It preserves the main `LICENSE` and all bundled notices under `cmaps`, `standard_fonts`, and `wasm`, including the Adobe character maps, Foxit/Liberation fonts, OpenJPEG, JBIG2, QCMS, and QuickJS notices. These generated assets and their notices are included in desktop builds.

The full AGPL-3.0 text in `LICENSE` is copied verbatim from the [official PyMuPDF repository](https://github.com/pymupdf/PyMuPDF/blob/main/COPYING). The original project code is distributed under AGPL-3.0; no commercial PyMuPDF license is implied.

The bundled OCR models are `PP-OCRv6_det_small.onnx`, `PP-OCRv6_rec_small.onnx`, and `ch_ppocr_mobile_v2.0_cls_mobile.onnx`. RapidOCR's wheel includes `licenses/LICENSE` and `licenses/MODEL_LICENSES.md`; keep both in distributions. The model notice records the upstream PaddleOCR provenance, separate model ownership, and the exact model hashes, which are also checked by `standalone_ocr.py`. Preserve `onnxruntime/LICENSE` and `onnxruntime/ThirdPartyNotices.txt`, as well as `cv2/LICENSE.txt` and `cv2/LICENSE-3RD-PARTY.txt`.

Microsoft Edge WebView2 Runtime is a separate system component and is not licensed by YueReader. MyMemory and user-configured translation APIs are external services, accessed only for explicitly requested selections; their service terms and limits apply. Reading, OCR, annotation, and PDF processing run locally without external OCR executables or plugins.
