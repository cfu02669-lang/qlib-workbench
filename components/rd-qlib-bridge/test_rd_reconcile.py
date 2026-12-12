import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
import rd_reconcile as rr

RUN = 'astra_guarded_20261206_234415_2c9a31'
PDF = b'%PDF-1.7\n' + b'/Type /Page\n' * 4 + b' ' * 10000 + b'\n%%EOF\n'

class ReconcileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.runs = self.root / 'runs'
        run = self.runs / RUN
        run.mkdir(parents=True)
        self.receipt = run / 'workflow_receipt.json'
        self.proof = {'at': '2026-12-06T15:44:12+00:00', 'status': 'blocked',
                      'orders': False, 'local_feedback_to_model': False,
                      'candidates': {}, 'quota_preflight': {}}
        self.save()
        self.pdf = rr.report_path(self.root, RUN)

    def save(self):
        self.receipt.write_text(json.dumps(self.proof), encoding='utf-8')

    def read(self):
        return rr.inspect(self.root, RUN)

    def test_repeat_repair_does_not_render_twice(self):
        render = Mock(side_effect=lambda root, run, path: path.write_bytes(PDF))
        first = rr.repair(self.root, RUN, render)
        second = rr.repair(self.root, RUN, render)
        self.assertEqual(first['recovery'], 'rendered_from_existing_receipt')
        self.assertEqual(first['sha256'], second['sha256'])
        self.assertEqual(second['delivery'], 'not_checked')
        self.assertFalse(second['may_rerun_research'])
        render.assert_called_once()

    def test_writer_unreconciled(self):
        lock = self.runs / '.astra_guarded.lock'
        lock.write_text('old-or-active', encoding='ascii')
        render = Mock()
        self.assertEqual(rr.repair(self.root, RUN, render)['state'], 'writer_unreconciled')
        render.assert_not_called()
        self.assertTrue(lock.exists())

    def test_missing_receipt(self):
        self.receipt.unlink()
        self.assertEqual(self.read()['state'], 'receipt_missing')

    def test_unfinished_receipt(self):
        self.proof.pop('status')
        self.save()
        self.assertEqual(self.read()['state'], 'receipt_not_terminal')

    def test_invalid_authorization_receipt(self):
        self.proof['local_feedback_to_model'] = True
        self.save()
        self.assertEqual(self.read()['state'], 'invalid_receipt')

    def test_invalid_pdf_is_preserved(self):
        self.pdf.parent.mkdir()
        self.pdf.write_bytes(b'broken')
        render = Mock()
        self.assertEqual(rr.repair(self.root, RUN, render)['state'], 'pdf_invalid_preserved')
        render.assert_not_called()
        self.assertEqual(self.pdf.read_bytes(), b'broken')

    def test_receipt_change_during_render_blocks_publication(self):
        def mutate(root, run, path):
            path.write_bytes(PDF)
            self.proof['status'] = 'blocked_daru_admission'
            self.save()
        self.assertEqual(rr.repair(self.root, RUN, mutate)['recovery'], 'evidence_changed_no_publish')
        self.assertFalse(self.pdf.exists())

    def test_concurrent_existing_report_is_not_overwritten(self):
        def race(root, run, path):
            path.write_bytes(PDF + b'\n')
            self.pdf.write_bytes(PDF)
        self.assertEqual(rr.repair(self.root, RUN, race)['recovery'], 'evidence_changed_no_publish')
        self.assertEqual(self.pdf.read_bytes(), PDF)

    def test_renderer_invalid_output_does_not_publish(self):
        with self.assertRaises(ValueError):
            rr.repair(self.root, RUN, lambda root, run, path: path.write_bytes(b'broken'))
        self.assertFalse(self.pdf.exists())

    def test_traversal_refused(self):
        with self.assertRaises(ValueError):
            rr.inspect(self.root, '../runs')

if __name__ == '__main__':
    unittest.main()
