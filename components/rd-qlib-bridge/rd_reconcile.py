"""Reconcile guarded research evidence locally. Never starts research or delivers files."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RUN_ID = re.compile(r'astra_guarded_[0-9]{8}_[0-9]{6}_[0-9a-f]{6}')
TERMINAL = {'blocked', 'no_new_candidate_replayed', 'blocked_daru_admission'}
MAX_RECEIPT = 1024 * 1024
MAX_PDF = 32 * 1024 * 1024

def entry(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
        raise ValueError('redirected_path')
    return info

def read_bounded(path, limit):
    info = entry(path)
    if info is None:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
        raise ValueError('unexpected_file_type_or_size')
    with path.open('rb') as file:
        data = file.read(limit + 1)
    if len(data) > limit:
        raise ValueError('unexpected_file_size')
    return data

def report_path(root, run_id):
    return root / 'reports' / f'RD_Qlib_Report_{run_id}.pdf'

def pdf_evidence(blob):
    pages = len(re.findall(rb'/Type\s*/Page\b', blob))
    if not blob.startswith(b'%PDF-') or not blob.rstrip().endswith(b'%%EOF') or pages < 4 or len(blob) < 10000:
        raise ValueError('invalid_pdf')
    return {'pages': pages, 'sha256': hashlib.sha256(blob).hexdigest()}

def inspect(root, run_id):
    if not RUN_ID.fullmatch(run_id):
        raise ValueError('invalid_run_id')
    out = {'run_id': run_id, 'delivery': 'not_checked', 'may_rerun_research': False}
    runs = root / 'runs'
    run = runs / run_id
    try:
        if entry(runs) is None:
            return dict(out, state='receipt_missing')
        if entry(runs / '.astra_guarded.lock') is not None:
            return dict(out, state='writer_unreconciled')
        if entry(run) is None:
            return dict(out, state='receipt_missing')
        raw = read_bounded(run / 'workflow_receipt.json', MAX_RECEIPT)
        if raw is None:
            return dict(out, state='receipt_missing')
        receipt = json.loads(raw)
        if not isinstance(receipt, dict):
            return dict(out, state='invalid_receipt')
        if receipt.get('status') not in TERMINAL:
            return dict(out, state='receipt_not_terminal')
        at = datetime.fromisoformat(receipt['at'])
        if at.tzinfo is None or receipt.get('orders') is not False or receipt.get('local_feedback_to_model') is not False:
            return dict(out, state='invalid_receipt')
        if not isinstance(receipt.get('candidates'), dict) or not isinstance(receipt.get('quota_preflight'), dict):
            return dict(out, state='invalid_receipt')
        out.update(receipt_status=receipt['status'], receipt_sha256=hashlib.sha256(raw).hexdigest())
    except (OSError, ValueError, TypeError, KeyError):
        return dict(out, state='invalid_receipt')
    try:
        entry(root / 'reports')
        pdf = read_bounded(report_path(root, run_id), MAX_PDF)
        if pdf is None:
            return dict(out, state='pdf_missing')
        return dict(out, state='pdf_present', **pdf_evidence(pdf))
    except (OSError, ValueError):
        return dict(out, state='pdf_invalid_preserved')

def render(root, run_id, destination):
    command = [sys.executable, '-B', str(root / 'rd_pdf_report.py'),
               '--output', str(destination), run_id]
    result = subprocess.run(command, capture_output=True, encoding='utf-8', timeout=120, check=True,
                            env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
    return json.loads(result.stdout)

def repair(root, run_id, renderer=render):
    initial = inspect(root, run_id)
    if initial['state'] != 'pdf_missing':
        return initial
    reports = root / 'reports'
    reports.mkdir(exist_ok=True)
    entry(reports)
    # Same filesystem staging: publication is atomic and cannot replace a prior report.
    with tempfile.TemporaryDirectory(prefix='.rd_report_recovery_', dir=reports) as work:
        stage = Path(work) / 'staged.pdf'
        renderer(root, run_id, stage)
        material = read_bounded(stage, MAX_PDF)
        if material is None:
            raise ValueError('renderer_missing_pdf')
        proof = pdf_evidence(material)
        current = inspect(root, run_id)
        if current != initial:
            return dict(current, recovery='evidence_changed_no_publish')
        try:
            report_path(root, run_id).hardlink_to(stage)
        except FileExistsError:
            return dict(inspect(root, run_id), recovery='existing_report_preserved')
    return dict(initial, state='pdf_present', recovery='rendered_from_existing_receipt', **proof)

def cli(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['inspect', 'repair-report'])
    parser.add_argument('run_id')
    args = parser.parse_args(argv)
    try:
        result = inspect(ROOT, args.run_id) if args.action == 'inspect' else repair(ROOT, args.run_id)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(json.dumps({'state': 'blocked', 'error_type': type(exc).__name__}))
        return 2
    print(json.dumps(result))
    return 0 if result['state'] in {'pdf_present', 'pdf_missing'} else 2

if __name__ == '__main__':
    raise SystemExit(cli())
