"""Activate only a fully indexed and unchanged minute dataset, preserving old config."""
from pathlib import Path
import sys,json,datetime
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))

def activate():
    import yaml
    from data_access import validate_catalog
    dataset=ROOT/'data/cn_1min_history'
    manifest=json.loads((dataset/'source.json').read_text(encoding='utf-8'))
    progress=json.loads((dataset/'build_progress.json').read_text(encoding='utf-8'))
    if manifest.get('status')!='ready' or progress.get('status')!='complete':raise ValueError('分钟索引尚未完成，禁止切换默认配置')
    if progress['files_done']!=progress['files_total'] or manifest['source_files']!=progress['files_total']:raise ValueError('索引覆盖不完整')
    validate_catalog(dataset,manifest)
    workflow=ROOT/'workflow.yaml'
    config=yaml.safe_load(workflow.read_text(encoding='utf-8'))
    backups=ROOT/'config_backups';backups.mkdir(exist_ok=True)
    backup=backups/('workflow_before_minute_'+datetime.datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'.yaml')
    backup.write_bytes(workflow.read_bytes())
    config['qlib_init'].update(provider_uri='data/cn_1min_history',feature_provider=manifest['feature_provider'])
    temporary=workflow.with_suffix('.yaml.tmp')
    temporary.write_text(yaml.safe_dump(config,allow_unicode=True,sort_keys=False),encoding='utf-8');temporary.replace(workflow)
    print(json.dumps({'provider':str(dataset),'backup':str(backup),'files':manifest['source_files'],'first_day':manifest['first_day'],'last_day':manifest['last_day']},ensure_ascii=False))

if __name__=='__main__':activate()
