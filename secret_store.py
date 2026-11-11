"""Protect optional API credentials with the current Windows user's DPAPI."""
import base64
import ctypes
import os
from ctypes import wintypes


class Blob(ctypes.Structure):
    _fields_=[('size',wintypes.DWORD),('data',ctypes.POINTER(ctypes.c_ubyte))]


def _convert(data,protect):
    if os.name!='nt':
        raise ValueError('此系统请通过 READER_TRANSLATION_API_KEY 环境变量提供密钥，不写入明文配置。')
    buffer=ctypes.create_string_buffer(data)
    source=Blob(len(data),ctypes.cast(buffer,ctypes.POINTER(ctypes.c_ubyte)))
    target=Blob()
    if protect:
        ok=ctypes.windll.crypt32.CryptProtectData(ctypes.byref(source),'Yue Reader',None,None,None,1,ctypes.byref(target))
    else:
        ok=ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(source),None,None,None,None,1,ctypes.byref(target))
    if not ok:
        raise ValueError('无法读取本机加密密钥，请重新保存 API Key。')
    try:return ctypes.string_at(target.data,target.size)
    finally:ctypes.windll.kernel32.LocalFree(target.data)


def protect_secret(value):return base64.b64encode(_convert(value.encode('utf-8'),True)).decode('ascii')
def unprotect_secret(value):return _convert(base64.b64decode(value),False).decode('utf-8')
