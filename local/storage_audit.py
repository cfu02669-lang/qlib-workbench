"""Attribute workspace disk usage and remove only regenerable local bytecode on request."""
import argparse
from collections import defaultdict
import os
from pathlib import Path
import stat

from storage import atomic_json

ROOT = Path(__file__).resolve().parent.parent
SUFFIX_KIND = {".parquet":"columnar",".bin":"binary",".npy":"arrays",".npz":"arrays",
               ".pkl":"serialized",".pt":"weights",".pth":"weights",".csv":"csv",".zip":"archive"}


def attribution(root, *, clean_bytecode=False):
    root = Path(root).resolve()
    groups = defaultdict(lambda: {"files":0,"logical_bytes":0})
    formats = defaultdict(int)
    cache = {"rebuildable_bytes":0,"removed_bytes":0,"removed_files":0}
    duplicates = defaultdict(list)
    for parent, folders, filenames in os.walk(root, followlinks=False):
        folder = Path(parent)
        parts = folder.relative_to(root).parts
        group = "/".join(parts[:2] if parts[:1] == ("local",) else parts[:1]) or "(root)"
        for name in filenames:
            path = folder / name
            try:
                info=path.lstat()
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            size=info.st_size
            groups[group]["files"]+=1;groups[group]["logical_bytes"]+=size
            formats[SUFFIX_KIND.get(path.suffix.lower(),"other")]+=size
            if parts[:2] in {("local","research"),("local","audits"),("local","data")} and size>=1024*1024:
                duplicates[(name,size)].append(path)
            rebuildable = "__pycache__" in parts and path.suffix in {".pyc",".pyo"} and parts[:1] in {("local",),("qlib",),("tests",),("scripts",)}
            if rebuildable:
                cache["rebuildable_bytes"]+=size
                if clean_bytecode and path.resolve().is_relative_to(root):
                    try:
                        path.unlink()
                    except FileNotFoundError:
                        continue
                    cache["removed_bytes"]+=size;cache["removed_files"]+=1
    # Same name and length are a candidate, never sufficient to delete data.
    probable = [{"file":name,"bytes_each":size,"copies":len(paths),"potential_duplicate_bytes":size*(len(paths)-1)}
                for (name,size),paths in duplicates.items() if len(paths)>1]
    probable.sort(key=lambda row:-row["potential_duplicate_bytes"])
    return {"root":str(root),"logical_bytes_before_cleanup":sum(v["logical_bytes"] for v in groups.values()),
            "groups":dict(sorted(groups.items(),key=lambda item:-item[1]["logical_bytes"])),
            "formats":dict(formats),"bytecode":cache,
            "duplicate_candidates_by_name_and_size":probable[:40],
            "candidate_duplicate_bytes_not_verified":sum(row["potential_duplicate_bytes"] for row in probable)}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report",type=Path,required=True)
    parser.add_argument("--clean-bytecode",action="store_true")
    args=parser.parse_args()
    result=attribution(ROOT,clean_bytecode=args.clean_bytecode)
    atomic_json(args.report,result)
    print(f"Report: {args.report}; removed {result['bytecode']['removed_bytes']} bytes of rebuildable bytecode")


if __name__=="__main__":
    main()
