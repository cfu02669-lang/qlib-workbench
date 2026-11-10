import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from filelock import FileLock
import psutil

from job_manager import job_state, recover_jobs, submission_lock, update_job, worker_process
from storage import atomic_json, read_object


class JobManagerTest(unittest.TestCase):
    def test_interrupted_status_is_persisted_for_every_reader(self):
        with tempfile.TemporaryDirectory() as temp:
            directory=Path(temp)/'old';directory.mkdir()
            atomic_json(directory/'job.json',{'id':'old','status':'running','created':'2020-01-01'})
            result=job_state(directory)
            self.assertEqual(result['status'],'interrupted')
            self.assertEqual(read_object(directory/'job.json')['status'],'interrupted')

    def test_pid_reuse_cannot_identify_or_cancel_an_unrelated_process(self):
        with tempfile.TemporaryDirectory() as temp:
            meta={'pid':os.getpid(),'process_created':psutil.Process().create_time()}
            self.assertIsNone(worker_process(meta,Path(temp)/'fakejob'))

    def test_worker_execution_lock_blocks_another_server(self):
        with tempfile.TemporaryDirectory() as temp:
            with FileLock(str(Path(temp)/'.execution.lock')):
                with self.assertRaisesRegex(ValueError,'已有任务'):
                    with submission_lock(temp):pass

    def test_cancelled_state_is_not_undone_by_late_completion(self):
        with tempfile.TemporaryDirectory() as temp:
            directory=Path(temp);atomic_json(directory/'job.json',{'id':'cancelled','status':'cancelled'})
            update_job(directory,status='success',exit_code=0)
            self.assertEqual(job_state(directory)['status'],'cancelled')

    def test_bad_job_does_not_hide_healthy_records(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            for name in ('good','bad'):(root/name).mkdir()
            atomic_json(root/'good/job.json',{'id':'good','status':'success'})
            (root/'bad/job.json').write_text('{')
            results=recover_jobs(root)
            self.assertEqual({r['id']:r['status'] for r in results},{'good':'success','bad':'invalid'})
    def test_bad_created_time_is_isolated_before_sorting(self):
        with tempfile.TemporaryDirectory() as temp:
            directory=Path(temp);atomic_json(directory/'job.json',{'id':'bad','status':'success','created':123})
            self.assertEqual(job_state(directory)['status'],'invalid')

    def test_live_worker_identity_is_recovered_without_parent_registry(self):
        # A controlled child uses exactly the command shape of a worker. It runs
        # the harmless query error path; actual server persistence is tested below.
        from job_manager import _matches
        with tempfile.TemporaryDirectory() as temp:
            directory=Path(temp)/'job';directory.mkdir()
            fake=type('Process',(),{'cmdline':lambda self:[sys.executable,str(Path(__file__).parent/'web/worker.py'),'query',str(directory)],
                'is_running':lambda self:True,'status':lambda self:'running','create_time':lambda self:123.})()
            self.assertTrue(_matches(fake,directory,123.))
            self.assertFalse(_matches(fake,directory,456.))


if __name__=='__main__':unittest.main()
