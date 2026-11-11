"""Conservative PDF metadata cleanup shared by ingestion and migrations.

Titles are never decoded speculatively: recognizable generator placeholders or
encoding damage fall back to the existing filename. User-edited records must be
excluded by callers before applying this cleanup.
"""
from pathlib import Path
import re
import unicodedata


GENERIC_AUTHORS = {
    'owner','administrator','administrateur','admin','user','username',
    'microsoft','microsoft office','microsoft word','acrobat','adobe acrobat',
    'adobe','unknown','none','n/a','default','pc','windows user',
    '用户','使用者','管理员','管理員','作者','someauthor','cnki',
    'www.cqvip.com','cqvip.com','www.cnki.net','cnki.net',
    'ssreader',
}


def _encoding_damage(text):
    compact=''.join(text.split())
    if len(compact)<6:
        return False
    # Repeated UTF-8 bytes misread as Latin-1, e.g. phÃ©nomÃ©nologie.
    if len(re.findall(r'[ÃÂ][\u0080-\u00bf]',text))>=2:
        return True
    latin1=[ch for ch in compact if '\u0080'<=ch<='\u00ff']
    symbols=[ch for ch in latin1 if unicodedata.category(ch)[0] in {'S','P','N'}]
    # GB-family mojibake such as ÃÀÑ§ £¨µÚÒ»¾í£© has a dense mixture of
    # accented Latin letters, currency signs, fractions and punctuation.
    return len(latin1)>=6 and len(latin1)/len(compact)>=0.35 and len(symbols)>=3


def clean_title(title, filename):
    title=str(title or '').strip()
    fallback=Path(str(filename)).stem or '未命名文献'
    bad=(
        not title or len(title)>400
        or title.casefold() in {'a','标题','標題','sometitle','ssreader','ssreader print.','ssreader print','untitled','document','none','null','未命名图书','未命名圖書'}
        or re.search(r'^(?:Microsoft (?:Word|PowerPoint)|FIT Document|Adobe Acrobat|模拟扫描文档|掃描文檔|扫描文档)',title,re.I)
        or re.search(r'[A-Z]:[\\/]',title,re.I)
        or re.search(r'\.(?:docx?|pptx?|rtf|fit|indd|pm)\s*$',title,re.I)
        or re.fullmatch(r'[\d_ .-]+(?:\.pdf)?',title,re.I)
        or re.fullmatch(r'<[0-9a-f]{8,}>',title,re.I)
        or _encoding_damage(title)
    )
    return fallback if bad else title


def clean_author(author):
    author=str(author or '').strip()
    return '' if author.casefold() in GENERIC_AUTHORS or _encoding_damage(author) else author
