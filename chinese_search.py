"""Offline query expansion; source documents and indexed text stay unchanged."""
from functools import lru_cache
import re
import threading
from opencc import OpenCC

_LOCK=threading.Lock()
_CONVERTERS=None


@lru_cache(maxsize=256)
def query_variants(query):
    query=str(query or '').strip()
    if not query or not re.search(r'[\u3400-\u9fff]',query):
        return (query,)
    global _CONVERTERS
    with _LOCK:
        if _CONVERTERS is None:
            _CONVERTERS=(OpenCC('t2s.json'),OpenCC('s2t.json'))
        simplified=_CONVERTERS[0].convert(query)
        traditional=_CONVERTERS[1].convert(simplified)
    return tuple(dict.fromkeys((query,simplified,traditional)))
