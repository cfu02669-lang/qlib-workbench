"""Publish immutable BigQuant safety receipts and quarantine sidecars."""
from pathlib import Path
import sys,json
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from data_safety import build_registry
if __name__=='__main__':print(json.dumps(build_registry(),ensure_ascii=False,indent=2))
