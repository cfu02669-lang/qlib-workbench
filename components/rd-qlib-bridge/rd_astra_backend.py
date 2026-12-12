"""Quota-supervised structured Astra transport for the local RD bridge."""
import argparse
import json
import os
from pathlib import Path
import queue
import subprocess
import tempfile
import threading
import time
import research_supervisor as supervision

MODEL="gpt-6.2-astra"
MODES={"trend":"CTA trend-following","neutral":"statistical arbitrage / market-neutral"}
SCHEMA={"type":"object","properties":{"mode":{"type":"string","enum":list(MODES)},"expr":{"type":"string"},"direction":{"type":"integer","enum":[-1,1]}},"required":["mode","expr","direction"],"additionalProperties":False}

def proposal_prompt(mode):
    return ("Propose a single candidate for "+MODES[mode]+". Return JSON only, with mode "+mode+
        ", expr: a causal Qlib expression, and direction: 1 or -1. Allowed fields: "
        "$open, $close, $volume. Allowed operations + - * /, Abs and lag-only Ref, "
        "Mean, Std, Sum, Max, Min, Rank, EMA. Windows 2 to 252 (Ref lags 1 to 252); "
        "no leads, sum of nested lookbacks at most 252. Target a few days to a few weeks. "
        "Do not use any tools, workspace context, or previous turn data.")

class Wire:
    def __init__(self, exe, home, cwd):
        safe_keys={"SYSTEMROOT","WINDIR","PATH","PATHEXT","COMSPEC","USERPROFILE",
                   "LOCALAPPDATA","APPDATA","TEMP","TMP","HOMEDRIVE","HOMEPATH",
                   "SSL_CERT_FILE","SSL_CERT_DIR"}
        env={k:v for k,v in os.environ.items() if k.upper() in safe_keys}
        env["CODEX_HOME"]=str(home)
        args=[str(exe),"app-server","--listen","stdio://","-c",'model_provider="openai"',
              "-c","analytics.enabled=false","-c","project_doc_max_bytes=0","-c","features.apps=false","-c",'permissions.rd_research_min.filesystem={":minimal"="read"}',"-c","permissions.rd_research_min.network.enabled=false","-c",'default_permissions="rd_research_min"']
        self.p=subprocess.Popen(args,cwd=cwd,env=env,stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,encoding="utf-8",text=True)
        self.q=queue.Queue()
        self.i=0
        def read():
            for line in self.p.stdout:
                try:
                    self.q.put(json.loads(line))
                except ValueError:
                    pass
            self.q.put(None)
        self.reader = threading.Thread(target=read,daemon=True)
        self.reader.start()
    def send(self,method,params=None,notification=False):
        msg={"method":method}
        if params is not None:msg["params"]=params
        if not notification:
            self.i+=1
            msg["id"]=self.i
        self.p.stdin.write(json.dumps(msg)+"\n")
        self.p.stdin.flush()
        return msg.get("id")
    def receive(self,seconds):
        x=self.q.get(timeout=max(.002,seconds))
        if not isinstance(x,dict):
            raise RuntimeError("Codex connection closed")
        return x
    def close(self):
        if self.p.poll() is None:
            self.p.terminate()
            try:self.p.wait(timeout=4)
            except subprocess.TimeoutExpired:self.p.kill();self.p.wait(timeout=4)
        self.reader.join(timeout=2)
        if self.p.stdin:
            self.p.stdin.close()
        if not self.reader.is_alive() and self.p.stdout:
            self.p.stdout.close()

def wait_reply(w,n,handle=lambda event:None, timeout=12):
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        try:
            event=w.receive(deadline-time.monotonic())
        except queue.Empty as exc:
            raise TimeoutError("No Codex RPC reply") from exc
        if event.get("id")==n and "method" not in event:
            if "error" in event:
                raise RuntimeError("Codex RPC failed: "+str(event["error"].get("code")))
            return event.get("result",{})
        handle(event)
    raise TimeoutError("No Codex RPC reply")

def get(w,method,params=None):
    return wait_reply(w,w.send(method,params))

def start(w):
    get(w,"initialize",{"clientInfo":{"name":"rd_qlib_astra","version":"1.0.0"},"capabilities":{"experimentalApi":True}})
    w.send("initialized",notification=True)

def metadata(w, classify):
    roster=get(w,"model/list",{"limit":100,"includeHidden":False})
    names={x.get("model") or x.get("id") for x in roster.get("data",[])}
    limits=classify(get(w,"account/rateLimits/read"))
    return {"model_found":MODEL in names,"quota":limits}

def structured_turn(w, classify, cwd, prompt, schema):
    """Send one explicit input in an isolated context under the existing quota gate."""
    m=metadata(w,classify)
    if not m["model_found"] or not m["quota"]["allow"]:
        raise RuntimeError("Model unavailable" if not m["model_found"] else "Quota closed: " + m["quota"]["reason"])
    cfg={"cwd":str(cwd),"model":MODEL,"ephemeral":True,"approvalPolicy":"never","permissions":"rd_research_min"}
    session=get(w,"thread/start",cfg)
    if session.get("instructionSources") or session.get("model",MODEL)!=MODEL:
        raise RuntimeError("Unexpected instructions or model in new context")
    thread=session.get("thread",{})
    if thread.get("ephemeral") is not True:
        raise RuntimeError("No ephemeral thread")
    tid=thread["id"]
    if not classify(get(w,"account/rateLimits/read"))["allow"]:
        raise RuntimeError("Quota closed at launch")
    args={"threadId":tid,"input":[{"type":"text","text":prompt}],
        "model":MODEL,"approvalPolicy":"never","outputSchema":schema}
    turn=None
    finished=None
    stopped=None
    output=None
    def handle(e):
        nonlocal turn, finished, stopped, output
        p=e.get("params") or {}
        method=e.get("method")
        if method=="account/rateLimits/updated":
            decision=classify(p)
            if not decision["allow"]:
                stopped=stopped or decision["reason"]
        if p.get("threadId")!=tid:
            return
        if method=="turn/started":
            turn=turn or p.get("turn",{}).get("id")
        if method=="item/completed":
            i=p.get("item",{})
            if p.get("turnId")==turn and i.get("type")=="agentMessage":
                output=i.get("text")
        if method=="turn/completed" and p.get("turn",{}).get("id")==turn:
            finished=p["turn"].get("status")
    def cancel():
        if not turn or finished:
            return
        wait_reply(w,w.send("turn/interrupt",{"threadId":tid,"turnId":turn}),handle,timeout=5)
        deadline=time.monotonic()+5
        while finished is None and time.monotonic()<deadline:
            handle(w.receive(deadline-time.monotonic()))
        if finished!="interrupted":
            raise RuntimeError("Interruption not confirmed by Codex")
    try:
        r=wait_reply(w,w.send("turn/start",args),handle)
        turn=r.get("turn",{}).get("id")
        if not turn:
            raise RuntimeError("Missing turn identifier")
        deadline=time.monotonic()+180
        refresh=time.monotonic()+6
        check=None
        check_deadline=None
        while not stopped and not finished and time.monotonic()<deadline:
            now=time.monotonic()
            if check is None and now>=refresh:
                check=w.send("account/rateLimits/read")
                check_deadline=now+5
            if check is not None and now>=check_deadline:
                stopped="quota_reply_timeout"
                break
            try:e=w.receive(min(.25,deadline-now))
            except queue.Empty:continue
            if check is not None and e.get("id")==check and "method" not in e:
                check=None;refresh=time.monotonic()+6
                d=classify(e.get("result"))
                if not d["allow"]:stopped=d["reason"]
            else:
                handle(e)
        if stopped or finished!="completed" or not output:
            raise RuntimeError(stopped or ("Astra turn ended: " + finished if finished else "Astra decision timeout after 180 seconds"))
        return json.loads(output)
    except BaseException:
        cancel()
        raise


def proposal(w, classify, cwd, mode):
    """Legacy independent proposal with no feedback."""
    data = structured_turn(w,classify,cwd,proposal_prompt(mode),SCHEMA)
    if (not isinstance(data,dict) or set(data)!=set(SCHEMA["required"]) or data["mode"]!=mode
        or type(data["direction"]) is not int or data["direction"] not in (-1,1)
        or not isinstance(data["expr"],str) or len(data["expr"])>320):
        raise ValueError("Structured candidate is invalid")
    return data


def mock_test(classify):
    class Mock:
        def __init__(s, stop):
            s.inbox=queue.Queue(); s.i=0; s.stop=stop; s.interrupted=False
        def send(s,m,p=None,notification=False):
            if notification:return
            s.i+=1
            def lim(u):
                return {"rateLimits":{"limitId":"codex",
                    "primary":{"windowDurationMins":300,"usedPercent":u,"resetsAt":time.time()+600},
                    "secondary":{"windowDurationMins":10080,"usedPercent":u,"resetsAt":time.time()+600}}}
            events=[]
            if m=="model/list":r={"data":[{"model":MODEL}]}
            elif m=="account/rateLimits/read":r=lim(5)
            elif m=="thread/start":r={"thread":{"id":"th","ephemeral":True}}
            elif m=="turn/start":
                assert p["model"]==MODEL and p["input"][0]["text"]==proposal_prompt("trend")
                r={"turn":{"id":"tt"}}
                if s.stop:events=[{"method":"account/rateLimits/updated","params":lim(70)}]
                else:events=[
                    {"method":"item/completed","params":{"threadId":"th","turnId":"tt","item":{"type":"agentMessage","text":json.dumps({"mode":"trend","expr":"$close","direction":1})}}},
                    {"method":"turn/completed","params":{"threadId":"th","turn":{"id":"tt","status":"completed"}}}]
            elif m=="turn/interrupt":
                assert p=={"threadId":"th","turnId":"tt"}
                s.interrupted=True
                r={}
                events=[{"method":"turn/completed","params":{"threadId":"th","turn":{"id":"tt","status":"interrupted"}}}]
            else:r={}
            s.inbox.put({"id":s.i,"result":r})
            for e in events:s.inbox.put(e)
            return s.i
        def receive(s,t):return s.inbox.get(timeout=t)
    assert proposal(Mock(False),classify,Path("."),"trend")["mode"]=="trend"
    w=Mock(True)
    try:proposal(w,classify,Path("."),"trend")
    except RuntimeError as exc:
        assert str(exc)=="weekly_at_or_above_70pct" and w.interrupted
    else:raise AssertionError("Threshold failed to interrupt")
    print("PASS: zero-feedback proposal and exact RPC interrupt acknowledgement in mock")

def main():
    a=argparse.ArgumentParser()
    modes=a.add_mutually_exclusive_group(required=True)
    modes.add_argument("--self-test",action="store_true")
    modes.add_argument("--check",action="store_true")
    o=a.parse_args()
    gate=supervision.load_gate()["quota_gate"]
    if o.self_test:
        mock_test(gate)
        return
    with tempfile.TemporaryDirectory(prefix="rd_astra_blank_") as d:
        w=Wire(supervision.EXE,Path.home()/".codex",d)
        try:
            start(w)
            print(json.dumps(metadata(w,gate)))
        finally:w.close()

if __name__=="__main__":
    main()
