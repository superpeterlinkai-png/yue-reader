"""Fetch the pinned Mozilla PDF.js distribution and verify its npm SHA-512."""
from pathlib import Path, PurePosixPath
import argparse
import base64
import hashlib
import json
import shutil
import tarfile
import urllib.request

VERSION='6.5.438'
URL=f'https://registry.npmjs.org/pdfjs-dist/-/pdfjs-dist-{VERSION}.tgz'
INTEGRITY='sha512-vg8Pw1x+AFKy4AMDvhuWl5cOYV8d698UoEANoFFhc79hqXDnZQqnOXoxw3HG907WHOg1JYOvLhP756boddFxpA=='
ROOT=Path(__file__).resolve().parent
FILES={'package/build/pdf.mjs':'pdf.mjs','package/build/pdf.worker.mjs':'pdf.worker.mjs',
       'package/build/pdf.renderer.mjs':'pdf.renderer.mjs','package/web/pdf_viewer.css':'pdf_viewer.css',
       'package/LICENSE':'LICENSE'}
PREFIXES=('package/cmaps/','package/standard_fonts/','package/wasm/')


def prepare(archive=None):
    destination=ROOT/'static'/'vendor'
    stamp=destination/'.vendor-version.json'
    if archive is None and stamp.is_file():
        try:
            record=json.loads(stamp.read_text(encoding='utf-8'))
            if record.get('integrity')==INTEGRITY and all((destination/p).is_file() for p in record['files']):
                print(f'PDF.js {VERSION} is ready.')
                return
        except (ValueError,KeyError):
            pass
    if archive is None:
        cache=ROOT/'.build-cache'; cache.mkdir(exist_ok=True)
        archive=cache/f'pdfjs-dist-{VERSION}.tgz'
        if not archive.is_file():
            print(f'Downloading Mozilla PDF.js {VERSION} from npm...')
            with urllib.request.urlopen(URL,timeout=90) as response,archive.open('wb') as target:
                shutil.copyfileobj(response,target)
    archive=Path(archive)
    digest=base64.b64encode(hashlib.sha512(archive.read_bytes()).digest()).decode('ascii')
    if 'sha512-'+digest!=INTEGRITY:
        raise RuntimeError('PDF.js integrity check failed. Remove the cached archive and retry.')
    copied=[]
    destination.mkdir(parents=True,exist_ok=True)
    with tarfile.open(archive,'r:gz') as package:
        for member in package.getmembers():
            if not member.isfile(): continue
            name=member.name
            relative=FILES.get(name)
            if relative is None and any(name.startswith(prefix) for prefix in PREFIXES):
                relative=name.removeprefix('package/')
            if relative is None: continue
            safe=PurePosixPath(relative)
            if safe.is_absolute() or '..' in safe.parts: raise RuntimeError('Unsafe archive path')
            target=destination.joinpath(*safe.parts)
            target.parent.mkdir(parents=True,exist_ok=True)
            with package.extractfile(member) as source,target.open('wb') as output:
                shutil.copyfileobj(source,output)
            copied.append(relative)
    missing=set(FILES.values())-set(copied)
    if missing: raise RuntimeError(f'PDF.js archive missing required files: {sorted(missing)}')
    stamp.write_text(json.dumps({'version':VERSION,'integrity':INTEGRITY,'files':copied},indent=2)+'\n',encoding='utf-8')
    print(f'Prepared PDF.js {VERSION}: {len(copied)} files, licenses included.')


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--archive',type=Path,help='Use a previously downloaded, integrity-checked npm archive')
    prepare(parser.parse_args().archive)
