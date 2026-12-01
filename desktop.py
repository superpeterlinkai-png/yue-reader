"""Windows desktop entry point; private data is always outside the release bundle."""
from __future__ import annotations

import argparse
import ctypes
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import urllib.request

APP_ID = "local-academic-reader"
TITLE = "阅 · 文献阅读站"
URL = "http://127.0.0.1:8765"
RESOURCE_ROOT = Path(__file__).resolve().parent


def read_status():
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(URL + "/api/status", timeout=2) as response:
            return json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError):
        return None


def port_is_open():
    try:
        with socket.create_connection(("127.0.0.1", 8765), timeout=0.5):
            return True
    except OSError:
        return False


def acquire_single_instance():
    """Return a retained Windows mutex, or None after focusing an existing app."""
    if os.name != "nt":
        return True
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateMutexW.restype = wintypes.HANDLE
    handle = kernel.CreateMutexW(None, False, "Local\\YueReader.Desktop.v1")
    already_running = ctypes.get_last_error() == 183
    if not handle:
        raise OSError("无法创建应用单实例锁。")
    if already_running:
        user = ctypes.WinDLL("user32", use_last_error=True)
        user.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        user.FindWindowW.restype = wintypes.HWND
        # The first process may still be starting its WebView2 window.
        for _ in range(30):
            window = user.FindWindowW(None, TITLE)
            if window:
                user.ShowWindow(window, 9)
                user.SetForegroundWindow(window)
                break
            time.sleep(0.1)
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle(handle)
        return None
    return handle


def release_single_instance(handle):
    if os.name == "nt" and handle:
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle(handle)


def setup_logging(data_dir):
    log_dir = data_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(log_dir / "desktop.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logging.getLogger().setLevel(logging.INFO)
    logging.getLogger().addHandler(handler)
    # Windowed PyInstaller executables have no console streams.
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


class LocalServer:
    def __init__(self, data_dir):
        self.data_dir = data_dir.resolve()
        self.server = None
        self.thread = None
        self.socket_map = {}

    def start(self):
        existing = read_status()
        if existing and existing.get("app_id") == APP_ID:
            existing_data = existing.get("data_dir")
            if not existing_data or Path(existing_data).resolve() != self.data_dir:
                raise RuntimeError("检测到另一位置的旧版阅读站服务。请先关闭旧服务，再打开桌面版。")
            logging.info("Reusing an existing local reader service.")
            return
        if port_is_open():
            raise RuntimeError("本机端口 8765 已被其他程序占用，请关闭该程序后重试。")

        os.environ["READER_DATA_DIR"] = str(self.data_dir)
        os.environ["READER_PORT"] = "8765"
        import app as application
        from waitress import create_server

        self.server = create_server(application.app, host="127.0.0.1", port=8765, threads=6,
                                    map=self.socket_map, max_request_body_size=512 * 1024 * 1024)
        self.thread = threading.Thread(target=self.server.run, name="reader-http", daemon=True)
        self.thread.start()
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            status = read_status()
            if status and status.get("app_id") == APP_ID and status.get("pid") == os.getpid():
                if os.environ.get("READER_NO_SCAN") != "1":
                    threading.Thread(target=application.periodic_scan, name="reader-index", daemon=True).start()
                return
            time.sleep(0.1)
        raise RuntimeError("本地阅读服务未能启动，请查看数据目录 logs/desktop.log。")

    def close(self):
        # A reused browser service belongs to another process; leave it alone.
        if self.server is None:
            return
        try:
            self.server.task_dispatcher.shutdown(timeout=3)
            self.server.close()
            from waitress import wasyncore
            wasyncore.close_all(self.socket_map)
            if self.thread:
                self.thread.join(timeout=2)
        except Exception:
            logging.exception("Could not completely close the owned HTTP service.")
        finally:
            self.server = None


def self_test(output_path=None, check_translation=False):
    """Check the frozen native libraries and resources without opening a window."""
    result = {"ok": False}
    base = Path(output_path).resolve().parent if output_path else None
    if base:
        base.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(prefix="yue-check-", dir=base) as temp:
            os.environ["READER_DATA_DIR"] = str(Path(temp) / "data")
            os.environ["READER_NO_SCAN"] = "1"
            import app as application
            import pymupdf
            import webview
            import waitress
            import standalone_ocr
            from chinese_search import query_variants
            import clr
            clr.AddReference("System.Windows.Forms")
            # Native imports also verify the packaged WebView2 interop DLLs.
            from webview.platforms import edgechromium

            doc = pymupdf.open()
            page = doc.new_page(width=480, height=150)
            page.insert_text((30, 70), "Yue Reader smoke test", fontsize=24)
            assert "Yue Reader" in page.get_text()
            assert page.get_pixmap().width > 0
            ocr_fixture = page.get_pixmap(matrix=pymupdf.Matrix(2, 2), alpha=False).tobytes("png")
            doc.close()
            client = application.app.test_client()
            assert client.get("/api/status").status_code == 200
            home = client.get("/")
            assert home.status_code == 200
            assert all(control in home.data for control in (b'readerFocus', b'resumeReading', b'viewBack'))
            assert client.get("/api/translation-settings").get_json()["provider"] == "local"
            assert client.get("/api/document-translations").get_json()["items"] == []
            assert standalone_ocr.is_available(), "Bundled OCR models are missing"
            ocr_result = standalone_ocr.ocr_image(ocr_fixture)
            assert "Reader" in ocr_result["text"] and ocr_result["words"], "Bundled OCR inference failed"
            assert "經驗" in query_variants("经验"), "OpenCC dictionaries are missing"
            for relative in ["static/app.js", "static/styles.css", "static/reading-position.js",
                             "static/reading-find.js", "static/reading-layout.js", "static/reading-layout.css", "static/vendor/pdf.mjs",
                             "static/vendor/pdf.worker.mjs", "static/vendor/pdf_viewer.css"]:
                assert (RESOURCE_ROOT / relative).is_file(), relative
            result = {"ok": True, "native_pdf": True, "webview2_interop": True, "offline_ocr_models": True,
                      "offline_ocr_inference": True, "opencc_dictionaries": True,
                      "http_routes": True, "bundled_static": True, "private_data_in_bundle": False}
            if check_translation:
                check = client.post("/api/translate", json={
                    "source": "de", "target": "zh-TW", "text": "Der Brief wurde erst 1872 veröffentlicht."})
                details = check.get_json()
                if check.status_code != 200 or "1872" not in details.get("translated", ""):
                    raise RuntimeError(details.get("error") or "离线德译中验证失败")
                result["offline_translation"] = details["translated"]
    except Exception as exc:
        import traceback
        result = {"ok": False, "error": str(exc), "traceback": traceback.format_exc()}
    if output_path:
        Path(output_path).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    elif sys.stdout:
        print(json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 1


def main():
    parser = argparse.ArgumentParser(description="Yue Reader desktop")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--self-test-offline", action="store_true")
    parser.add_argument("--self-test-output")
    args = parser.parse_args()
    if args.self_test or args.self_test_offline:
        return self_test(args.self_test_output, args.self_test_offline)

    mutex = acquire_single_instance()
    if mutex is None:
        return 0
    service = None
    try:
        import readerconfig
        data_dir = readerconfig.data_dir()
        os.environ.setdefault("READER_DATA_DIR", str(data_dir))
        setup_logging(data_dir)
        service = LocalServer(data_dir)
        service.start()

        import webview
        webview.settings["ALLOW_DOWNLOADS"] = True
        webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
        webview.settings["OPEN_DEVTOOLS_IN_DEBUG"] = False
        webview.create_window(TITLE, URL, width=1400, height=900, min_size=(1100, 700),
                              text_select=True, background_color="#f7f8f5")
        webview.start(gui="edgechromium", debug=False, private_mode=False,
                      storage_path=str(readerconfig.app_data_root() / "webview"))
        return 0
    except Exception as exc:
        logging.exception("Desktop startup failed")
        message = str(exc) + "\n\n如提示缺少 WebView2，请安装 Microsoft Edge WebView2 Runtime。"
        if os.name == "nt":
            ctypes.windll.user32.MessageBoxW(None, message, TITLE, 0x10)
        elif sys.stderr:
            print(message, file=sys.stderr)
        return 1
    finally:
        if service:
            service.close()
        release_single_instance(mutex)


if __name__ == "__main__":
    raise SystemExit(main())
