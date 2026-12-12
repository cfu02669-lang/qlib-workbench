import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from job_manager import JobBusy, submission_lock
from research_runner import normalize, run_batch
from workbench_api import Workbench
from workbench_maintenance import review_models


class FakeWorkbench:
    def __init__(self):
        self.started = {}
        self.states = {}

    def submit(self, kind, params, *, key, cpu_threads):
        if key not in self.started:
            identifier = f"{len(self.started):012x}"
            self.started[key] = (identifier, kind, params)
            self.states[identifier] = "running"
        return {"id": self.started[key][0], "created": "2026-01-02T00:00:00+00:00"}

    def status(self, identifier):
        return {"id": identifier, "status": self.states[identifier]}

    def receipt(self, identifier):
        return {"job": self.status(identifier), "result": {"reference": "confirmed"}}


class AgentWorkbenchTest(unittest.TestCase):
    def test_retry_and_resume_keep_completed_predecessor(self):
        plan = {"schema_version": 1, "tasks": [
            {"id": "a", "kind": "query", "retries": 1},
            {"id": "b", "kind": "maintenance", "after": ["a"],
             "params": {"baseline": {"$result": "a:reference"}}},
        ]}
        api = FakeWorkbench()
        with tempfile.TemporaryDirectory() as directory, patch("research_runner._destination_check"):
            first = run_batch(plan, directory, once=True, api=api)
            first_id = first["tasks"]["a"]["attempts"][0]["job_id"]
            # Simulate interruption before submission metadata was published.
            path = Path(directory, "state.json")
            original = json.loads(path.read_text(encoding="utf-8"))
            original["tasks"]["a"] = {"status": "pending", "attempts": []}
            path.write_text(json.dumps(original), encoding="utf-8")
            recovered = run_batch(plan, directory, once=True, api=api)
            self.assertEqual(recovered["tasks"]["a"]["attempts"][0]["job_id"], first_id)
            self.assertEqual(len(api.started),1)
            api.states[first_id] = "failed"
            retry = run_batch(plan, directory, once=True, api=api)
            second_id = retry["tasks"]["a"]["attempts"][1]["job_id"]
            api.states[second_id] = "success"
            third = run_batch(plan, directory, once=True, api=api)
            self.assertEqual(list(api.started.values())[-1][2], {"baseline": "confirmed"})
            api.states[third["tasks"]["b"]["attempts"][0]["job_id"]] = "success"
            self.assertEqual(run_batch(plan,directory,once=True,api=api)["status"],"success")
            self.assertEqual(len(api.started),3)

    def test_failed_dependency_blocks_only_its_dependents(self):
        plan={"schema_version":1,"tasks":[{"id":"a","kind":"query"},
              {"id":"b","kind":"maintenance","after":["a"]},{"id":"c","kind":"query"}]}
        api=FakeWorkbench()
        with tempfile.TemporaryDirectory() as directory, patch("research_runner._destination_check"):
            state=run_batch(plan,directory,once=True,api=api)
            api.states[state["tasks"]["a"]["attempts"][0]["job_id"]]="failed"
            state=run_batch(plan,directory,once=True,api=api)
            self.assertEqual(state["tasks"]["b"]["status"],"blocked")
            self.assertEqual(state["tasks"]["c"]["status"],"running")

    def test_research_admission_gate_preserves_receipt_and_blocks_only_dependents(self):
        plan = {"schema_version":1,"tasks":[
            {"id":"review","kind":"research_review","require_admission":"reviewed","retries":1},
            {"id":"dependent","kind":"maintenance","after":["review"]},
            {"id":"independent","kind":"query"}]}
        api = FakeWorkbench()
        with tempfile.TemporaryDirectory() as directory, patch("research_runner._destination_check"):
            first = run_batch(plan,directory,once=True,api=api)
            identifier = first["tasks"]["review"]["attempts"][0]["job_id"]
            api.states[identifier] = "success"
            receipt = {"job":api.status(identifier),"result":{"admission_state":"partial"}}
            with patch.object(api,"receipt",return_value=receipt):
                state = run_batch(plan,directory,once=True,api=api)
            self.assertEqual(state["tasks"]["review"]["status"],"blocked")
            self.assertEqual(state["tasks"]["review"]["receipt"],receipt)
            self.assertEqual(len(state["tasks"]["review"]["attempts"]),1)
            self.assertEqual(state["tasks"]["dependent"]["status"],"blocked")
            self.assertEqual(state["tasks"]["independent"]["status"],"running")

    def test_clock_and_invalid_graph(self):
        with self.assertRaises(ValueError):
            normalize({"schema_version":1,"tasks":[{"id":"a","kind":"query","after":["a"]}]})
        with self.assertRaises(ValueError):
            normalize({"schema_version":1,"tasks":[{"id":"a","kind":"binance_online"}]})
        api=FakeWorkbench()
        with tempfile.TemporaryDirectory() as directory, patch("research_runner._destination_check"):
            state=run_batch({"schema_version":1,"not_before":"2099-01-01T00:00:00Z",
                             "tasks":[{"id":"a","kind":"query"}]},directory,once=True,api=api)
            self.assertEqual(state["status"],"pending")
            self.assertEqual(api.started,{})

    def test_query_slots_exclude_stateful_jobs(self):
        with tempfile.TemporaryDirectory() as directory, patch("job_manager.recover_jobs") as recover:
            root=Path(directory)
            recover.return_value=[{"status":"running","read_slot":0}]
            with submission_lock(root,query=True) as slot:
                self.assertEqual(slot,1)
            with self.assertRaises(JobBusy):
                with submission_lock(root):
                    pass
            recover.return_value=[{"status":"running","read_slot":0},{"status":"running","read_slot":1}]
            with self.assertRaises(JobBusy):
                with submission_lock(root,query=True):
                    pass

    def test_receipt_allows_only_job_paths_and_hashes_artifacts(self):
        with tempfile.TemporaryDirectory() as directory:
            api=Workbench(directory)
            with self.assertRaises(ValueError):
                api.status("../outside")
            folder=Path(directory,"abcdef012345");folder.mkdir()
            (folder/"job.json").write_text('{"id":"abcdef012345","status":"success"}',encoding="utf-8")
            (folder/"result.json").write_text('{"rows":5}',encoding="utf-8")
            (folder/"request.json").write_text('{"credential":"private"}',encoding="utf-8")
            result=api.receipt("abcdef012345")
            self.assertEqual(result["result"],{"rows":5})
            self.assertEqual([item["path"] for item in result["artifacts"]],["result.json"])
            self.assertEqual(len(result["artifacts"][0]["sha256"]),64)

    def test_maintenance_reports_missing_model_artifacts(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);model=root/"mlruns"/"experiment"/"run"
            (model/"tags").mkdir(parents=True)
            (model/"tags"/"model_id").write_text("ols",encoding="utf-8")
            (model/"meta.yaml").write_text("status: 3\nstart_time: 1760000000000\n",encoding="utf-8")
            self.assertEqual(review_models(root=root)["models"][0]["status"],"review_artifacts")


if __name__ == "__main__":
    unittest.main()
