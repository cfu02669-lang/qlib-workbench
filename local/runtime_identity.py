"""Check that the Python process actually imports the current Qlib checkout."""
import argparse
from functools import lru_cache
import hashlib
import importlib.metadata
import json
from pathlib import Path
import subprocess
import sys

REPO = Path(__file__).resolve().parent.parent


@lru_cache(maxsize=1)
def runtime_identity():
    import qlib
    from qlib.data._libs import rolling, expanding

    package = Path(qlib.__file__).resolve()
    version = importlib.metadata.version("pyqlib")
    commit = subprocess.run(["git", "-c", f"safe.directory={REPO.as_posix()}", "-C", str(REPO),
                             "rev-parse", "HEAD"], capture_output=True, text=True, check=False).stdout.strip() if git_available() else ""
    extensions = [Path(m.__file__).resolve() for m in (rolling, expanding)]
    return {"mlflow": importlib.metadata.version("mlflow"),
            "isolated": sys.prefix != sys.base_prefix and not any(
                "site-packages" in path and not Path(path).resolve().is_relative_to(Path(sys.prefix).resolve())
                for path in sys.path
            ),
            "python": sys.executable, "source": str(package), "pyqlib": version,
            "qlib_version": qlib.__version__, "git_revision": commit or None,
            "extensions": [str(p) for p in extensions],
            "checkout_runtime": package.is_relative_to(REPO / "qlib") and
                                all(p.is_relative_to(REPO / "qlib") for p in extensions)}


@lru_cache(maxsize=1)
def source_fingerprint():
    """Fingerprint the executable checkout independent of native line endings."""
    local = REPO / 'local'
    paths = [REPO / 'pyproject.toml', local / 'workflow.yaml', *local.glob('*.py')]
    for folder in (REPO / 'qlib', local / 'strategies', local / 'web', local / 'vendor' / 'daru'):
        paths.extend(path for path in folder.rglob('*')
                     if path.suffix in {'.py','.pyx','.rs','.toml','.lock'} and path.name != '_version.py')
    checksum = hashlib.sha256()
    for path in sorted(paths,key=lambda item:item.relative_to(REPO).as_posix()):
        if path.is_file():
            checksum.update(path.relative_to(REPO).as_posix().encode() + b'\0')
            checksum.update(hashlib.sha256(path.read_bytes().replace(b'\r\n',b'\n')).digest())
    return checksum.hexdigest()


@lru_cache(maxsize=1)
def compute_inventory():
    from importlib.metadata import PackageNotFoundError, version
    from shutil import which

    devices, usable = [], False
    smi=which('nvidia-smi')
    if smi:
        try:
            response=subprocess.run([smi,'--query-gpu=index,name,memory.total','--format=csv,noheader,nounits'],
                                    capture_output=True,text=True,timeout=3,check=False)
            if response.returncode==0:
                for line in response.stdout.splitlines():
                    index,name,memory=(part.strip() for part in line.split(',',2))
                    devices.append({'index':int(index),'name':name,'memory_mib':int(memory)})
        except (OSError,ValueError,subprocess.TimeoutExpired):
            pass
    try:
        build=version('torch')
    except PackageNotFoundError:
        build=None
    if devices and build and '+cpu' not in build:
        try:
            import torch
            usable=bool(torch.cuda.is_available() and torch.cuda.device_count())
        except (OSError,RuntimeError,ImportError):
            pass
    return {'cpu':{'available':True},'cuda':{'available':usable,'devices':devices,'torch_build':build}}


def git_available():
    from shutil import which
    return which("git") is not None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--require-checkout", action="store_true")
    options = parser.parse_args()
    result = runtime_identity()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if options.require_checkout and not result["checkout_runtime"]:
        raise SystemExit("PyQLib is not running from this checkout. Run local/install.py.")


if __name__ == "__main__":
    main()
