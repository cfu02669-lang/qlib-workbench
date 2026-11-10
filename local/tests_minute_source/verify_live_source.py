from pathlib import Path
import sys,os,json,sqlite3,io
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT));os.chdir(ROOT)
import pandas as pd,numpy as np,qlib
from data_access import init_kwargs,source_status,validate_reference_range
from qlib.data import D
provider=ROOT/'data/cn_1min_history'
qlib.init(**init_kwargs(provider))
status=source_status(provider)
quotes={}
for freq in ['1min','5min','day']:
    frame=D.features(['SZ000001'],['$open','$high','$low','$close','$volume','$factor'],start_time='2018-01-02',end_time='2018-01-03 23:59:59' if freq!='day' else '2018-01-03',freq=freq)
    assert not frame.empty and frame['$close'].notna().any(),freq
    quotes[freq]={'rows':len(frame),'valid_close':int(frame['$close'].notna().sum())}
    frame.to_csv(ROOT/'tests_minute_source'/('live_'+freq+'.csv'),encoding='utf-8-sig')
con=sqlite3.connect(f'file:{(provider/"catalog.sqlite").as_posix()}?mode=ro',uri=True)
blocks=con.execute("SELECT s.path,s.header,b.offset,b.length FROM blocks b JOIN sources s ON s.id=b.source_id WHERE b.symbol='SZ000001' AND s.day='2018-01-02' ORDER BY b.offset").fetchall();con.close()
parts=[]
for relative,header,offset,length in blocks:
    with (Path(status['source_root'])/relative).open('rb') as stream:
        stream.seek(offset);parts.append(stream.read(length).rstrip(b'\r\n'))
raw=pd.read_csv(io.BytesIO(header.encode()+b'\n'+b'\n'.join(parts)+b'\n')).drop_duplicates()
minute=D.features(['SZ000001'],['$close','$volume','$factor'],start_time='2018-01-02',end_time='2018-01-02 23:59:59',freq='1min').droplevel('instrument')
row=raw.iloc[0];time=pd.Timestamp(row['分钟时间']);factor=float(row['复权因子'])
assert np.isclose(minute.loc[time,'$close'],float(row['收盘价（元）'])*factor,rtol=1e-6)
assert np.isclose(minute.loc[time,'$volume'],float(row['成交量'])/factor,rtol=1e-6)
# Stock data covers 2026; auxiliary reference data must not be silently stretched.
try:validate_reference_range(provider,'2026-01-01',market='csi300',benchmark='SH000300')
except ValueError:bounds_checked=True
else:raise AssertionError('Reference range did not reject future benchmark')
latest=D.features(['SZ000001'],['$close'],start_time='2026-09-29',end_time='2026-09-30 23:59:59',freq='1min')
assert latest['$close'].notna().any()
report={'source':str(provider),'files':status['source_files'],'source_rows':status['source_rows'],'instruments':status['instruments'],'range':[status['first_day'],status['last_day']],'queries':quotes,'raw_price_factor_match':True,'raw_volume_factor_match':True,'latest_2026_valid_rows':int(latest['$close'].notna().sum()),'auxiliary_bounds_checked':bounds_checked}
(ROOT/'tests_minute_source/live_verification.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8');print(json.dumps(report,ensure_ascii=False))

