"""Resolve the two fixed-strategy databases without changing the ML workflow."""
from pathlib import Path
import json
ROOT=Path(__file__).resolve().parent

def databases():
 marker=ROOT/'data/subdatabases/catalog.json'
 if not marker.exists():return []
 items=json.loads(marker.read_text(encoding='utf-8'))['databases']
 for item in items:
  path=Path(item['provider']).resolve()
  if not path.is_relative_to((ROOT/'data/subdatabases').resolve()):raise ValueError('子库路径越界')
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
