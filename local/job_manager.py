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
MAX_QUERY_SLOTS = 2


class JobBusy(ValueError):
    """The host is temporarily unable to admit another job."""


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def update_job(directory, *, _if_spawn_pending=False, **changes):
    directory = Path(directory)
    with FileLock(str(directory / '.state.lock'), timeout=10):
        meta = read_object(directory / 'job.json')
        old_status = meta.get('status')
        if _if_spawn_pending and not meta.get('spawn_pending'):
            return meta
        # A late worker completion must never undo an acknowledged cancellation.
        if meta.get('status') == 'cancelled' and changes.get('status') in ('running', 'success', 'failed'):
            changes.pop('status', None)
        meta.update(changes)
        atomic_json(directory / 'job.json', meta)
    if meta.get('tracker_enabled') and meta.get('status') != old_status and meta['status'] in (
            'success','failed','cancelled','interrupted'):
        from experiment_tracker import ExperimentTracker
        from sqlite3 import Error
        try:
            ExperimentTracker().terminal(directory.name,meta['kind'],meta['status'],
                                         exit_code=meta.get('exit_code'),error=meta.get('error'))
        except (OSError, Error) as error:
            note_issue(directory/'job.json',error)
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
    paths = [path for path in jobs.glob('*/job.json') if not path.parent.name.startswith('.prepare-')]
    for path in paths:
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
    return [job_state(path.parent) for path in paths]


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
                    outcome = read_object(directory / 'result.json')
                    if outcome.get('execution_status') == 'failed' or outcome.get('phase') == 'attention':
                        status = 'failed'
                    elif meta.get('kind') == 'binance_online':
                        if outcome.get('phase') == 'stopped':
                            status = 'cancelled' if (directory / 'stop.json').exists() else 'success'
                    elif outcome:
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
def submission_lock(jobs, *, query=False):
    lock = FileLock(str(Path(jobs) / '.submission.lock'), timeout=0)
    try:
        lock.acquire()
    except Timeout:
        raise JobBusy('正在提交任务，请稍后重试') from None
    try:
        execution = FileLock(str(Path(jobs) / '.execution.lock'), timeout=0)
        try:
            execution.acquire()
        except Timeout:
            raise JobBusy('已有任务运行，请完成或停止后再启动') from None
        execution.release()
        states = recover_jobs(jobs)
        active = [meta for meta in states if meta.get('status') in ACTIVE]
        if query:
            if any(meta.get('read_slot') not in range(MAX_QUERY_SLOTS) for meta in active):
                raise JobBusy('已有独占任务运行，行情查询等待')
            used = {meta['read_slot'] for meta in active}
            for slot in range(MAX_QUERY_SLOTS):
                if slot in used:
                    continue
                reservation = FileLock(str(Path(jobs) / f'.query-{slot}.lock'), timeout=0)
                try:
                    reservation.acquire()
                except Timeout:
                    continue
                reservation.release()
                yield slot
                break
            else:
                raise JobBusy('行情查询槽已满')
        else:
            if active:
                raise JobBusy('已有任务运行，请完成或停止后再启动')
            for slot in range(MAX_QUERY_SLOTS):
                reservation = FileLock(str(Path(jobs) / f'.query-{slot}.lock'), timeout=0)
                try:
                    reservation.acquire()
                except Timeout:
                    raise JobBusy('行情查询仍在结束，请稍后重试') from None
                reservation.release()
            yield None
    finally:
        lock.release()


@contextmanager
def managed_worker(directory):
    directory = Path(directory)
    meta = read_object(directory / 'job.json')
    slot = meta.get('read_slot')
    shared = meta.get('kind') == 'query' or (meta.get('kind')=='strategy_validation' and meta.get('resource_class')=='research')
    lock = f'.query-{slot}.lock' if shared and type(slot) is int and slot in range(MAX_QUERY_SLOTS) else '.execution.lock'
    execution = FileLock(str(directory.parent / lock), timeout=0)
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
    if meta.get('kind')=='binance_online':
        atomic_json(directory/'stop.json',{'requested_at':now()})
        atomic_json(directory/'progress.json',{'stage':'stopping','title':'在线任务正在安全停止',
                    'detail':'核对在途订单、撤销本任务挂单，并按启动时选择处理仓位','updated_at':now()})
        return update_job(directory,stop_requested=True)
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
