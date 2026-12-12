"""Reversibly archive redundant calendar caches of completed Grid studies."""
import argparse
from collections import defaultdict
import json
from pathlib import Path, PurePosixPath
from time import time
import zipfile

from experiment_tracker import digest
from hashlib import sha256

ROOT = Path(__file__).resolve().parent
NAMES = {"1min.txt", "1min_future.txt"}


def candidates(root):
    root = root.resolve()
    scan_before = time() - 24 * 60 * 60
    groups = defaultdict(list)
    for folder in (root / "research").rglob("provider/calendars"):
        if not (folder.parent.parent / "summary.json").is_file():
            continue
        paths = [folder / name for name in sorted(NAMES)]
        if any(not p.is_file() or p.is_symlink() or not p.resolve().is_relative_to(root)
               or p.stat().st_mtime >= scan_before for p in paths):
            continue
        first, second = map(digest, paths)
        if first == second:
            groups[first].extend(paths)
    # Require the same bytes to be present in at least two historical accounts,
    # not merely in the pair of files that Qlib requires for a single account.
    return {checksum: paths for checksum, paths in groups.items() if len(paths) >= 4}


def stash(root, output, reclaim):
    root = root.resolve()
    groups = candidates(root)
    if not groups:
        return {"duplicate_files":0,"reclaimed_bytes":0}
    manifest = {p.relative_to(root).as_posix(): checksum for checksum, paths in groups.items() for p in paths}
    pending = output.with_suffix(output.suffix + ".partial")
    if output.exists():
        raise FileExistsError(output)
    logical = sum(p.stat().st_size for paths in groups.values() for p in paths)
    with zipfile.ZipFile(pending, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for checksum, paths in groups.items():
            archive.write(paths[0], "objects/" + checksum)
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    with zipfile.ZipFile(pending) as archive:
        if archive.testzip() or any(sha256(archive.read("objects/" + checksum)).hexdigest() != checksum
                                    for checksum in groups):
            raise ValueError("Calendar archive failed verification")
    pending.rename(output)
    removed, count = 0, 0
    if reclaim:
        for checksum, paths in groups.items():
            for path in paths:
                if not path.is_file() or not path.resolve().is_relative_to(root) or digest(path) != checksum:
                    continue
                size = path.stat().st_size
                path.unlink()
                removed += size
                count += 1
    return {"duplicate_files":len(manifest),"unique_objects":len(groups),"archived_logical_bytes":logical,
            "archive_bytes":output.stat().st_size,"removed_files":count,"reclaimed_bytes":removed}


def restore(root, output):
    root = root.resolve()
    restored = 0
    with zipfile.ZipFile(output) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        paths = {}
        for name, checksum in manifest.items():
            p = PurePosixPath(name)
            if (p.parts[:1] != ("research",) or ".." in p.parts or p.parts[-3:-1] != ("provider","calendars")
                    or p.name not in NAMES or ":" in name or "\\" in name):
                raise ValueError("Unexpected calendar member")
            path = root.joinpath(*p.parts)
            if not path.resolve().is_relative_to(root) or (path.exists() and digest(path) != checksum):
                raise ValueError("Refusing to overwrite a different calendar")
            paths.setdefault(checksum,[]).append(path)
        for checksum, group in paths.items():
            data = archive.read("objects/" + checksum)
            if sha256(data).hexdigest() != checksum:
                raise ValueError("Calendar archive failed verification")
            for path in group:
                if not path.exists():
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with path.open("xb") as file:
                        file.write(data)
                    restored += 1
    return {"restored_files":restored}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive",type=Path)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--restore",action="store_true")
    action.add_argument("--reclaim",action="store_true")
    args = parser.parse_args()
    archive=args.archive.resolve()
    result = restore(ROOT, archive) if args.restore else stash(ROOT, archive, args.reclaim)
    print(json.dumps(result,indent=2))


if __name__ == "__main__":
    main()
