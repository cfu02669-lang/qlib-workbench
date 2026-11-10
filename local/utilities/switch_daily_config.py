
from pathlib import Path
import shutil
import yaml

root=Path.cwd()
backup=root/'config_backups/daily_switch_20261107'
backup.mkdir(parents=True,exist_ok=True)
for name in ['workflow.yaml','web/app.js','web/independent.js','web/independent.py','run_dual_ma.py','data_access.py','使用说明.md']:
    target=backup/name
    target.parent.mkdir(parents=True,exist_ok=True)
    if not target.exists():
        shutil.copyfile(root/name,target)
p=root/'web/app.js'
t=p.read_text(encoding='utf-8-sig')
t=t.replace('当前股票行情源：历史1分钟行情','当前股票行情源：独立日线行情')
t=t.replace('${ds.source_files} 个文件。日线与5分钟由源分钟聚合。','${ds.source_files} 个日线分区。')
t=t.replace('股票行情来自本地历史1分钟数据，末日为 ','股票行情来自独立日线库，末日为 ')
t=t.replace('<option value="1min">1分钟</option><option value="5min">5分钟</option><option value="day">日线</option>','<option value="day">日线</option>')
t=t.replace('<option>1min</option><option>5min</option><option>day</option>','<option>day</option>')
t=t.replace('返回复权价格与复权成交量；分钟查询填写结束日期时包含当天全部源分钟。换算口径见使用手册。','返回独立日线库的复权价格与成交量。换算口径见使用手册。')
t=t.replace('分钟数据可导入为独立数据集；不能直接运行此日线模板。','当前数据管理使用独立日线库。')
p.write_text(t,encoding='utf-8')
p=root/'web/independent.js'
t=p.read_text(encoding='utf-8-sig')
t=t.replace("[['day','日线撮合'],['1min','1分钟撮合'],['5min','5分钟撮合']]","[['day','日线撮合']]")
t=t.replace("${ptField('volume_participation','分钟成交量参与率（0.1为10%）','number')}","")
a=t.index('<p class="pt-note">')
b=t.index('</p>',a)
t=t[:a]+'<p class="pt-note">当前使用独立日线库，信号依据前一交易日及以前的 MA5/MA20。费用、统一涨跌停阈值和模拟成交价按本次参数执行。历史回测记录可继续查看。'+t[b:]
p.write_text(t,encoding='utf-8')
p=root/'web/independent.py'
t=p.read_text(encoding='utf-8-sig')
t=t.replace("    if minute.exists():result.append(", "    if minute.exists() and (ROOT/'data/cn_1min_history/source.json').exists():result.append(")
p.write_text(t,encoding='utf-8')
p=root/'run_dual_ma.py'
t=p.read_text(encoding='utf-8-sig')
t=t.replace("== 'IndexedMinuteFeatureProvider'","in ('IndexedMinuteFeatureProvider','DailyFeatureProvider')")
t=t.replace("    data_source=source_status(v['provider'])","    data_source=source_status(v['provider'])\n    if freq not in data_source.get('frequencies',[freq]):raise ValueError('当前行情库仅支持日线，分钟数据已停用')")
p.write_text(t,encoding='utf-8')
p=root/'workflow.yaml'
config=yaml.safe_load(p.read_text(encoding='utf-8'))
config['qlib_init'].update(provider_uri='data/cn_day_history',feature_provider={'class':'DailyFeatureProvider','module_path':'daily_source'})
temporary=p.with_suffix('.tmp')
temporary.write_text(yaml.safe_dump(config,allow_unicode=True,sort_keys=False),encoding='utf-8')
temporary.replace(p)
print('CONFIG_SWITCHED',config['qlib_init'],flush=True)

