"""Build a resumable byte-offset catalog of existing minute CSVs (no price copy)."""
from pathlib import Path
import argparse,sqlite3,mmap,re,json,time,hashlib,datetime,os,traceback

BLOCK=re.compile(rb'(?m)^([0-9]{6}\.(?:SZ|SH|BJ)),[^\n]*(?:\n\1,[^\n]*)*')

def atomic(path,value):
    temp=path.with_suffix(path.suffix+'.tmp');temp.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8');temp.replace(path)

def scan_file(item):
    f,relative,size,mtime=item;f=Path(f);day=datetime.datetime.strptime(f.name[:8],'%Y%m%d').strftime('%Y-%m-%d')
    with f.open('rb') as stream,mmap.mmap(stream.fileno(),0,access=mmap.ACCESS_READ) as mm:
        header_end=mm.find(b'\n');assert header_end>=0,'Missing header'
        header=mm[:header_end].rstrip(b'\r').decode('utf-8-sig');assert header.startswith('证券代码,证券名称,交易日期,分钟时间,'),'Unexpected CSV schema'
        rows=[];previous=header_end+1;row_count=0
        for match in BLOCK.finditer(mm):
            assert not mm[previous:match.start()].strip(b'\r\n \t'),'Unindexed records in '+relative
            code,market=match.group(1).decode().split('.');n=mm[match.start():match.end()].count(b'\n')+1
            rows.append((market+code,match.start(),match.end()-match.start(),n));row_count+=n;previous=match.end()
        assert rows and not mm[previous:].strip(b'\r\n \t'),'Unindexed trailing data in '+relative
        stamps=re.compile(b','+day.encode()+rb' ([0-9]{2}:[0-9]{2}:[0-9]{2}),').findall(mm)
        assert len(stamps)==row_count,'Timestamp/date format mismatch in '+relative
        clocks=sorted(set(stamps))
        for clock in clocks:
            value=datetime.datetime.strptime(clock.decode(),'%H:%M:%S');assert value.second==0,'Non-minute timestamp'
    return relative,size,mtime,day,header,rows,row_count,clocks


def parallel_scans(items):
    from concurrent.futures import ProcessPoolExecutor,wait,FIRST_COMPLETED
    iterator=iter(items);pool=ProcessPoolExecutor(max_workers=3);pending={}
    def submit():
        item=next(iterator,None)
        if item is not None:pending[pool.submit(scan_file,item)]=item
    try:
        for _ in range(6):submit()
        while pending:
            ready,_=wait(pending,return_when=FIRST_COMPLETED)
            for future in ready:
                pending.pop(future);yield future.result();submit()
    finally:
        for future in pending:future.cancel()
        pool.shutdown(wait=True,cancel_futures=True)


def build(source,out,reference=None):
    source=source.resolve();out=out.resolve();out.mkdir(parents=True,exist_ok=True)
    files=sorted(f for d in source.iterdir() if d.is_dir() and d.name.isdigit() for f in d.glob('*.csv'))
    assert files,'No minute CSV files';assert len({f.name[:8] for f in files})==len(files),'Multiple files per source day'
    signatures=[(str(f.relative_to(source)),f.stat().st_size,f.stat().st_mtime_ns) for f in files]
    catalog=hashlib.sha256(json.dumps(signatures,ensure_ascii=False).encode()).hexdigest()[:20]
    con=sqlite3.connect(out/'catalog.sqlite');con.execute('PRAGMA journal_mode=WAL');con.execute('PRAGMA synchronous=NORMAL');con.execute('PRAGMA cache_size=-262144')
    con.executescript('''CREATE TABLE IF NOT EXISTS sources(id INTEGER PRIMARY KEY,path TEXT UNIQUE,day TEXT,size INTEGER,mtime_ns INTEGER,header TEXT,rows INTEGER);
    CREATE TABLE IF NOT EXISTS blocks(source_id INTEGER,symbol TEXT,offset INTEGER,length INTEGER,rows INTEGER,PRIMARY KEY(source_id,offset));
    CREATE INDEX IF NOT EXISTS source_day ON sources(day);
    CREATE TABLE IF NOT EXISTS calendar(ts TEXT PRIMARY KEY,day TEXT);''')
    # Source deletions remove only index entries, never any original CSV.
    keep={x[0] for x in signatures}
    with con:
        for sid,relative,day in con.execute('SELECT id,path,day FROM sources').fetchall():
            if relative not in keep:
                con.execute('DELETE FROM blocks WHERE source_id=?',(sid,));con.execute('DELETE FROM sources WHERE id=?',(sid,));con.execute('DELETE FROM calendar WHERE day=?',(day,))
    (out/'IMPORTING').write_text(catalog,encoding='utf-8')
    started=time.time();done=0;read_bytes=0;total=sum(x[1] for x in signatures);current=None
    def progress(status,error=None):
        atomic(out/'build_progress.json',{'status':status,'source':str(source),'catalog_id':catalog,'files_done':done,'files_total':len(files),'bytes_indexed':read_bytes,'bytes_total':total,'current_file':current,'elapsed_seconds':round(time.time()-started),'error':error})
    progress('indexing')
    try:
        pending=[]
        for f,(relative,size,mtime) in zip(files,signatures):
            existing=con.execute('SELECT id,size,mtime_ns FROM sources WHERE path=?',(relative,)).fetchone()
            if existing and existing[1:]==(size,mtime):done+=1;read_bytes+=size
            else:pending.append((str(f),relative,size,mtime))
        progress('indexing')
        for relative,size,mtime,day,header,rows,row_count,clocks in parallel_scans(pending):
            current=relative;existing=con.execute('SELECT id,size,mtime_ns FROM sources WHERE path=?',(relative,)).fetchone()
            with con:
                if existing:
                    sid=existing[0];con.execute('DELETE FROM blocks WHERE source_id=?',(sid,));con.execute('DELETE FROM sources WHERE id=?',(sid,));con.execute('DELETE FROM calendar WHERE day=?',(day,))
                cur=con.execute('INSERT INTO sources(path,day,size,mtime_ns,header,rows) VALUES(?,?,?,?,?,?)',(relative,day,size,mtime,header,row_count));sid=cur.lastrowid
                con.executemany('INSERT INTO blocks(source_id,symbol,offset,length,rows) VALUES(?,?,?,?,?)',[(sid,*r) for r in rows])
                con.executemany('INSERT OR IGNORE INTO calendar(ts,day) VALUES(?,?)',[(day+' '+clock.decode(),day) for clock in clocks])
            done+=1;read_bytes+=size
            if done%10==0:progress('indexing');print('INDEX',done,'/',len(files),'GiB',round(read_bytes/1024**3,2),'date',day,flush=True)
        progress('publishing')
        con.execute('CREATE INDEX IF NOT EXISTS block_symbol ON blocks(symbol,source_id)');con.commit()
        days=[r[0] for r in con.execute('SELECT DISTINCT day FROM calendar ORDER BY day')]
        minutes=[r[0] for r in con.execute('SELECT ts FROM calendar ORDER BY ts')]
        import numpy as np
        minute_array=np.array(minutes,dtype='datetime64[m]');five=((minute_array.astype('int64')+4)//5*5).astype('datetime64[m]');five=np.unique(five)
        cal=out/'calendars';cal.mkdir(exist_ok=True)
        (cal/'day.txt').write_text('\n'.join(days)+'\n',encoding='utf-8');(cal/'1min.txt').write_text('\n'.join(minutes)+'\n',encoding='utf-8');(cal/'5min.txt').write_text('\n'.join(str(t).replace('T',' ')+':00' for t in five)+'\n',encoding='utf-8')
        inst=out/'instruments';inst.mkdir(exist_ok=True)
        instruments=list(con.execute('SELECT b.symbol,MIN(s.day),MAX(s.day) FROM blocks b JOIN sources s ON b.source_id=s.id GROUP BY b.symbol ORDER BY b.symbol'))
        (inst/'all.txt').write_text(''.join(f'{symbol}\t{a} 00:00:00\t{b} 23:59:59\n' for symbol,a,b in instruments),encoding='utf-8')
        aux={}
        if reference and (reference/'instruments/csi300.txt').exists():
            codes={r[0] for r in instruments};lines=[l for l in (reference/'instruments/csi300.txt').read_text().splitlines() if l.split('\t')[0] in codes]
            (inst/'csi300.txt').write_text('\n'.join(lines)+'\n',encoding='utf-8')
            aux={'root':str(reference.resolve()),'daily_instruments':['SH000300'],'membership':'csi300','last_day':(reference/'calendars/day.txt').read_text().splitlines()[-1],'note':'仅沪深300日线指数及历史成分参考沿用原示例来源；没有从该来源替换股票行情，也不伪造分钟指数。'}
        (out/'features').mkdir(exist_ok=True)
        manifest={'status':'ready','catalog_id':catalog,'source_root':str(source),'source_files':len(files),'source_bytes':total,'source_rows':con.execute('SELECT SUM(rows) FROM sources').fetchone()[0],
          'instruments':len(instruments),'first_day':days[0],'last_day':days[-1],'frequencies':['1min','5min','day'],'minute_timestamps':len(minutes),'daily_timestamps':len(days),
          'feature_provider':{'class':'IndexedMinuteFeatureProvider','module_path':'minute_source'},'auxiliary':aux,
          'price_policy':'供应商原始价乘当时复权因子；成交量除该因子；不使用未来因子回填。日线取09:30—11:30及13:00—15:00的源分钟聚合。',
          'quality_policy':'原始CSV不改写；完全相同重复行安全合并，冲突时间戳价格隔离为NaN；零价/无效因子禁止作为成交价格。索引验证记录覆盖与时间，数值质量按访问股票逐年检查并留报告。'}
        atomic(out/'source.json',manifest);con.execute('PRAGMA wal_checkpoint(TRUNCATE)');(out/'IMPORTING').unlink(missing_ok=True);progress('complete')
        print('DONE',json.dumps(manifest,ensure_ascii=False),flush=True)
    except BaseException as error:
        progress('failed',str(error));raise
    finally:con.close()

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--source',type=Path,required=True);parser.add_argument('--out',type=Path,required=True);parser.add_argument('--reference',type=Path);args=parser.parse_args();build(args.source,args.out,args.reference)
