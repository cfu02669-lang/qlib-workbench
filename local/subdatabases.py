"""Resolve the two fixed-strategy databases without changing the ML workflow."""
from pathlib import Path
import json
ROOT=Path(__file__).resolve().parent

def databases():
 marker=ROOT/'data/subdatabases/catalog.json'
 if not marker.exists():return []
 items=json.loads(marker.read_text(encoding='utf-8'))['databases']
 for item in items:
  parent=(ROOT/'data/subdatabases').resolve()
  path=Path(item['provider']).resolve()
  if not path.is_relative_to(parent) or not path.is_dir():
   # A copied catalog can point at the original host. Only the well-known
   # logical directory with the exact catalog seal can replace that entry.
   identifier=item.get('id','')
   if identifier not in ('legacy_three','bigquant'):raise ValueError('子库路径越界')
   local=(parent/identifier).resolve()
   if not local.is_relative_to(parent):raise ValueError('子库路径越界')
   marker=local/'source.json'
   if not marker.is_file() or not item.get('catalog_id'):raise ValueError('目标机器缺少本地子库')
   data=json.loads(marker.read_text(encoding='utf-8'))
   if data.get('catalog_id')!=item['catalog_id']:raise ValueError('目标机器子库版本不匹配')
   item['provider']=str(local)
 return items

def database(database_id):
 item=next((d for d in databases() if d['id']==database_id),None)
 if item is None:raise ValueError('未知回测子数据库')
 return item

def default_provider():
 items=databases()
 if items:return database('legacy_three')['provider']
 from data_access import active_provider
 return active_provider()
