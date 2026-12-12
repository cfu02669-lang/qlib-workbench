"""Run workbench and research regression checks using the active interpreter."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
PYTHON_GROUPS = (
    "test_binance_strategy", "test_binance_online", "test_binance_futures", "test_binance_gateway",
    "test_ml_cache", "test_ml_sequence", "test_market_backtest", "test_execution_safety",
    "test_ml_governance", "test_data_safety", "web.test_safety", "test_ml", "test_engineering",
    "test_job_manager", "test_code_strategy", "test_minute_backtest", "test_minute_source",
    "test_pit", "test_rsi_strategy", "strategies.test_dual_ma", "web.test_independent",
    "web.test_results", "web.test_settlement", "test_strategy_validation", "test_research_integration", "test_rd_study",
    "test_agent_workbench", "test_research_review",
)
WEB_GROUPS = ("binance_online", "binance_backtest", "binance", "ml", "ml_progress", "engineering",
              "subdatabase_workspaces", "chart_interaction")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python-only", action="store_true")
    args = parser.parse_args()
    env = {**os.environ, "PYTHONUTF8":"1", "PYTHONPATH":os.pathsep.join((str(ROOT / "web"), str(ROOT)))}
    subprocess.run([sys.executable, "runtime_identity.py", "--require-checkout"], cwd=ROOT, env=env, check=True)
    subprocess.run([sys.executable, "-B", "-m", "unittest", *PYTHON_GROUPS], cwd=ROOT, env=env, check=True)
    if not args.python_only:
        node = shutil.which("node")
        if not node:
            raise SystemExit("Node.js is required for GUI regression checks. Use --python-only for Python checks.")
        for name in WEB_GROUPS:
            subprocess.run([node, f"web/test_{name}.cjs"], cwd=ROOT, env=env, check=True)
        for script in ('strategy_validation','research_review'):
            subprocess.run([node,'--check',f'web/{script}.js'],cwd=ROOT,env=env,check=True)
    subprocess.run([sys.executable, "-m", "pip", "check"], cwd=ROOT, env=env, check=True)


if __name__ == "__main__":
    main()
