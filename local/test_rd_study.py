"""Causal and Agent boundary regression checks for unified RD experiments."""
from pathlib import Path
import tempfile
import unittest

import numpy as np
import pandas as pd

from rd_experiment import TEMPLATE, matched_targets, normalize_study
from rd_native_account import scheduled_targets


class ResearchProtocolTest(unittest.TestCase):
    def test_opening_capacity_uses_previous_volume_only(self):
        from unittest.mock import patch
        from qlib.config import C
        from qlib.data.ops import register_all_ops
        from qlib.data.base import Feature
        from qlib.data.expression_parser import parse_expression
        from rd_native_account import opening_capacity
        register_all_ops(C)
        expr = parse_expression(opening_capacity(.25))
        for today in (1., 1e8):
            with patch.object(Feature, "load", return_value=pd.Series([100., today, np.nan, 400.])):
                result = expr.load("CAPACITY" + str(today), 0, 3, "day")
                np.testing.assert_allclose(result, [0., 25., today * .25, 0.])

    def frame(self):
        dates = pd.bdate_range("2024-01-01", periods=4)
        index = pd.MultiIndex.from_product([list("ABCD"), dates], names=["instrument", "datetime"])
        frame = pd.DataFrame({"open":100., "close":100., "volume":1000., "return15":.1,
                              "efficiency15":.5, "volatility20":.02, "dollar_volume20":100000.,
                              "score_0":np.repeat([1.,2.,3.,4.],len(dates))}, index=index)
        return frame, {"sector":["A","B","C","D"],"index":["QQQ"]}

    def test_later_rows_cannot_change_prior_matched_targets(self):
        frame, groups = self.frame()
        first = matched_targets(frame,groups,"score_0",1,TEMPLATE)
        mutated = frame.copy()
        last = frame.index.get_level_values("datetime").max()
        mutated.loc[(slice(None),last),"score_0"] = [4,3,2,1]
        second = matched_targets(mutated,groups,"score_0",1,TEMPLATE)
        pd.testing.assert_frame_equal(first[0].iloc[:-1],second[0].iloc[:-1])
        pd.testing.assert_frame_equal(first[1].iloc[:-1],second[1].iloc[:-1])

    def test_matching_has_equal_budgets_and_no_same_security(self):
        frame, groups = self.frame()
        upper, lower, pairs, coverage = matched_targets(frame,groups,"score_0",1,TEMPLATE)
        np.testing.assert_allclose(upper.sum(axis=1),lower.sum(axis=1))
        self.assertTrue((pairs.upper != pairs.lower).all())
        self.assertTrue((upper.to_numpy() <= .08).all())
        self.assertTrue((upper.to_numpy()*lower.to_numpy()==0).all())
        self.assertEqual(set(pairs.upper),{"D"})
        self.assertEqual(set(pairs.lower),{"A"})
        reordered = matched_targets(frame.iloc[::-1],groups,"score_0",1,TEMPLATE)
        pd.testing.assert_frame_equal(upper,reordered[0])

    def test_close_targets_can_only_trade_next_open(self):
        calendar = pd.bdate_range("2024-01-01",periods=12)
        targets = pd.DataFrame({"A":np.arange(12)/100}, index=calendar)
        scheduled = scheduled_targets(targets,calendar,"2024-01-02","2024-01-15",5)
        self.assertEqual(scheduled.loc[calendar[0],"A"],targets.loc[calendar[0],"A"])
        self.assertTrue(pd.isna(scheduled.loc[calendar[1],"A"]))
        delayed = scheduled_targets(targets,calendar,"2024-01-02","2024-01-15",5,delay=1)
        self.assertEqual(delayed.loc[calendar[1],"A"],targets.loc[calendar[0],"A"])

    def test_clock_protocol_cannot_be_overridden_or_claim_complete_history(self):
        base={"mode":"rd_study","candidates":[{"id":"candidate","expr":"$close","direction":1}]}
        self.assertEqual(normalize_study(base)["protocol"],TEMPLATE)
        for altered in ({"protocol":{**TEMPLATE,"horizon":1}}, {"family_history_complete":True},
                        {"start":"2020-01-01","end":"2020-12-31"}):
            with self.assertRaises(ValueError):
                normalize_study(base|altered)

    def test_native_feedback_omits_local_fault_details(self):
        import sys
        sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"RD-Agent_Qlib_研究对接"))
        from rd_iterative_research import study_feedback
        result=study_feedback({"admission_state":"blocked","candidates":{},"stages":{
            "risk":{"status":"failed","reason":"private local path should be hidden"}}})
        self.assertNotIn("private",str(result))
        self.assertEqual(result["stage_states"]["risk"],"failed")




class ResearchDurabilityTest(unittest.TestCase):
    def account(self, targets, provider, settings, output, **scenario):
        from rd_records import ACCOUNT_FILES
        from storage import atomic_json
        output=Path(output)
        output.mkdir(parents=True)
        for name in ACCOUNT_FILES:
            (output/name).write_text("fixture",encoding="utf-8")
        report=pd.DataFrame({"return":[.01,.02],"cost":[.001,.002]},
                            index=pd.bdate_range("2017-01-03",periods=2))
        report.to_csv(output/"report.csv")
        atomic_json(output/"summary.json",{"ledger_complete":True})
        return report["return"]-report["cost"], {"ledger_complete":True}

    def test_account_resume_reuses_verified_outputs_and_rejects_corruption(self):
        from rd_records import run_checkpointed_account
        targets=pd.DataFrame({"A":[.1]},index=pd.to_datetime(["2017-01-02"]))
        with tempfile.TemporaryDirectory() as directory:
            first=Path(directory)/"first"
            values,summary=run_checkpointed_account(targets,"provider",{},first,{},self.account)
            recovered,metadata=run_checkpointed_account(
                targets,"provider",{},Path(directory)/"resume",{},
                lambda *args,**kwargs:self.fail("completed account reran"),resume=first)
            pd.testing.assert_series_equal(values,recovered,check_freq=False)
            self.assertTrue(metadata["checkpoint_reused"])
            (Path(summary["artifact_directory"])/"report.csv").write_text("changed",encoding="utf-8")
            with self.assertRaisesRegex(ValueError,"changed"):
                run_checkpointed_account(targets,"provider",{},first,{},self.account)

    def test_partial_account_is_preserved_while_retry_uses_a_new_attempt(self):
        from rd_records import run_checkpointed_account
        targets=pd.DataFrame({"A":[.1]},index=pd.to_datetime(["2017-01-02"]))
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            unfinished=root/"attempt_1"
            unfinished.mkdir()
            (unfinished/"partial.txt").write_text("interrupted",encoding="utf-8")
            _,summary=run_checkpointed_account(targets,"provider",{},root,{},self.account)
            self.assertEqual(Path(summary["artifact_directory"]).name,"attempt_2")
            self.assertTrue((unfinished/"partial.txt").exists())

    def test_failed_stage_is_an_execution_failure_but_pit_block_is_not(self):
        from rd_records import finalize_study
        request={"phase":"explore","candidates":[]}
        with tempfile.TemporaryDirectory() as directory:
            from unittest.mock import patch
            with patch("rd_records.StudyHistory"):
                failure=finalize_study(request,Path(directory),{
                    "admission_state":"blocked","stages":{"native":{"status":"failed"}}},"test")
                self.assertEqual(failure["execution_status"],"failed")
                blocked=finalize_study(request,Path(directory),{
                    "admission_state":"blocked","stages":{"pit":{"status":"blocked"}}},"test")
                self.assertEqual(blocked["execution_status"],"completed")
                self.assertFalse(blocked["independent"])

    def test_exact_reuse_keeps_negative_results_and_detects_artifact_changes(self):
        from rd_records import StudyHistory
        from experiment_tracker import ExperimentTracker,digest
        from storage import atomic_json
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            source=root/"source";source.mkdir()
            artifact=source/"negative.csv";artifact.write_text("negative",encoding="utf-8")
            result={"execution_status":"completed","admission_state":"blocked","independent":False,
                    "artifact_manifest":{"negative.csv":digest(artifact)}}
            atomic_json(source/"research_result.json",result)
            history=StudyHistory(ExperimentTracker(root/"ledger.sqlite3"))
            history.record("key",{"phase":"explore","candidates":[]},source,result)
            self.assertEqual(history.lookup("key")[1]["admission_state"],"blocked")
            artifact.write_text("overwritten",encoding="utf-8")
            with self.assertRaisesRegex(ValueError,"changed"):
                history.lookup("key")

    def test_validation_and_exploration_have_different_budgets_and_identities(self):
        from rd_records import request_key
        base={"mode":"rd_study","candidates":[{"id":"x","expr":"$close"}]}
        explore=normalize_study(base)
        validation=normalize_study(base|{"phase":"validate"})
        self.assertEqual(explore["bootstrap_runs"],64)
        self.assertEqual(validation["bootstrap_runs"],2000)
        self.assertNotEqual(request_key(explore,"data"),request_key(validation,"data"))
        self.assertEqual(request_key(explore,"data"),
                         request_key(explore|{"reuse_results":False,"resume_from":"a"*12},"data"))
        with self.assertRaises(ValueError):
            normalize_study(base|{"phase":"validate","bootstrap_runs":64})

    def test_two_research_workers_hold_separate_resource_slots(self):
        from job_manager import managed_worker
        from storage import atomic_json,read_object
        with tempfile.TemporaryDirectory() as directory:
            folders=[]
            for slot in (0,1):
                folder=Path(directory)/str(slot);folder.mkdir()
                atomic_json(folder/"job.json",{"id":str(slot),"kind":"strategy_validation",
                    "status":"running","read_slot":slot,"resource_class":"research"})
                folders.append(folder)
            with managed_worker(folders[0]),managed_worker(folders[1]):
                self.assertEqual(read_object(folders[0]/"job.json")["status"],"running")
                self.assertEqual(read_object(folders[1]/"job.json")["status"],"running")


if __name__ == '__main__':
    unittest.main()

