"""Deduplicate frozen research source bytes without changing a version's replay path."""
import argparse
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import zipfile

ROOT = Path(__file__).resolve().parent
SOURCE_SUFFIXES = {".py", ".ps1", ".md", ".toml", ".yaml", ".yml"}
SKIP = {"__pycache__", ".git", ".venv", "private", ".cargo-target"}


def archive_source(root, destination):
    root, destination = Path(root).resolve(), Path(destination).resolve()
    files, objects = {}, {}
    for path in sorted((root / "research").rglob("*")):
        name = path.relative_to(root)
        if (not path.is_file() or path.is_symlink() or path.suffix.lower() not in SOURCE_SUFFIXES
                or set(name.parts) & SKIP or not path.resolve().is_relative_to(root)):
            continue
        value = path.read_bytes()
        checksum = sha256(value).hexdigest()
        files[name.as_posix()] = checksum
        objects.setdefault(checksum, value)
    if not files:
        raise ValueError("No research sources to archive")
    if destination.exists():
        raise FileExistsError(destination)
    staging = destination.with_suffix(destination.suffix + ".partial")
    with zipfile.ZipFile(staging, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for checksum, value in objects.items():
            archive.writestr("objects/" + checksum, value)
        archive.writestr("manifest.json", json.dumps({"schema":1,"files":files}, ensure_ascii=False, indent=2))
    with zipfile.ZipFile(staging) as archive:
        if archive.testzip() or any(sha256(archive.read("objects/" + checksum)).hexdigest() != checksum
                                    for checksum in objects):
            raise ValueError("Archive checksum failure")
    staging.rename(destination)
    return {"paths":len(files),"unique_objects":len(objects),
            "logical_bytes":sum(len(objects[checksum]) for checksum in files.values()),
            "unique_bytes":sum(map(len,objects.values())), "zip_bytes":destination.stat().st_size}


def restore_source(archive_path, destination):
    destination = Path(destination).resolve()
    if destination.exists():
        raise FileExistsError(destination)
    with zipfile.ZipFile(archive_path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        staged = []
        for name, checksum in manifest["files"].items():
            relative = PurePosixPath(name)
            if not relative.parts or relative.parts[0] != "research" or ".." in relative.parts or "\\" in name or ":" in name:
                raise ValueError("Unsafe archive member")
            value = archive.read("objects/" + checksum)
            if sha256(value).hexdigest() != checksum:
                raise ValueError(f"Archive checksum failure: {name}")
            staged.append((destination.joinpath(*relative.parts),value))
    for path, value in staged:
        path.parent.mkdir(exist_ok=True, parents=True)
        with path.open("xb") as target:
            target.write(value)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest="command",required=True)
    for cmd in ("create","restore"):
        action=sub.add_parser(cmd);action.add_argument("archive",type=Path)
        if cmd=="restore":action.add_argument("destination",type=Path)
    args=parser.parse_args()
    if args.command=="create":
        print(json.dumps(archive_source(ROOT,args.archive),indent=2))
    else:
        restore_source(args.archive,args.destination)


if __name__=="__main__":
    main()
