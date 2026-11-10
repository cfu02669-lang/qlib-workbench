"""Safely ingest the specified ten BigQuant exports with their source receipts."""
from pathlib import Path,PurePosixPath
from hashlib import file_digest,sha256
from concurrent.futures import ThreadPoolExecutor
import json,zipfile,collections,datetime
import pyarrow.parquet as pq
ROOT=Path(__file__).resolve().parents[1]
SOURCE=ROOT.parents[1]/'stock等10项文件'
OUT=ROOT/'data/bigquant_reference'
def dump(path,value):
 path.parent.mkdir(parents=True,exist_ok=True);temp=path.with_suffix(path.suffix+'.tmp');temp.write_text(json.dumps(value,ensure_ascii=False,indent=2,default=str),encoding='utf-8');temp.replace(path)
def digest(p):
 with p.open('rb') as f:return file_digest(f,'sha256').hexdigest()
def run_archive(path):
 signature={'path':str(path),'size':path.stat().st_size,'mtime_ns':path.stat().st_mtime_ns,'sha256':digest(path)}
 out=OUT/'archives'/signature['sha256'][:16];out.mkdir(parents=True,exist_ok=True)
 marker=out/'manifest.json'
 if marker.exists():
  result=json.loads(marker.read_text(encoding='utf-8'))
  if result['archive']==signature:return result
 result={'archive':signature,'group':path.stem,'tables':{},'metadata':{},'status':'catalog_only' if path.stem=='factor' else 'verified_materialized'}
 with zipfile.ZipFile(path) as z:
  infos=[i for i in z.infolist() if not i.is_dir()]
  for info in infos:
   posix=PurePosixPath(info.filename)
   if posix.is_absolute() or '..' in posix.parts or '\\' in info.filename:raise ValueError('Unsafe archive member')
   if posix.suffix not in ('.json','.jsonl','.parquet'):raise ValueError('Unexpected member')
   target=(out/Path(*posix.parts)).resolve()
   if not target.is_relative_to(out.resolve()):raise ValueError('Archive path escape')
   if path.stem=='factor' and posix.suffix=='.parquet':continue
   target.parent.mkdir(parents=True,exist_ok=True)
   with z.open(info) as src,target.open('wb') as dest:
    h=sha256()
    while chunk:=src.read(4*1024*1024):h.update(chunk);dest.write(chunk)
   assert target.stat().st_size==info.file_size
   if info.filename.endswith('/schema.json'):
    schema=json.loads(target.read_text(encoding='utf-8'));table=schema['datasource_id'];result['tables'][table]={'schema':str(target),'columns':[v['name'] for v in schema['fields']],'parts':[],'rows':0,'actual_first':None,'actual_last':None}
   elif path.stem=='metadata' and posix.suffix=='.json':result['metadata'][info.filename]=json.loads(target.read_text(encoding='utf-8'))
  for table,entry in result['tables'].items():
   schema_name=next(i.filename for i in infos if i.filename.endswith('/schema.json') and PurePosixPath(i.filename).parts[-2]==table)
   prefix=schema_name.rsplit('/',1)[0]+'/'
   for info in [i for i in infos if i.filename.startswith(prefix) and i.filename.endswith('.parquet')]:
    receipt=json.loads(z.read(info.filename+'.receipt.json'))
    item={'path':str(out/Path(*PurePosixPath(info.filename).parts)),'archive_member':info.filename,'sha256':receipt['sha256'],'rows':receipt['rows'],'window_start':receipt.get('window_start'),'window_end':receipt.get('window_end'),'date_column':receipt.get('date_column'),'exported_at_utc':receipt['exported_at_utc'],'formal_pit_admitted':receipt.get('formal_pit_admitted',False),'formal_hfq_admitted':receipt.get('formal_hfq_admitted',False)}
    if path.stem!='factor':
     p=Path(item['path']);assert digest(p)==receipt['sha256'],info.filename
     pf=pq.ParquetFile(p);assert pf.metadata.num_rows==receipt['rows']
     item['size']=p.stat().st_size;item['mtime_ns']=p.stat().st_mtime_ns
     if item['date_column'] in pf.schema_arrow.names and item['rows']:
      d=pf.read(columns=[item['date_column']]).column(0).to_pandas().dropna()
      if len(d):item['actual_first']=str(d.min())[:10];item['actual_last']=str(d.max())[:10]
    if item.get('actual_first'):entry['actual_first']=min(entry['actual_first'] or item['actual_first'],item['actual_first']);entry['actual_last']=max(entry['actual_last'] or item['actual_last'],item['actual_last'])
    entry['parts'].append(item);entry['rows']+=item['rows']
   entry['verification']='receipt_catalog_only_not_materialized' if path.stem=='factor' else 'all_partition_hashes_and_row_counts_verified'
 dump(marker,result);print(path.name,len(result['tables']),'tables',sum(v['rows'] for v in result['tables'].values()),'rows',flush=True);return result
def main():
 OUT.mkdir(parents=True,exist_ok=True)
 with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(run_archive,sorted(SOURCE.glob('*.zip'))))
 assert len(results)==10
 tables={table:{**entry,'group':r['group']} for r in results for table,entry in r['tables'].items()}
 assert len(tables)==61
 release=sha256(json.dumps([r['archive'] for r in results],sort_keys=True).encode()).hexdigest()[:16]
 manifest={'release':release,'source_root':str(SOURCE),'source':'BigQuant DAI, per export receipts','archives':[{**r['archive'],'group':r['group'],'status':r['status']} for r in results],'tables':tables,'metadata':next(r['metadata'] for r in results if r['group']=='metadata'),'policy':'Factors registered only, ML config unchanged; immutable source layer, conflicting quotations do not overwrite active prices.'}
 dump(OUT/'manifest.json',manifest)
 print('Ready',release,len(tables),'tables',flush=True)
if __name__=='__main__':main()
