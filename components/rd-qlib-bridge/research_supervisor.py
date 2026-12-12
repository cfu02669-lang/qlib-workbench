"""Quota supervisor for the existing RD-Agent / Qlib bridge. No model calls."""
import argparse
import json
import os
from pathlib import Path
import queue
import sys
import time

HERE = Path(__file__).resolve().parent
GATE = Path(r"D:\Qlib研究续算_20261127\cta_neutral_research\supervision_20261204\quota_gate.py")
EXE = Path(r"D:\Qlib研究续算_20261127\rdagent_alpha38\codex_cli\package\vendor\x86_64-pc-windows-msvc\bin\codex.exe")

def load_gate():
    import runpy
    return runpy.run_path(str(GATE))

def guard_trial(worker, events, snapshot, classify, save, tick=1.0, refresh=12.0):
    """Worker is already created but must not run until start() is called.
    A worker must guarantee interrupt() cancels the active model turn, not only its frontend.
    Only full authoritative read replies refresh freshness. A partial update may veto.
    """
    def verify():
        try:
            decision = classify(snapshot())
        except Exception:
            return {"allow": False, "reason": "quota_read_failed"}
        return decision

    decision = verify()
    save(decision)
    if not decision.get("allow"):
        return decision
    try:
        next_refresh = time.monotonic() + refresh
        worker.start()
        while True:
            wait = min(tick, max(0.0, next_refresh-time.monotonic()))
            try:
                message = events.get(timeout=wait)
            except queue.Empty:
                message = None
            if message is not None:
                if message.get("method") == "account/rateLimits/updated":
                    candidate = classify(message.get("params"))
                    if not candidate.get("allow"):
                        decision = candidate
                        break
                elif message.get("method") == "transport/disconnected":
                    decision = {"allow": False, "reason": "quota_stream_disconnected"}
                    break
            if time.monotonic() >= next_refresh:
                decision = verify()
                if not decision.get("allow"):
                    break
                next_refresh = time.monotonic() + refresh
            if worker.done():
                return {"allow": True, "reason": "trial_completed"}
    except BaseException:
        worker.interrupt()
        raise
    worker.interrupt()
    save(decision)
    return decision

def offline_test(classify):
    class Worker:
        def __init__(self):
            self.started = self.stopped = False
        def start(self):
            self.started = True
        def done(self):
            return False
        def interrupt(self):
            self.stopped = True

    def limits(h=20, w=20, offset=600):
        def win(period, used):
            return {"windowDurationMins": period, "usedPercent": used, "resetsAt": time.time()+offset}
        return {"rateLimits": {"limitId": "codex", "primary": win(300,h), "secondary": win(10080,w)}}

    def simulate(initial, message=None, next_result=None):
        w, q, log = Worker(), queue.Queue(), []
        if message is not None:
            q.put(message)
        results = iter([initial, next_result])
        result = guard_trial(w, q, lambda: next(results), classify, log.append, tick=.005, refresh=.01)
        assert bool(log) and log[-1] == result
        return w, result

    for item in [limits(70,20), limits(20,70), limits(offset=-1), {}]:
        w, res = simulate(item)
        assert not w.started and not res["allow"]
    for msg, reason in [
        ({"method":"account/rateLimits/updated", "params":limits(70,70)}, "weekly_at_or_above_70pct"),
        ({"method":"account/rateLimits/updated", "params":limits(70,19)}, "five_hour_at_or_above_70pct"),
        ({"method":"account/rateLimits/updated", "params":{}}, "meter_not_confirmed"),
        ({"method":"transport/disconnected"}, "quota_stream_disconnected"),
    ]:
        w, res = simulate(limits(), msg)
        assert w.started and w.stopped and res["reason"] == reason, res
    w, res = simulate(limits(), next_result=limits(20,90))
    assert w.started and w.stopped and res["reason"] == "weekly_at_or_above_70pct"
    print("PASS: blocked start; weekly priority; threshold notifications; missing meters; disconnect; periodic refresh.")

def main():
    p = argparse.ArgumentParser(description=__doc__)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--self-test", action="store_true")
    mode.add_argument("--check", action="store_true", help="Read current quota only; do not call a model.")
    p.add_argument("--codex-exe", type=Path, default=EXE)
    p.add_argument("--codex-home", type=Path, default=Path.home()/".codex")
    a = p.parse_args()
    gate = load_gate()
    if a.self_test:
        offline_test(gate["quota_gate"])
        return 0
    result = gate["probe"](str(a.codex_exe), str(a.codex_home))
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("allow") else 2

if __name__ == "__main__":
    sys.exit(main())
