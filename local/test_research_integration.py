"""Regression coverage for the shared evidence and validation contracts."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest

import numpy as np
import pandas as pd

from experiment_tracker import ExperimentTracker
from pit import latest_observable
from research.grid_common import validate_minute_grid, prediction_metrics
from research_archive import archive_source, restore_source
from research_protocol import causal_timing, freeze_forward_signal, holm_fixed, paired_stationary, tie_sensitivity


class ResearchIntegrationTests(unittest.TestCase):
    def test_failing_candidates_leave_durable_events_without_keys(self):
        with tempfile.TemporaryDirectory() as directory:
            tracker = ExperimentTracker(Path(directory, "ledger.db"))
            with self.assertRaises(RuntimeError):
                with tracker.attempt("test", {"api_key":"private", "code":"source"},
                                     run_id="batch", candidate_ids=["a", "b"]):
                    raise RuntimeError("failed")
            events = tracker.events("batch")
            self.assertEqual([event["stage"] for event in events], ["started","failed"])
            self.assertEqual(events[0]["detail"]["candidates"], ["a","b"])
            self.assertNotIn("api_key", events[0]["detail"]["request"])
            self.assertIn("sha256", events[0]["detail"]["request"]["code"])
            tracker.terminal('batch','test','cancelled')
            tracker.terminal('batch','test','failed')
            self.assertEqual(tracker.events('batch')[-1]['detail']['status'],'cancelled')

    def test_pit_preserves_published_vintage(self):
        rows = pd.DataFrame([
            {"id":"X","effective_at":"2026-01-01T00:00Z","available_at":"2026-01-02T00:00Z","value":1},
            {"id":"X","effective_at":"2026-01-01T00:00Z","available_at":"2026-01-05T00:00Z","value":2}])
        self.assertEqual(latest_observable(rows, keys=["id"], as_of="2026-01-03T00:00Z").value.tolist(),[1])
        self.assertEqual(latest_observable(rows, keys=["id"], as_of="2026-01-05T00:00Z").value.tolist(),[2])
        clock = dict(available_at="2026-01-01T10:00Z",signal_at="2026-01-01T10:00Z",
                     decision_at="2026-01-01T10:01Z",executed_at="2026-01-01T10:02Z")
        self.assertEqual(causal_timing([clock])["status"],"verified")
        self.assertEqual(causal_timing([{**clock,"executed_at":clock["decision_at"]}])["status"],"failed")
        self.assertEqual(causal_timing([{}])["status"],"incomplete")

    def test_paired_bootstrap_retains_failed_hypotheses(self):
        np.testing.assert_allclose(holm_fixed([.01,np.nan,.04],3),[.03,np.nan,.08],equal_nan=True)
        x=np.sin(np.linspace(0,8,96))/100
        panel=pd.DataFrame({"base":x,"candidate":x*1.1+.001})
        kwargs=dict(baseline="base",candidate_ids=["candidate","failed"],runs=64,block=8,seed=7)
        first=paired_stationary(panel,**kwargs)
        self.assertEqual(first,paired_stationary(panel,**kwargs))
        self.assertEqual(first["family_size"],2)
        self.assertEqual(first["contrasts"][1]["status"],"unavailable")
        self.assertIsNone(first["contrasts"][1]["holm_p_value"])

    def test_ties_and_grid_alignment(self):
        scores=pd.Series([9,7,7,7,2],index=list("ABCDE"))
        report=tie_sensitivity(scores,2,seed=3)
        self.assertEqual(report["tied_assets"],3)
        self.assertEqual(report["max_changed"],1)
        index=pd.date_range("2022-01-01",periods=4,freq="min")
        validate_minute_grid(pd.DataFrame(index=index),index[0],index[-1]+pd.Timedelta(minutes=1))
        with self.assertRaises(ValueError):
            validate_minute_grid(pd.DataFrame(index=index.delete(1)),index[0],index[-1]+pd.Timedelta(minutes=1))
        with self.assertRaises(ValueError):
            prediction_metrics(scores,scores.sort_index(ascending=False))

    def test_forward_records_are_prospective_and_unique(self):
        current=datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as directory:
            ledger=Path(directory,"ledger.db"); artifact=Path(directory,"signal.csv")
            artifact.write_text("ticker,score\nA,1\n",encoding="utf-8")
            kwargs=dict(signal_at=current-timedelta(minutes=1),trade_after=current+timedelta(minutes=1),
                        source_snapshot="q1")
            freeze_forward_signal(ledger,"example",artifact,**kwargs)
            with self.assertRaises(Exception) as failure:
                freeze_forward_signal(ledger,"example",artifact,**kwargs)
            self.assertIn("UNIQUE",str(failure.exception))
            with self.assertRaises(ValueError):
                freeze_forward_signal(ledger,"late",artifact,**{**kwargs,"trade_after":current-timedelta(seconds=5)})

    def test_research_archive_restores_identical_paths_and_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory,"project"); target=root/"research"; target.mkdir(parents=True)
            for name in ("trial_a.py","trial_b.py"):
                (target/name).write_bytes(b"# exact archived byte sequence\r\n")
            archive=Path(directory,"source.zip")
            result=archive_source(root,archive)
            self.assertEqual((result["paths"],result["unique_objects"]),(2,1))
            restored=Path(directory,"restored")
            restore_source(archive,restored)
            for path in target.glob("*.py"):
                self.assertEqual(path.read_bytes(),(restored/"research"/path.name).read_bytes())


if __name__ == "__main__":
    unittest.main()
