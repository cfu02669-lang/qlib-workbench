import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

import rd_iterative_research as rd

sys.path.insert(0, str(rd.local.Q.parent))
from experiment_tracker import ExperimentTracker


def spec(expr, hypothesis="Same mechanism supported by a development diagnostic"):
    return {"expr":expr, "direction":1, "hypothesis":hypothesis,
            "falsifier":"Compare matched five-day net returns on identical dates."}


def decision(action, candidate=None):
    return {"action":action, "reason":"Decision after inspecting the evidence.", "candidate":candidate}


def report():
    return {"status":"historical_diagnostic_only",
            "daru_validation":{"status":"partial","job_id":"local-job","admission_state":"blocked",
                               "checks":{"paired_stationary":{"status":"completed"}}},"metrics":{
        name:{"development":{"days":252,"ann_return":.015,"max_drawdown":.23,"raw_path":"omit"},
              "validation":{"secret_validation_metric":31415},
              "historical_replay":{"private_historical_metric":27182}}
        for name in ("base","double_cost")}}


class IterativeResearchTest(unittest.TestCase):
    def test_feedback_controls_next_turn_and_stop_prevents_run(self):
        actions = iter([decision("continue", spec("Mean($close, 9)")),
                        decision("new_hypothesis", spec("Mean($volume, 10)", "A distinct liquidity mechanism")),
                        decision("stop")])
        reports = []
        def model(prompt):
            inputs = json.loads(prompt.split("Explicit research input:\n",1)[1])
            self.assertNotIn("secret_validation_metric", prompt)
            self.assertNotIn("private_historical_metric", prompt)
            self.assertNotIn("omit", prompt)
            reports.append(inputs)
            return next(actions)

        evaluated = []
        def evaluate(candidate, folder, seen):
            evaluated.append(candidate["expr"])
            if len(evaluated) == 2:
                raise ValueError("private evaluation file")
            return rd.feedback(report()), "roundweight"

        seed = {"id":"seed1","family":"old_mechanism","candidate":spec("$close") | {"mode":"trend"},
                "evidence":rd.feedback(report()),"weights_sha256":"seedweight"}
        with TemporaryDirectory() as tmp:
            root = Path(tmp, "run")
            root.mkdir()
            tracker = ExperimentTracker(Path(tmp, "ledger.sqlite3"))
            receipt = rd.run_loop(root,"trend","Find incremental alpha",4,[seed],str.strip,
                                  model,tracker,evaluate)
            self.assertEqual(receipt["status"],"stopped_by_rd")
            self.assertEqual(receipt["execution_status"],"failed")
            self.assertTrue(receipt["local_feedback_to_model"])
            self.assertEqual([row["action"] for row in receipt["rounds"]],list(rd.ACTIONS))
            self.assertEqual([row["family"] for row in receipt["rounds"][:2]],["old_mechanism","round_02"])
            self.assertEqual(evaluated,["Mean($close, 9)","Mean($volume, 10)"])
            self.assertEqual(reports[1]["recent_research"][-1]["evidence"]["development_metrics"]["base"]["ann_return"],.015)
            failed = reports[2]["recent_research"][-1]["evidence"]
            self.assertEqual(failed["hypothesis_test"],"not_tested")
            self.assertEqual(failed["status"],"evaluation_failed")
            self.assertNotIn("private evaluation file", str(reports))
            self.assertEqual(rd.read(root/"workflow_receipt.json"),receipt)
            self.assertEqual([event["stage"] for event in tracker.events(root.name)].count("research_decision"),3)

    def test_duplicate_qexpr_is_preserved_without_running_and_budget_caps(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp, "run")
            root.mkdir()
            tracker = ExperimentTracker(Path(tmp, "ledger.sqlite3"))
            known = [rd.signature({"mode":"trend","expr":"Mean( $close , 5 )","direction":1})]
            receipt = rd.run_loop(root,"trend","Test",1,[],str.strip,
                                  lambda _: decision("new_hypothesis",spec("Mean($close,5)")),
                                  tracker,lambda *_: self.fail("duplicate replayed"),known)
            self.assertEqual(receipt["status"],"round_budget_reached")
            self.assertEqual(receipt["rounds"][0]["evidence"]["status"],"duplicate_formula")

    def test_feedback_requires_daru_receipt(self):
        sample = report()
        del sample["daru_validation"]
        with self.assertRaisesRegex(ValueError, "Required Daru"):
            rd.feedback(sample)

    def test_contract_rejects_orphan_continue_and_stop_candidate(self):
        cases = [decision("continue", spec("$close")), decision("stop", spec("$close"))]
        for case in cases:
            with self.assertRaises(ValueError):
                rd.validate_decision(case,"trend",None,str.strip)
