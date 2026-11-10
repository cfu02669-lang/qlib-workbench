"""Ingest the supplied CSMAR/CNRDS workbooks into a source-aware reference layer."""
from argparse import ArgumentParser
from collections import defaultdict
from contextlib import contextmanager
from hashlib import file_digest
from io import BytesIO
from pathlib import Path
import json
import re
import sqlite3
import subprocess
import zipfile

import pyarrow as pa
import pyarrow.parquet as pq
from python_calamine import CalamineWorkbook
from filelock import FileLock

ROOT = Path(__file__).resolve().parents[1]
UPLOAD = ROOT.parents[1] / '上传文件'
OUT = ROOT / 'data' / 'uploaded_reference'
DAYS = re.compile(r'\d{4}-\d{2}-\d{2}')
CSMAR = {
    'index_day': ('185028878','185133137'),
    'index_change': ('103644169','104058169','105100211','182702149','182736124','182900523'),
    'index_weight': ('183523104','183558704','183633037'),
    'index_info': ('144520677',),
    'index_security': ('183716278',),
    'security': ('233546920',),
    'distribution': ('233507526',),
    'capital_change': ('233535982',),
    'factor': ('230731995',),
    'stock_day': ('231033555','231200343'),
    'stock_forward': ('231733243','231906535'),
    'stock_backward': ('232550060','233220863'),
}
CNRDS = {'disclosure': '财务报告披露时间', 'special_treatment': '特殊处理内容',
         'dividend': '分红实施内容', 'security': '公司基本信息', 'listing': '重要日期及费用'}
GROUPS = {
    'reference': ('index_day','index_change','index_weight','index_info','index_security','security',
                  'distribution','capital_change','factor'),
    'csmar': ('stock_day',),
    'cnrds': ('stock_day', 'disclosure','special_treatment','dividend','security','listing'),
    'adjusted': ('stock_forward','stock_backward'),
}


def zip_name(info):
    if info.flag_bits & 2048:
        return info.filename
    try:
        return info.filename.encode('cp437').decode('gb18030')
    except (UnicodeError, LookupError):
        return info.filename


def members(path):
    if path.suffix == '.zip':
        with zipfile.ZipFile(path) as archive:
            return [(zip_name(x), x.file_size, x.CRC) for x in archive.infolist() if not x.is_dir()]
    payload = subprocess.check_output(['tar.exe', '-tf', str(path)])
    try:
        listing = payload.decode('utf-8')
    except UnicodeError:
        listing = payload.decode('gb18030')
    return [(name, None, None) for name in listing.splitlines() if not name.endswith('/')]


def catalogue():
    destination = OUT / 'catalog.sqlite'
    temp = OUT / 'catalog.tmp'
    temp.unlink(missing_ok=True)
    signatures = defaultdict(list)
    files = sorted(p for p in UPLOAD.rglob('*') if p.is_file() and p.suffix.lower() in ('.zip','.7z','.pdf'))
    for path in files:
        with path.open('rb') as file:
            key = file_digest(file, 'sha256').hexdigest()
        signatures[key].append(path)
    canonical = lambda path: ('(1)' in path.stem, len(path.name), str(path))
    with sqlite3.connect(temp) as db:
        db.executescript("""
          CREATE TABLE archives(sha256 TEXT PRIMARY KEY, source TEXT, path TEXT, bytes INTEGER, kind TEXT);
          CREATE TABLE copies(path TEXT PRIMARY KEY, sha256 TEXT REFERENCES archives);
          CREATE TABLE members(sha256 TEXT REFERENCES archives, member TEXT, bytes INTEGER, crc32 INTEGER);
        """)
        for key, copies in signatures.items():
            path = min(copies, key=canonical)
            relative = path.relative_to(UPLOAD)
            db.execute('INSERT INTO archives VALUES(?,?,?,?,?)',
                       (key, relative.parts[0].split()[0], relative.as_posix(), path.stat().st_size, path.suffix))
            db.executemany('INSERT INTO copies VALUES(?,?)', [(p.relative_to(UPLOAD).as_posix(), key) for p in copies])
            if path.suffix != '.pdf':
                db.executemany('INSERT INTO members VALUES(?,?,?,?)', [(key,*item) for item in members(path)])
    db.close()
    temp.replace(destination)
    print('catalog', len(files), 'files', len(signatures), 'unique', flush=True)


def select_archive(source, key):
    directory = UPLOAD / (source + ' Raw')
    if source == 'CNRDS':
        return directory / (CNRDS[key] + '.7z') if key != 'stock_day' else next(directory.glob('CNSP_*ALL.zip'))
    return [min(directory.glob('*' + token + '*.zip'), key=lambda p: len(p.name)) for token in CSMAR[key]]


@contextmanager
def workbooks(path):
    if path.suffix == '.zip':
        with zipfile.ZipFile(path) as archive:
            infos = [x for x in archive.infolist() if x.filename.lower().endswith('.xlsx') and x.file_size]
            def iterate():
                for x in sorted(infos, key=lambda x: x.filename):
                    yield zip_name(x), BytesIO(archive.read(x))
            yield iterate()
    else:
        files = [name for name, *_ in members(path) if name.lower().endswith('.xlsx')]
        yield ((name, BytesIO(subprocess.check_output(['tar.exe','-xOf',str(path),name]))) for name in files)


def cell_text(value):
    if value == '':
        return None
    if hasattr(value,'isoformat'):
        return value.isoformat()[:10]
    if isinstance(value,float) and value.is_integer():
        return str(int(value))
    return str(value)


def workbook_rows(payload, metadata_rows):
    with CalamineWorkbook.from_filelike(payload) as workbook:
        for name in workbook.sheet_names:
            sheet = workbook.get_sheet_by_name(name)
            rows = iter(sheet.iter_rows())
            header = [str(x).strip() for x in next(rows, [])]
            if not header:
                continue
            if len(header) != len(set(header)) or '' in header:
                raise ValueError(f'Invalid columns on {name}: {header}')
            for _ in range(metadata_rows):
                next(rows, None)
            yield name, header, rows


def ingest(source, key):
    paths = select_archive(source, key)
    if isinstance(paths, Path):
        paths = [paths]
    dest = OUT / source.lower() / key
    dest.mkdir(parents=True, exist_ok=True)
    inventory = []
    for path in paths:
        print('reading', source, key, path.name, flush=True)
        with workbooks(path) as books:
            for idx, (member, payload) in enumerate(books):
                target = dest / f'{path.stem[-30:]}_{idx:03}.parquet'
                sidecar = target.with_suffix('.json')
                stat = path.stat()
                signature = [path.name, stat.st_size, stat.st_mtime_ns, member]
                if target.exists() and sidecar.exists():
                    saved = json.loads(sidecar.read_text(encoding='utf-8'))
                    if saved['signature'] == signature:
                        inventory.append(saved)
                        continue
                temp = target.with_suffix('.tmp')
                writer = None
                total = 0
                columns = None
                try:
                    for name, header, rows in workbook_rows(payload, 2 if source == 'CSMAR' else 1):
                        if columns is not None and columns != header:
                            raise ValueError(f'Schema changes inside workbook: {member} / {name}')
                        columns = header
                        schema = pa.schema([(column, pa.string()) for column in header])
                        if writer is None:
                            writer = pq.ParquetWriter(temp, schema, compression='zstd')
                        batch = []
                        for row in rows:
                            if not any(value != '' for value in row):
                                continue
                            batch.append([cell_text(x) for x in row])
                            if len(batch) >= 30000:
                                writer.write_table(pa.Table.from_arrays([pa.array(x, type=pa.string()) for x in zip(*batch)], schema=schema))
                                total += len(batch)
                                batch.clear()
                        if batch:
                            writer.write_table(pa.Table.from_arrays([pa.array(x, type=pa.string()) for x in zip(*batch)], schema=schema))
                            total += len(batch)
                finally:
                    if writer is not None:
                        writer.close()
                if writer is None:
                    raise ValueError(f'Empty workbook: {member}')
                temp.replace(target)
                saved = {'signature': signature, 'path': str(target.relative_to(OUT)), 'rows': total, 'columns': columns}
                write_json(sidecar, saved)
                inventory.append(saved)
                print(source, key, member, total, flush=True)
    write_json(dest / 'manifest.json', inventory)


def write_json(path, data):
    temporary = path.with_suffix('.json.tmp')
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('group', choices=['catalog', *GROUPS])
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    with FileLock(str(OUT / (args.group + '.lock')), timeout=0):
        if args.group == 'catalog':
            catalogue()
        else:
            source = 'CNRDS' if args.group == 'cnrds' else 'CSMAR'
            for key in GROUPS[args.group]:
                ingest(source, key)


if __name__ == '__main__':
    main()


