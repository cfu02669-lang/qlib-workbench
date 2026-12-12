"""Cross-platform installer for distinct workbench capability groups."""
import argparse
import os
from pathlib import Path
from shutil import which
import subprocess
import sys
import venv

ROOT = Path(__file__).resolve().parent.parent
GROUPS = ("workbench", "research", "validation", "trading")


def interpreter(path):
    return path / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def run_install(environment, groups):
    python = interpreter(environment)
    if not python.is_file():
        venv.EnvBuilder(with_pip=True).create(environment)
    config = (environment / "pyvenv.cfg").read_text(encoding="utf-8")
    if not any(line.lower().replace(" ", "") == "include-system-site-packages=false" for line in config.splitlines()):
        raise RuntimeError("An isolated venv is required. Choose a new --venv path.")
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env["PYTHONNOUSERSITE"] = "1"
    if which("git"):
        env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="safe.directory", GIT_CONFIG_VALUE_0=str(ROOT))
    pip = [str(python), "-m", "pip", "install", "--disable-pip-version-check"]
    if sys.platform == "win32":
        subprocess.run([str(python), "-I", "-c",
                        "import sys; sys.exit('Windows lock requires Python 3.11') if sys.version_info[:2] != (3,11) else None"],
                       check=True)
        pip.extend(["-c", str(ROOT / "local" / "requirements-lock.txt")])
    subprocess.run([*pip, "-e", str(ROOT)], cwd=ROOT, env=env, check=True)
    for group in groups:
        requirements = ROOT / "local" / "requirements" / f"{group}.txt"
        subprocess.run([*pip, "-r", str(requirements)], cwd=ROOT, env=env, check=True)
    if 'research' in groups:
        torch = ['torch==2.15.0'] if sys.platform == 'darwin' else [
            'torch==2.15.0+cpu', '--index-url', 'https://download.pytorch.org/whl/cpu']
        subprocess.run([*pip, *torch], cwd=ROOT, env=env, check=True)
    # Prefer this checkout when launching from a different directory.
    pth_content = 'import sys; sys.path.insert(0, ' + ascii(str(ROOT)) + ')\n'
    command = (
        "from pathlib import Path; import sysconfig; "
        "p=Path(sysconfig.get_path('purelib'))/'qlib_workbench_checkout.pth'; "
        f"p.write_text({pth_content!r}, encoding='ascii')"
    )
    subprocess.run([str(python), "-c", command], cwd=ROOT, env=env, check=True)
    subprocess.run([str(python), str(ROOT / "local" / "runtime_identity.py"), "--require-checkout"],
                   cwd=ROOT, env=env, check=True)
    subprocess.run([str(python), "-m", "pip", "check"], cwd=ROOT, env=env, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--venv", type=Path, default=ROOT / (".venv-repaired" if os.name == "nt" else ".venv"))
    parser.add_argument("--group", choices=GROUPS, action="append")
    options = parser.parse_args()
    selected = tuple(dict.fromkeys(("workbench", *(options.group or ()))))
    run_install(options.venv.resolve(), selected)


if __name__ == "__main__":
    main()
