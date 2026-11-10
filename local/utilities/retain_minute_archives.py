"""Ensure every unpacked minute file is represented in a retained archive."""
from collections import defaultdict
from pathlib import Path
from hashlib import sha256
import json
import time, stat as stat_constants
import zipfile

ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT.parents[1]
MINUTES = WORKSPACE / '历史数据/A股分钟行情'
OUT = ROOT / 'audits/minute_retirement_20261107'


def write_json(path, data):
    temp=path.with_suffix('.tmp')
    temp.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    temp.replace(path)


def main():
    OUT.mkdir(parents=True,exist_ok=True)
    all_checks={}
    retained=[]
    for freq in ('1min','5min'):
        base=(MINUTES/freq).resolve()
        if base.parent != MINUTES.resolve():
            raise ValueError('Invalid source root')
        coverage=defaultdict(set)
        for path in sorted(base.glob('*.zip')):
            before=path.stat()
            with zipfile.ZipFile(path) as archive:
                for info in archive.infolist():
                    if not info.is_dir():
                        coverage[(Path(info.filename).name,info.file_size)].add(path.name)
            retained.append({'path':str(path),'size':before.st_size,'mtime_ns':before.st_mtime_ns})
        pending=defaultdict(list)
        checks=[]
        for folder in sorted(base.iterdir()):
            if not folder.is_dir() or not folder.name.isdigit():
                continue
            if (folder.lstat().st_file_attributes & stat_constants.FILE_ATTRIBUTE_REPARSE_POINT) != 0:
                raise ValueError('Unexpected linked source directory')
            for path in sorted(folder.rglob('*')):
                if path.is_file():
                    size=path.stat().st_size
                    existing=coverage.get((path.name,size))
                    if existing:
                        checks.append((str(path.relative_to(base)),size,sorted(existing)))
                    else:
                        pending[folder.name].append(path)
        for year, files in pending.items():
            destination=base/f'{year}_{freq}_retained_20261107.zip'
            temp=destination.with_suffix('.zip.tmp')
            if destination.exists():
                raise ValueError(f'Unexpected pre-existing archive: {destination}')
            print('ARCHIVING',freq,year,len(files),round(sum(p.stat().st_size for p in files)/1e9,2),'GB',flush=True)
            with zipfile.ZipFile(temp,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=1,allowZip64=True) as archive:
                for i,path in enumerate(files,1):
                    before=path.stat()
                    name=path.relative_to(base).as_posix()
                    archive.write(path,name)
                    after=path.stat()
                    if (before.st_size,before.st_mtime_ns)!=(after.st_size,after.st_mtime_ns):
                        raise ValueError(f'File changed during compression: {path}')
                    checks.append((name,before.st_size,[destination.name]))
                    if i%20==0:
                        print('ARCHIVED',freq,year,i,'/',len(files),flush=True)
            print('VERIFYING',freq,year,flush=True)
            with zipfile.ZipFile(temp) as archive:
                if archive.testzip() is not None:
                    raise ValueError('Archive CRC verification failed')
                if len(archive.infolist())!=len(files):
                    raise ValueError('Archive coverage differs')
            temp.replace(destination)
            stat=destination.stat()
            retained.append({'path':str(destination),'size':stat.st_size,'mtime_ns':stat.st_mtime_ns,'new_archive_crc_verified':True})
        write_json(OUT/(freq+'_archive_coverage.json'),checks)
        all_checks[freq]={'unpacked_files':len(checks),'unpacked_bytes':sum(c[1] for c in checks),'new_archives':len(pending)}
    write_json(OUT/'archive_inventory.json',{'coverage':all_checks,'retained':retained})
    print('ARCHIVE_COVERAGE_READY',all_checks,flush=True)


if __name__=='__main__':
    main()



