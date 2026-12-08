"""Multi-project stdio MCP adapter for codex_bridge.py. No shell, no arbitrary file paths."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import subprocess
import sys
import threading
import time

BRIDGE = Path(__file__).resolve().with_name("codex_bridge.py")
VERSION = json.loads((BRIDGE.parents[1] / "plugin.json").read_text())["version"]
OPS = "list start draft open synthesize wait send finish anchor recover tasks verify-open result cancel reconfirm archive restore replace-join execute decline progress stop reconcile".split()
FIELDS = {
    "synthesize": {"type":"boolean","description":"draft only: start first joint review when both drafts are sealed"},
    "auto_verify": {"type":"boolean","description":"execute only, explicit opt-in for this execution"},
    "wait_seconds": {"type":"integer","minimum":0,"maximum":90},
    "brief": {"type":"boolean"},
    "auto": {"type":"boolean","description":"verify-open only, requires task and expect_turn"},
    "expect_turn": {"type":"string","description":"Execution turn for automatic verify-open and its result"},
    "no_action": {"type":"boolean"},
    "report": {"type":"boolean"},
    "from_task": {"type":"string"},
    "verification_hash": {"type":"string"},
    "selection_id": {"type":"string"},
    "initial": {"type":"boolean"},
    "decision": {"type":"string","enum":["confirm","adjust"]},
    "plan_hash": {"type":"string"},
    "card_id": {"type":"string"},
    "turn": {"type":"string"},
    "revision": {"type":"string"},
    "pick": {"type":"boolean"},
    "all": {"type":"boolean"},
    "title": {"type":"string"},
    "action": {"type": "string", "enum": OPS},
    "cwd": {"type": "string", "description": "Absolute path to the active project directory"},
    "task": {"type": "string"},
    "thread": {"type": "string"},
    "body": {"type": "string"},
    "round": {"type": "integer"},
    "join": {"type": "boolean"},
    "disputed": {"type": "boolean"},
    "cursor": {"type": "string"},
    "end": {"type": "string"},
    "after": {"type": "string"},
    "issues": {"type": "boolean"},
    "toolSummary": {"type": "string"},
}


def tool_def(fixed=None):
    req = ["action"] if fixed is not None else ["action", "cwd"]
    desc = "Only on explicit /duo or /duo-check. Pass active workspace absolute path in cwd."
    if fixed is not None:
        desc = f"Only on explicit /duo or /duo-check. Fixed project: {fixed}"
    desc+=" Execution only on an explicit user choice in the direct final confirmation card. Never infer consent."
    return {
        "name": "duo_bridge",
        "description": desc,
        "inputSchema": {
            "type": "object",
            "properties": FIELDS,
            "required": req,
            "additionalProperties": False,
        },
    }


def resolve_project(a, fixed=None):
    raw = a.get("cwd")
    if fixed is not None:
        if raw is not None:
            if not isinstance(raw, str) or "\x00" in raw:
                raise ValueError("invalid cwd")
            p = Path(raw)
            if not p.is_absolute() or not p.is_dir() or p.resolve() != fixed:
                raise ValueError("cwd mismatch")
        return fixed
    if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
        raise ValueError("cwd required")
    p = Path(raw)
    if not p.is_absolute() or not p.is_dir():
        raise ValueError("cwd must be an existing absolute directory")
    resolved = p.resolve()
    if not resolved.is_dir() or resolved == resolved.parent:
        raise ValueError("invalid project directory")
    return resolved


def arguments(a):
    op = a["action"]
    if op not in OPS or set(a) - set(FIELDS):
        raise ValueError("unknown operation")
    for key, val in a.items():
        if type(val) != {"boolean": bool, "integer": int, "string": str}[FIELDS[key]["type"]]:
            raise ValueError("invalid type")
    args = [op]
    for field, allowed in (("synthesize",("draft",)),("auto_verify",("execute",)),("auto",("verify-open",)),
                           ("expect_turn",("verify-open","result")),("wait_seconds",("progress",)),("brief",("progress",))):
        if field in a and op not in allowed:
            raise ValueError(field)
    if op=="verify-open" and ("auto" in a or "expect_turn" in a):
        if not a.get("auto") or not a.get("task") or "expect_turn" not in a or {"end","report"} & a.keys():
            raise ValueError("automatic verification needs one task and execution turn")
        args.append("--auto")
    if "expect_turn" in a:
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}",a["expect_turn"]):
            raise ValueError("expect_turn")
        args.append("--expect-turn="+a["expect_turn"])
    if op=="tasks" and a.get("all"):args.append("--all")
    followup_fields={"from_task":16,"verification_hash":64,"selection_id":32}
    if "no_action" in a and op!="finish":
        raise ValueError("no_action requires finish")
    if "report" in a:
        if op!="verify-open" or not a.get("task") or "end" in a:
            raise ValueError("report requires verify-open with task")
        if a["report"]:
            args.append("--report")
    if set(a).intersection(followup_fields):
        if op!="start" or "title" in a or a.get("join"):
            raise ValueError("invalid follow-up target")
        for field,size in followup_fields.items():
            if not re.fullmatch(r"[a-f0-9]{%d}"%size,a.get(field,"")):
                raise ValueError(field)
            args.append("--"+field.replace("_","-")+"="+a[field])
        if "thread" in a:
            if not re.fullmatch("[a-f0-9-]{36}",a["thread"]):
                raise ValueError("thread")
            args.append(a["thread"])
    elif op=="start" and "title" in a:
        if "thread" in a or a.get("join") or not a["title"].strip():raise ValueError("title")
        args.append("--title="+a["title"])
    elif op == "start":
        t = a["thread"]
        if not re.fullmatch(r"new|[a-f0-9-]{36}", t):
            raise ValueError("thread")
        args.append(t)
        if a.get("join"):
            args += ["--join", "--parallel"]
    elif op not in ("list", "tasks") and (op != "verify-open" or "task" in a):
        if not re.fullmatch("[a-f0-9]{16}", a["task"]):
            raise ValueError("task")
        args.append(a["task"])
    if op in ("start", "draft", "send", "result", "replace-join"):
        if not a["body"].strip() or len(a["body"].encode()) > 1048576:
            raise ValueError("body")
    if op in ("execute","decline","stop","progress","reconcile"):
        fields={"action","cwd","task","toolSummary"}
        if op in ("execute","decline"):
            fields.update(["card_id","plan_hash"])
            if not re.fullmatch("[a-f0-9]{32}",a["card_id"]) or not re.fullmatch("[a-f0-9]{64}",a["plan_hash"]):
                raise ValueError("invalid confirmation")
            args+=["--card="+a["card_id"],"--plan-hash="+a["plan_hash"]]
        if op=="execute":
            fields.update(("decision","auto_verify"))
            if a.get("auto_verify"):args.append("--auto-verify")
            if a["decision"]=="adjust":
                fields.add("body")
                if not a["body"].strip() or len(a["body"])>16384:raise ValueError("invalid adjustment")
            elif a["decision"]!="confirm":raise ValueError("explicit decision required")
            args.append("--decision="+a["decision"])
        if op=="progress":
            fields.update(("wait_seconds","brief"))
            if "wait_seconds" in a:
                if not 0<=a["wait_seconds"]<=90:raise ValueError("wait_seconds")
                args.append("--wait-seconds="+str(a["wait_seconds"]))
            if a.get("brief"):args.append("--brief")
        if op=="stop":
            fields.add("turn")
            if not re.fullmatch("[a-zA-Z0-9_-]{1,128}",a["turn"]):raise ValueError("invalid turn")
            args.append("--turn="+a["turn"])
        if set(a)-fields:raise ValueError("unexpected execution field")
    if op=="replace-join":
        if not re.fullmatch("[a-f0-9]{24}",a["revision"]):raise ValueError("revision")
        args.append("--revision="+a["revision"])
    if op == "list" and a.get("cursor"):
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", a["cursor"]):
            raise ValueError("cursor")
        args.append("--cursor=" + a["cursor"])
    if op == "verify-open" and a.get("end"):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", a["end"]):
            raise ValueError("end")
        args.append("--end=" + a["end"])
    if op == "reconfirm" and a.get("after"):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", a["after"]):
            raise ValueError("after")
        args.append("--after=" + a["after"])
    if op=="wait" and a.get("initial"):args.append("--initial")
    if op == "wait":
        args += ["--side", "gemini", "--seconds", "90"]
    if op == "draft":
        args += ["--wait-open", "--wait-seconds", "90"]
    if op in ("send", "finish"):
        if a["round"] < 0:
            raise ValueError("round")
        args += ["--round", str(a["round"])]
    if op == "synthesize":
        args += ["--receipt"]
    if op == "send":
        if a.get("join"):
            args += ["--join"]
        else:
            args += ["--receipt", "--wait", "--wait-seconds", "90"]
    if op == "finish":
        if a.get("no_action"):
            if a.get("disputed"):
                raise ValueError("conflicting outcomes")
            args.append("--no-action")
        if a.get("disputed"):
            args += ["--disputed"]
        args += ["--wait-anchor", "--wait-seconds", "90"]
    if op == "result" and a.get("issues"):
        args.append("--issues")
    return args


def call(a, fixed=None):
    # Only draft can opt in. A wait, even with initial=true, never sends a turn.
    value=invoke(a,fixed)
    if not (a["action"]=="draft" and a.get("synthesize") and isinstance(value,dict)
            and value.get("can_synthesize") and value.get("task")==a["task"]
            and value.get("status")=="review" and value.get("round")==0):
        return value
    # The bridge rechecks the task and conversation under the original task lock.
    receipt=invoke(dict(action="synthesize",task=a["task"],cwd=a.get("cwd",str(fixed))),fixed)
    if receipt.get("task")==a["task"] and receipt.get("pending")==1:
        if receipt.get("status")=="sending":
            return dict(value,status="synthesizing",can_synthesize=False)
        if receipt.get("switched_to_join"):
            return dict(receipt,discussion=value["discussion"])
    return receipt


def invoke(a, fixed=None):
    project = resolve_project(a, fixed)
    args = arguments(a)
    p = subprocess.Popen(
        [sys.executable, "-I", "-B", str(BRIDGE), *args],
        cwd=str(project),
        start_new_session=a["action"]=="execute",
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf8",
    )
    p.stdin.write(a.get("body", "") if a["action"] in ("execute","start", "draft", "send", "result", "replace-join") else "")
    p.stdin.close()
    first = p.stdout.readline()
    if not first:
        p.wait()
        raise ValueError("no receipt; inspect tasks before retry")
    # Initial dispatch emits a receipt before generation. Reap without blocking input.
    def drain():
        p.stdout.read()
        p.stdout.close()
        p.wait()

    threading.Thread(target=drain, daemon=True).start()
    return json.loads(first)


def options(value):
    rows={"新建对话":dict(status="selected",thread="new",join=False)}
    for i,row in enumerate(value["choices"],1):
        if row["status"] not in ("idle","notLoaded"):continue
        rows[f"{i}. {row['label']}"]=dict(status="selected",thread=row["id"],
            join=False)
    if value.get("more"):rows["查看更多"]=dict(status="more",cursor=value["more"])
    rows["取消"]=dict(status="cancelled")
    return rows


def result_for(value):
    return dict(content=[dict(type="text",text=json.dumps(value,ensure_ascii=False))],
                isError=isinstance(value,dict) and value.get("status")=="BLOCKED")


def serve(fixed=None):
    tool = tool_def(fixed)
    forms=False
    output=threading.Lock()

    def respond(rid,response):
        with output:
            print(json.dumps(dict(jsonrpc="2.0",id=rid,**response),ensure_ascii=False),flush=True)

    def poll(rid,args):
        try:
            response={"result":result_for(call(args,fixed))}
        except (KeyError,ValueError,TypeError,OSError) as exc:
            response={"error":{"code":-32602,"message":str(exc)[:160]}}
        respond(rid,response)

    # A long progress read must not stall a stop request on this MCP connection.
    pool=ThreadPoolExecutor(max_workers=2)
    for line in sys.stdin:
        req = {}
        try:
            req = json.loads(line)
            if "id" not in req or "method" not in req:
                continue
            method = req["method"]
            if method == "initialize":
                version = req["params"]["protocolVersion"]
                if version not in ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"):
                    version = "2025-06-18"
                cap=req["params"].get("capabilities",{}).get("elicitation")
                forms=version in ("2025-06-18","2025-11-25") and isinstance(cap,dict) and (not cap or isinstance(cap.get("form"),dict))
                result = dict(
                    protocolVersion=version,
                    capabilities={"tools": {}},
                    serverInfo=dict(name="agy-duo", version=VERSION),
                )
            elif method == "tools/list":
                result = {"tools": [tool]}
            elif method == "tools/call" and req["params"]["name"] == tool["name"]:
                a=req["params"]["arguments"]
                if isinstance(a,dict) and a.get("action")=="progress" and a.get("wait_seconds"):
                    pool.submit(poll,req["id"],a)
                    continue
                start=time.monotonic()
                value=call(a,fixed)
                if isinstance(value,dict) and value.get("status")=="choose" and "choices" in value:
                    value["list_ms"]=round((time.monotonic()-start)*1000)
                    value["client_declares_form"]=forms
                    value["selection_ui"]="native"
                    if a.get("pick") or a["action"]=="start":
                        value=dict(status="choose", options=options(value), client_declares_form=forms,
                                   selection_ui="native",list_ms=value["list_ms"],reason=value.get("reason"),
                                   unavailable=[r["label"] for r in value["choices"] if r["status"] not in ("idle","notLoaded")])
                result=result_for(value)
            elif method == "ping":
                result = {}
            else:
                raise ValueError("unsupported method")
            response = {"result": result}
        except (KeyError, ValueError, TypeError, OSError) as e:
            response = {"error": {"code": -32602, "message": str(e)[:160]}}
        respond(req.get("id") if isinstance(req,dict) else None,response)
    pool.shutdown()


if __name__ == "__main__":
    if len(sys.argv) == 1:
        serve(None)
    elif len(sys.argv) == 2 and Path(sys.argv[1]).is_absolute() and Path(sys.argv[1]).is_dir():
        serve(Path(sys.argv[1]).resolve())
    else:
        sys.exit("Usage: mcp_server.py [optional_fixed_project_dir]")
