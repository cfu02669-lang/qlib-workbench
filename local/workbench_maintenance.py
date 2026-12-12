"""Review existing model artifacts without mutating model or experiment state."""
from datetime import datetime, timezone
from pathlib import Path
import re

import yaml

from job_config import ROOT

EXPECTED = ("pred.pkl", "params.pkl", "portfolio_analysis/report_normal_1day.pkl")


def review_models(stale_days=30, *, root=ROOT, now=None):
    root = Path(root)
    now = now or datetime.now(timezone.utc)
    latest = {}
    failures = []
    for meta in (root / "mlruns").glob("*/*/meta.yaml"):
        try:
            info = yaml.safe_load(meta.read_text(encoding="utf-8"))
            if not isinstance(info, dict):
                raise ValueError("invalid metadata")
            tags = meta.parent / "tags"
            model_path = tags / "model_id"
            if not model_path.is_file():
                continue
            model = model_path.read_text(encoding="utf-8").strip()
            if not re.fullmatch(r"[a-z0-9_]{1,40}", model):
                raise ValueError("invalid model id")
            timestamp = int(info.get("end_time") or info["start_time"])
            missing = [name for name in EXPECTED if not (meta.parent / "artifacts" / name).is_file()]
            row = {"run_id":meta.parent.name, "recorded_at":datetime.fromtimestamp(timestamp / 1000, timezone.utc).isoformat(),
                   "age_days":int((now.timestamp() - timestamp / 1000) // 86400), "missing":missing,
                   "successful":info.get("status") == 3 and not missing}
            if model not in latest or timestamp > latest[model][0]:
                latest[model] = timestamp, row
        except (OSError, TypeError, ValueError, KeyError, yaml.YAMLError, OverflowError) as error:
            failures.append({"run_id":meta.parent.name,"reason":str(error)})
    models = []
    for path in sorted((root / "ml_profiles").glob("*.yaml")):
        if path.stem not in latest:
            models.append({"model_id":path.stem,"status":"no_record"})
    for model, (_, row) in sorted(latest.items()):
        status = "review_artifacts" if not row["successful"] else "review_age" if row["age_days"] >= stale_days else "current"
        models.append({"model_id":model,"status":status,**row})
    return {"schema_version":1,"kind":"model_inventory","stale_days":stale_days,
            "models":models,"metadata_errors":failures}
