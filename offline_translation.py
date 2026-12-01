"""Run one local llama.cpp process for interactive and document translation."""
from __future__ import annotations

import atexit
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
from functools import lru_cache
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import threading
import time

import requests

import readerconfig


LANGUAGES = {
    'en': 'English', 'zh-CN': 'Simplified Chinese', 'zh-TW': 'Traditional Chinese',
    'it': 'Italian', 'ja': 'Japanese', 'fr': 'French', 'de': 'German',
    'es': 'Spanish',
}
DEFAULT_MODEL = 'Hy-MT2-7B-Q4_K_M.gguf'


class ModelError(RuntimeError):
    pass


def assets():
    if os.environ.get('READER_OFFLINE_ASSETS'):
        return Path(os.environ['READER_OFFLINE_ASSETS'])
    alongside = (Path(sys.executable).parent if getattr(sys, 'frozen', False)
                 else Path(__file__).resolve().parent) / 'offline'
    return alongside if alongside.is_dir() else readerconfig.app_data_root() / 'offline'


def model_path(settings):
    custom = settings.get('local_model_path')
    return Path(custom) if custom else assets() / 'model' / DEFAULT_MODEL


def check_import(value):
    path = Path(value)
    if not path.is_absolute() or str(path).startswith(('\\\\', '//')) or path.suffix.lower() != '.gguf':
        raise ModelError('请选择本机磁盘上的 GGUF 模型文件。')
    try:
        with path.open('rb') as stream:
            if stream.read(4) != b'GGUF':
                raise ModelError('所选文件缺少 GGUF 模型标记。')
    except OSError as exc:
        raise ModelError('无法读取所选模型，请检查文件位置。') from exc
    return str(path.resolve())


def status(settings):
    model = model_path(settings)
    exe = assets() / 'llama' / 'llama-server.exe'
    return {'local_model': model.stem, 'local_model_path': settings.get('local_model_path', ''),
            'local_available': exe.is_file() and model.is_file(),
            'local_status': '已加载' if ENGINE.is_loaded(model) else '按需加载'}


def split_text(text, limit=1250):
    """Keep paragraph and sentence boundaries where possible."""
    while len(text) > limit:
        candidates = [m.end() for m in re.finditer(r'(?:\n+|[.?!。！？；;](?:\s+|(?=[^\x00-\x7f])))', text[:limit])]
        cut = next((n for n in reversed(candidates) if n >= limit // 3), 0)
        if not cut:
            cut = text.rfind(' ', limit // 2, limit) + 1 or limit
        yield text[:cut].strip()
        text = text[cut:].strip()
    if text:
        yield text


def prompt(text, source, target, terms):
    # On short headings the model can translate reference prose as if it were
    # the target. Keep exactly one source passage in each inference request.
    glossary = []
    length = 0
    for original, translation in terms:
        if original.casefold() not in text.casefold():
            continue
        line = f'{original} → {translation}'
        if length + len(line) > 1500:
            break
        glossary.append(line)
        length += len(line) + 1
    prior = 'Use these translations where applicable:\n' + '\n'.join(glossary) + '\n\n' if glossary else ''
    language = LANGUAGES[target]
    direction = '' if source == 'auto' else ' from ' + LANGUAGES[source]
    return prior + f'Translate the following passage{direction} into {language}. Return only its translation.\n\n{text}'


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [(name, ctypes.c_ulonglong) for name in (
        'read', 'write', 'other', 'read_bytes', 'write_bytes', 'other_bytes')]


class BASIC_LIMITS(ctypes.Structure):
    _fields_ = [('per_process', ctypes.c_longlong), ('per_job', ctypes.c_longlong),
                ('flags', wintypes.DWORD), ('min_ws', ctypes.c_size_t),
                ('max_ws', ctypes.c_size_t), ('processes', wintypes.DWORD),
                ('affinity', ctypes.c_size_t), ('priority', wintypes.DWORD),
                ('scheduling', wintypes.DWORD)]


class JOB_LIMITS(ctypes.Structure):
    _fields_ = [('basic', BASIC_LIMITS), ('io', IO_COUNTERS),
                ('process_mem', ctypes.c_size_t), ('job_mem', ctypes.c_size_t),
                ('peak_process', ctypes.c_size_t), ('peak_job', ctypes.c_size_t)]


def job_for_process(process):
    """Close the inference child even when Windows terminates the reader."""
    if os.name != 'nt':
        return None
    kernel = ctypes.windll.kernel32
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    handle = kernel.CreateJobObjectW(None, None)
    if not handle:
        return None
    limits = JOB_LIMITS()
    limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    job = wintypes.HANDLE(handle)
    if (kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
            and kernel.AssignProcessToJobObject(job, wintypes.HANDLE(int(process._handle)))):
        return job
    kernel.CloseHandle(job)
    return None


class LocalModel:
    def __init__(self):
        self.process = self.job = self.loaded = None
        self.url = self.key = ''
        self.condition = threading.Condition()
        self.busy = False
        self.readers_waiting = 0
        self.idle_timer = None

    def is_loaded(self, model):
        process = self.process
        return self.loaded == model and process is not None and process.poll() is None

    @contextmanager
    def slot(self, background):
        with self.condition:
            if not background:
                self.readers_waiting += 1
            try:
                self.condition.wait_for(lambda: not self.busy and (not background or not self.readers_waiting))
                self.busy = True
                if self.idle_timer:
                    self.idle_timer.cancel()
            finally:
                if not background:
                    self.readers_waiting -= 1
        try:
            yield
        finally:
            with self.condition:
                self.busy = False
                self.condition.notify_all()
                self.idle_timer = threading.Timer(600, self.release_if_idle)
                self.idle_timer.daemon = True
                self.idle_timer.start()

    def release_if_idle(self):
        with self.condition:
            if not self.busy:
                self.stop()

    def stop(self):
        process, job = self.process, self.job
        self.process = self.loaded = self.job = None
        if job:
            ctypes.windll.kernel32.CloseHandle(job)
        if process and process.poll() is None:
            try:
                process.kill()
                process.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                pass

    def start(self, model, session):
        if self.is_loaded(model):
            return
        self.stop()
        exe = assets() / 'llama' / 'llama-server.exe'
        if not exe.is_file() or not model.is_file():
            raise ModelError('离线引擎或模型文件未就绪。请在翻译设置中检查本机模型。')
        for layers in ('99', '0'):
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0))
                port = sock.getsockname()[1]
            self.key = secrets.token_urlsafe(32)
            self.url = f'http://127.0.0.1:{port}'
            args = [str(exe), '-m', str(model), '--host', '127.0.0.1', '--port', str(port),
                    '--api-key', self.key, '-c', '8192', '-np', '1', '-ngl', layers,
                    '--no-warmup', '--alias', 'yue-local', '--no-ui', '--offline',
                    '--device', 'Vulkan0' if layers != '0' else 'none']
            try:
                self.process = subprocess.Popen(args, cwd=exe.parent, stdin=subprocess.DEVNULL,
                                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                self.job = job_for_process(self.process)
            except OSError as exc:
                self.stop()
                raise ModelError(f'无法启动本机推理程序（系统错误 {getattr(exc, "winerror", exc.errno)}）。') from exc
            deadline = time.monotonic() + 120
            while self.process.poll() is None and time.monotonic() < deadline:
                try:
                    response = session.get(self.url + '/v1/models', headers=self.headers(),
                                           timeout=1.5, allow_redirects=False)
                    if response.ok and any(m.get('id') == 'yue-local' for m in response.json().get('data', [])):
                        self.loaded = model
                        return
                except (requests.RequestException, ValueError):
                    pass
                time.sleep(.2)
            self.stop()
        raise ModelError('模型未能在本机启动。请确认模型文件完整，并检查可用内存或显存。')

    def headers(self):
        return {'Authorization': 'Bearer ' + self.key}

    def run(self, model, text, source, target, terms, background):
        with self.slot(background), requests.Session() as session:
            session.trust_env = False
            self.start(model, session)
            payload = {'model': 'yue-local', 'messages': [
                {'role': 'user', 'content': prompt(text, source, target, terms)}],
                'temperature': .2, 'top_k': 20, 'top_p': .65, 'repeat_penalty': 1.05,
                'seed': 42, 'max_tokens': 3500, 'stream': False}
            try:
                response = session.post(self.url + '/v1/chat/completions', headers=self.headers(),
                                        json=payload, timeout=(4, 240), allow_redirects=False)
                response.raise_for_status()
                choice = response.json()['choices'][0]
                result = choice['message']['content']
            except (requests.RequestException, KeyError, IndexError, TypeError, ValueError) as exc:
                raise ModelError('本机模型未完成本段翻译，请重试或缩短选文。') from exc
            if choice.get('finish_reason') == 'length':
                raise ModelError('本段译文超过模型输出长度，请缩短选文后重试。')
            if not isinstance(result, str) or not result.strip():
                raise ModelError('本机模型未返回译文，请缩短选文后重试。')
            return result.strip()


ENGINE = LocalModel()
atexit.register(ENGINE.stop)


@lru_cache(maxsize=2)
def chinese_converter(target):
    from opencc import OpenCC
    return OpenCC('s2t.json' if target == 'zh-TW' else 't2s.json')


def translate(settings, text, source, target, terms, background=False):
    if source not in (*LANGUAGES, 'auto') or target not in LANGUAGES:
        raise ModelError('此语言方向不在本机模型的支持范围内。')
    model = model_path(settings)
    paragraphs = []
    for para in re.split(r'\n\s*\n', text):
        if not para.strip():
            continue
        parts = []
        for part in split_text(para.strip()):
            result = ENGINE.run(model, part, source, target, terms, background)
            parts.append(result)
        joiner = '' if target in ('zh-CN', 'zh-TW', 'ja') else ' '
        paragraphs.append(joiner.join(parts))
    result = '\n\n'.join(paragraphs)
    return chinese_converter(target).convert(result) if target in ('zh-CN', 'zh-TW') else result
