"""Extract yearly 1min archives without changing source archives or existing data."""
from pathlib import Path,PurePosixPath
import concurrent.futures,json,zipfile,zlib,shutil,threading,time
BASE=Path(r'F:\量化git项目\历史数据\A股分钟行情\1min').resolve()
LOCK=threading.Lock();PROGRESS={};START=time.time()

def progress(year,done,total,status):
    with LOCK:
        PROGRESS[year]={'done':done,'total':total,'status':status}
        f=BASE/'解压进度.json';temp=f.with_suffix('.json.tmp')
        temp.write_text(json.dumps({'elapsed_seconds':int(time.time()-START),'years':PROGRESS},ensure_ascii=False,indent=2),encoding='utf-8');temp.replace(f)
        print(year,done,'/',total,status,flush=True)

def extract(archive):
    year=archive.name[:4];dest=(BASE/year).resolve()
    assert dest.is_relative_to(BASE) and not dest.is_symlink()
    dest.mkdir(exist_ok=True)
    entries=[];total_bytes=0
    with zipfile.ZipFile(archive) as z:
        infos=[i for i in z.infolist() if not i.is_dir()];names=set()
        for i in infos:
            name=PurePosixPath(i.filename).name
            assert name.startswith(year) and name.lower().endswith('.csv') and name not in names,repr(i.filename)
            names.add(name)
        progress(year,0,len(infos),'extracting')
        for n,i in enumerate(infos,1):
            name=PurePosixPath(i.filename).name;target=dest/name
            assert target.resolve().is_relative_to(dest) and not target.is_symlink()
            crc=0
            if target.exists():
                with target.open('rb') as src:
                    for block in iter(lambda:src.read(4*1024*1024),b''):crc=zlib.crc32(block,crc)
                assert target.stat().st_size==i.file_size and crc==i.CRC,'Existing file differs: '+str(target)
            else:
                temp=target.with_name(target.name+'.extracting')
                assert temp.resolve().is_relative_to(dest) and not temp.is_symlink()
                if temp.exists():temp.unlink() # only our incomplete temporary file
                with z.open(i) as src,temp.open('xb') as out:
                    for block in iter(lambda:src.read(4*1024*1024),b''):
                        out.write(block);crc=zlib.crc32(block,crc)
                assert temp.stat().st_size==i.file_size and crc==i.CRC,'CRC mismatch: '+name
                temp.rename(target)
            entries.append({'name':name,'bytes':i.file_size,'crc32':format(i.CRC,'08x')});total_bytes+=i.file_size
            if n%25==0:progress(year,n,len(infos),'extracting')
        progress(year,len(infos),len(infos),'CRC verified')
    return {'year':year,'archive':archive.name,'files':len(entries),'bytes':total_bytes,'status':'CRC verified','entries':entries}

if __name__=='__main__':
    archives=sorted(BASE.glob('*.zip'));assert len(archives)==17
    size=0
    for f in archives:
        with zipfile.ZipFile(f) as z:size+=sum(i.file_size for i in z.infolist() if not i.is_dir())
    assert shutil.disk_usage(BASE).free>size*1.05,'Insufficient free space'
    summaries=[];print('START',len(archives),'archives',round(size/1024**3,2),'GiB',flush=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        futures={pool.submit(extract,f):f for f in archives}
        for future in concurrent.futures.as_completed(futures):
            summaries.append(future.result());f=BASE/'解压校验清单.json';temp=f.with_suffix('.json.tmp');temp.write_text(json.dumps(sorted(summaries,key=lambda x:x['year']),ensure_ascii=False,indent=2),encoding='utf-8');temp.replace(f)
    for row in summaries:
        files=list((BASE/row['year']).glob('*.csv'))
        assert len(files)==row['files'] and sum(f.stat().st_size for f in files)==row['bytes']
    assert not list(BASE.rglob('*.extracting')),'Incomplete temporary files remain'
    print('DONE',sum(x['files'] for x in summaries),'files',sum(x['bytes'] for x in summaries),'bytes',int(time.time()-START),'seconds',flush=True)
