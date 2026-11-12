"""Persistent worker identity and process-wide execution exclusion."""
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import os
import threading
import time

from filelock import FileLock, Timeout
import psutil

from storage import atomic_json, note_issue, read_object

ACTIVE = ('running', 'starting')


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def update_job(directory, **changes):
    directory = Path(directory)
    with FileLock(str(directory / '.state.lock'), timeout=10):
        meta = read_object(directory / 'job.json')
        # A late worker completion must never undo an acknowledged cancellation.
        if meta.get('status') == 'cancelled' and changes.get('status') in ('running', 'success', 'failed'):
            changes.pop('status', None)
        meta.update(changes)
        atomic_json(directory / 'job.json', meta)
        return meta


def _matches(process, directory, created=None):
    try:
        if created is not None and abs(process.create_time() - float(created)) > .1:
            return False
        command = process.cmdline()
        worker = Path(__file__).resolve().parent / 'web/worker.py'
        return (len(command) >= 4 and Path(command[1]).resolve() == worker
                and Path(command[-1]).resolve() == Path(directory).resolve()
                and process.is_running() and process.status() != psutil.STATUS_ZOMBIE)
    except (psutil.Error, OSError, ValueError, TypeError):
        return False


def worker_process(meta, directory):
    try:
        process = psutil.Process(int(meta['pid']))
        return process if _matches(process, directory, meta.get('process_created')) else None
    except (KeyError, TypeError, ValueError, psutil.Error):
        return None


def recover_jobs(jobs):
    """Adopt old workers by exact script/job-directory match, never by PID alone."""
    jobs = Path(jobs)
    candidates = {}
    for path in jobs.glob('*/job.json'):
        try:
            meta = read_object(path)
            if meta.get('status') in ACTIVE and not worker_process(meta, path.parent):
                candidates[path.parent.resolve()] = meta
        except (OSError, ValueError, TypeError) as error:
            note_issue(path, error)
    if candidates:
        for process in psutil.process_iter():
            for directory in list(candidates):
                if _matches(process, directory):
                    update_job(directory, pid=process.pid, process_created=process.create_time(),
                               status='running', recovered_at=now())
                    candidates.pop(directory)
    return [job_state(path.parent) for path in jobs.glob('*/job.json')]


def job_state(directory):
    directory = Path(directory)
    path = directory / 'job.json'
    try:
        meta = read_object(path)
        progress_path=directory/'progress.json'
        if progress_path.exists():
            try:meta['progress']=read_object(progress_path)
            except (OSError,ValueError,TypeError):pass
        if not isinstance(meta.get('status'), str):
            raise ValueError('任务状态无效')
        if meta.get('created') is not None and not isinstance(meta['created'], str):
            raise ValueError('任务创建时间无效')
        if meta.get('status') in ACTIVE and not worker_process(meta, directory):
            # Protect the short gap between creating the request and worker startup.
            if meta.get('spawn_pending') and time.time() - path.stat().st_mtime < 15:
                return meta
            status = 'interrupted'
            if (directory / 'result.json').is_file():
                try:
                    read_object(directory / 'result.json')
                    status = 'success'
                except (OSError, ValueError, TypeError):
                    pass
            meta = update_job(directory, status=status, finished_at=now(), spawn_pending=False)
        return meta
    except (OSError, ValueError, TypeError) as error:
        note_issue(path, error)
        return {'id': directory.name, 'status': 'invalid', 'kind': 'unknown',
                'created': '', 'error': str(error)}


@contextmanager
def submission_lock(jobs):
    lock = FileLock(str(Path(jobs) / '.submission.lock'), timeout=0)
    try:
        lock.acquire()
    except Timeout:
        raise ValueError('正在提交任务，请稍后重试') from None
    try:
        execution = FileLock(str(Path(jobs) / '.execution.lock'), timeout=0)
        try:
            execution.acquire()
        except Timeout:
            raise ValueError('已有任务运行，请完成或停止后再启动') from None
        execution.release()
        states = recover_jobs(jobs)
        if any(meta.get('status') in ACTIVE for meta in states):
            raise ValueError('已有任务运行，请完成或停止后再启动')
        yield
    finally:
        lock.release()


@contextmanager
def managed_worker(directory):
    directory = Path(directory)
    execution = FileLock(str(directory.parent / '.execution.lock'), timeout=0)
    try:
        execution.acquire()
    except Timeout:
        update_job(directory, status='failed', exit_code=1, error='已有其他worker持有执行锁', finished_at=now())
        raise RuntimeError('已有任务执行，拒绝并发启动') from None
    stop = threading.Event()
    process = psutil.Process(os.getpid())
    update_job(directory, pid=process.pid, process_created=process.create_time(),
               heartbeat=now(), status='running', spawn_pending=False)

    def beat():
        while not stop.wait(2):
            try:
                update_job(directory, heartbeat=now())
            except (OSError, ValueError, TypeError):
                return

    heartbeat = threading.Thread(target=beat, daemon=True)
    heartbeat.start()
    try:
        yield
    except BaseException as error:
        update_job(directory, status='failed', exit_code=1, error=str(error)[:1000], finished_at=now())
        raise
    else:
        update_job(directory, status='success', exit_code=0, finished_at=now())
    finally:
        stop.set()
        heartbeat.join(timeout=3)
        execution.release()


def cancel_job(directory):
    directory = Path(directory)
    meta = job_state(directory)
    process = worker_process(meta, directory)
    if process is None:
        raise ValueError('任务已结束或进程身份无法确认')
    update_job(directory, status='cancelled', finished_at=now(), spawn_pending=False)
    # Stop only the verified worker and its descendants, including after server restart.
    children = process.children(recursive=True)
    for child in reversed(children):
        try:
            child.terminate()
        except psutil.NoSuchProcess:
            pass
    try:
        process.terminate()
    except psutil.NoSuchProcess:
        pass
    _, alive = psutil.wait_procs(children + [process], timeout=3)
    for remaining in alive:
        try:
            remaining.kill()
        except psutil.NoSuchProcess:
            pass
    return job_state(directory)
