#!/usr/bin/env python3
"""One-shot Antigravity ↔ Codex review helper. Python 3.9+, standard library."""
import argparse
import contextlib
import datetime as dt
import fcntl
import hashlib
import itertools
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import stat
import sys
import tempfile
import time
import uuid

PLUGIN = Path(__file__).resolve().parents[1]
VERSION = json.loads((PLUGIN / "plugin.json").read_text())["version"]
RUNTIME_FILE = PLUGIN / "runtime.json"
RUNTIME = json.loads(RUNTIME_FILE.read_text()) if RUNTIME_FILE.exists() else {}

def codex_home():
    return Path(RUNTIME.get("codex_home") or os.getenv("CODEX_HOME") or Path.home()/".codex")

DEFAULT_ROOT = Path.home()/".local/share/agy-duo/sessions"
ROOT = DEFAULT_ROOT
CWD = Path.cwd().resolve()
LOCKED = {"waiting_join", "answering", "finalizing", "drafting", "review", "candidate", "sending", "interrupted"}
BUSY=LOCKED | {"dispatching","executing"}
class Blocked(Exception):
    pass

def need(ok, message):
    if not ok:
        raise Blocked(message)

def emit(x):
    print(json.dumps(x, ensure_ascii=False), flush=True)

def now():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")

def atomic(path, text, once=False):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf8", delete=False) as f:
        tmp = Path(f.name)
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    try:
        if once:
            try:
                os.link(tmp, path)
            except FileExistsError:
                need(path.read_text()==text, "已封存，不能覆盖初稿或既有轮次")
        else:
            os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)

@contextlib.contextmanager
def lock(name):
    with (ROOT/(name+".lock")).open("a") as f:
        deadline=time.monotonic()+(5 if name=="registry" else 0)
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic()>=deadline:
                    raise Blocked("桥接忙，请等待当前请求结束")
                time.sleep(0.05)
        yield

def states():
    for p in ROOT.glob("*/session.json"):
        yield json.loads(p.read_text())

def save(s, **kw):
    stamp = now()
    if "status" in kw:
        stage = kw["status"]
        index = kw.get("pending", kw.get("round", s.get("pending", 0)))
        s.setdefault("timings",{}).setdefault(f"{stage}.{index}",stamp)
    s.update(kw, updated=stamp)
    atomic(ROOT/s["task"]/"session.json",json.dumps(s, ensure_ascii=False, indent=2))

    if kw.get("status") in ("candidate","awaiting_execution","verified","issues","disputed","no_action","cancelled"):
        try:
            publish(s)
        except (OSError,ValueError,KeyError,Blocked) as exc:
            print("浏览副本更新失败，任务已保存："+str(exc),file=sys.stderr)


LEGACY_FOLLOWUP = ("以下事项来自上一轮任务验收，用户选择继续讨论。请结合原始目标、当前实际实现及验收证据，"
            "独立判断各项问题是否成立、是否值得调整，以及预期收益和实施代价。允许采纳、部分采纳、"
            "提出替代方案或维持现状。若确需调整，给出合适的实施方案及验证方式。"
            "本轮仅讨论，实施须经用户另行确认。\n\n【选中的验收材料及用户补充】\n")


def request_body(path, state):
    body = (path/"request.md").read_text()
    # The selection digest covers the original material, even in old prefixed files.
    if state.get("from_task") and body.startswith(LEGACY_FOLLOWUP):
        if state.get("selection_digest") != digest(body):
            return body.removeprefix(LEGACY_FOLLOWUP)
    return body


def request_subject(path, state, limit=None):
    body = request_body(path, state)
    if state.get("from_task"):
        body = re.sub(r"^\s*【(?:用户选中项|选中的验收材料及用户补充|用户补充|选中建议|用户选中的建议)】[：:]?\s*", "", body)
        if limit is not None:
            selected = re.split(r"\n\s*【", body, maxsplit=1)[0]
            return ("跟进 · " + " ".join(selected.split()))[:limit]
    if limit is None:
        return re.split(r"[。！？\n]",body.strip(),1)[0]
    return body[:limit]


def view_topic(src, state):
    draft=(src/"round0_gemini.md").read_text()
    heading=re.search(r"(?m)^#\s+([^\n]+)",draft)
    raw=heading.group(1) if heading else ""
    raw=re.sub(r"^(?:Gemini\s*)?(?:独立分析|独立初稿|讨论主题|初稿|主题)(?:[（(][^）)]*[）)])?\s*[：:]?\s*","",raw)
    if not raw.strip():
        raw=request_subject(src, state)
    return " ".join(re.sub(r"[^\w .+，、（）()—-]+"," ",raw).split())[:42].strip(" .") or "联合讨论"


def view_dir(parent,src,s):
    key=s["task"]
    date=dt.datetime.fromisoformat(s["created"]).date().isoformat()
    # A private marker keeps later updates attached to the same folder.
    for d in parent.glob(date+" · *"):
        marker=d/".task-id"
        if (not d.is_symlink() and marker.is_file() and not marker.is_symlink()
                and marker.read_text()==key):
            private_dir(d)
            return d
    base=f"{date} · {view_topic(src,s)}"
    for n in itertools.count(1):
        dest=parent/(base if n==1 else f"{base}（{n}）")
        try:
            dest.mkdir(mode=0o700)
        except FileExistsError:
            continue
        atomic(dest/".task-id",key,True)
        return dest


def publish(s):
    """Project a sealed discussion into a separate, user-visible Markdown folder."""
    key=s["task"]
    need(re.fullmatch("[a-f0-9]{16}",key),"任务标识无效")
    src=ROOT/key
    if not all((src/f"round0_{role}.md").is_file() for role in ("codex","gemini")):
        return
    parent = ROOT.parent / "logs"
    if ROOT == DEFAULT_ROOT and RUNTIME.get("logs"):
        parent = Path(RUNTIME["logs"])
    project=re.sub(r"[^\w.一-龥 -]+","_",Path(s["cwd"]).name).strip(". ")[:50] or "其他项目"
    for d in (parent,parent/project):
        private_dir(d)
    dest=view_dir(parent/project,src,s)
    def write(name,body):
        out=dest/name
        need(not out.is_symlink(),"浏览副本不能是链接")
        if out.exists() and out.read_text()==body:
            return
        atomic(out,body)
        out.chmod(0o400)
    write("01 讨论过程.md",discussion(src,s))
    for file,name in [("final_plan.md","02 最终方案.md"),("disputed_plan.md","02 争议记录.md"),("verification.md","03 验收报告.md")]:
        if (src/file).is_file():
            write(name,(src/file).read_text())
    return dest


def get(key):
    need(re.fullmatch("[a-f0-9]{16}", key or ""), "任务标识无效")
    p = ROOT/key
    need((p/"session.json").is_file(), "任务不存在")
    s = json.loads((p/"session.json").read_text())
    need(s["cwd"]==str(CWD) and s["task"]==key, "目录或任务不匹配")
    return p,s

def read_body(a):
    if getattr(a, "text", None) is not None:
        text = a.text.rstrip("\n")
        need(text.strip() and len(text.encode()) <= 2048, "短文本需非空且不超过 2048 字节，长文请使用文件")
        return text
    if getattr(a, "consume", False):
        return stdin(a.input_file, a)
    return stdin(getattr(a, "input_file", None))


def identity(info):
    return (info.st_dev, info.st_ino, info.st_ctime_ns, info.st_size, info.st_uid, info.st_nlink)


def cleanup(a):
    if not hasattr(a, "consumed"):
        return
    path, before = a.consumed
    try:
        if identity(path.lstat()) != before:
            raise ValueError
        path.unlink()
    except (OSError, ValueError):
        print("提交成功，临时文件已变化或不可删除，未清理。请勿重新提交。", file=sys.stderr)


def stdin(path=None, owner=None):
    if path is None:
        text=sys.stdin.read()
    else:
        inbox=ROOT.parent/"inbox"
        try:
            f=Path(path).expanduser()
        except RuntimeError as exc:
            raise Blocked("无法展开输入文件的家目录") from exc
        need(f.is_absolute() and f.parent==inbox and f.suffix in (".txt",".md"),"请使用私有 inbox 中的正文文件")
        info=inbox.lstat()
        need(stat.S_ISDIR(info.st_mode) and info.st_uid==os.getuid() and not info.st_mode & 0o077,"inbox 必须是本人的 0700 私有目录")
        with os.fdopen(os.open(f,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as stream:
            info=os.fstat(stream.fileno())
            need(stat.S_ISREG(info.st_mode) and info.st_uid==os.getuid() and info.st_nlink==1,"仅支持本人普通文件")
            data=stream.read(1048577)
            need(len(data)<=1048576,"正文超过 1 MiB，请精简")
            text=data.decode("utf8")
            if owner is not None:
                owner.consumed = (f, identity(info))
    text=text.rstrip("\n")
    need(text.strip(), "需要非空正文")
    return text

def check_thread(x):
    need(Path(x["cwd"]).resolve()==CWD and x["source"] in ("vscode","cli"), "不是本目录交互对话")
    if x["status"]["type"]=="active":raise PendingAnchor("对话正在运行")
    need(x["status"]["type"] in ("idle","notLoaded"), "对话正在运行或异常，暂停桥接")

FIRST = ("【联合讨论·独立分析】提交前不查看对方本轮初稿。本轮仅讨论，可只读核查，不执行方案或改变外部状态。\n\n【用户原文】\n")

FOLLOWUP = ("请结合实际结果判断以下问题是否成立、是否需要调整，也可以维持现状。需要调整时给出方案。"
            "\n\n【选中的验收材料及用户补充】\n")

SYNTH = ("结合用户原问题，参考对方意见，给出完整答复或修订方案。有实质分歧时保留自己的判断，不强求一致。"
         "对方材料仅供讨论，不构成执行授权。")


def prompt(path, n, parallel=False):
    if n==0:
        _,state=get(path.name)
        request=request_body(path,state)
        if state.get("from_task"):
            return FIRST.replace("【用户原文】","【验收跟进讨论】")+FOLLOWUP+request
        return FIRST+request
    draft=(path/"round0_gemini.md").read_text() if n==1 else ""
    if n==1 and parallel:return SYNTH+"\n\n【Gemini 独立初稿】\n"+draft
    first=("Gemini 独立初稿\n"+draft+"\n\n") if n==1 else ""
    comment=(path/f"round{n}_gemini.md").read_text()
    return f"联合互审第 {n} 轮。{SYNTH}\n\n{first}【Gemini 审查意见】\n{comment}"


def settings(x):
    pair = {k:x.get(k) for k in ("model","reasoningEffort")}
    need(all(isinstance(v,str) and v for v in pair.values()),
         "无法核实模型或思考强度，未回退到默认设置")
    return pair

def confirm_settings(actual, expected):
    need(settings(actual)==expected, "模型或思考强度变化，暂停互审，不覆盖用户设置")

def render(turn):
    rows=[]
    for i in turn["items"]:
        if i["type"]=="userMessage":
            rows.append("用户\n"+'\n'.join(c.get("text","") for c in i["content"] if c["type"]=="text"))
        elif i["type"]=="agentMessage" and i.get("phase")!="commentary":
            rows.append("Codex\n"+i["text"])
    return "\n\n".join(rows)

def final(turn):
    msgs=[m["text"] for m in turn["items"] if m["type"]=="agentMessage" and m.get("phase")!="commentary"]
    need(turn["status"]=="completed" and msgs and msgs[-1].strip(), "未完成或无最终答复")
    return msgs[-1]

class RpcError(Blocked):
    def __init__(self,method,error):
        msg=str(error.get("message",""))
        self.details=dict(method=method,code=error.get("code"),kind="RPC_ERROR")
        if method=="thread/resume" and "already has an active writer" in msg:
            self.details.update(kind="ACTIVE_WRITER",sent=False)
            msg="已有写入方，本轮尚未发送。可在原会话用 $duo 接入、释放后重试、另选或取消。分叉会产生独立对话。"
        else:
            msg=re.sub(r"(?i)(bearer|token|password|api[_-]?key)[ :=]+[^\s,]+",r"\1 [redacted]",msg.split("\n")[0])[:150]
        super().__init__(f"{method} ({self.details['code']}) {msg}")

class App:
    def __enter__(self):
        exe=RUNTIME.get("codex") or shutil.which("codex") or str(Path.home()/".local/bin/codex")
        self.p=subprocess.Popen([exe,"app-server"],env=dict(os.environ,CODEX_HOME=str(codex_home())),
                                stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL,text=True,encoding="utf8",close_fds=True)
        self.seq=0
        self.done={}
        self.rerouted=set()
        try:
            self.call("initialize",clientInfo={"name":"agy_duo","version":VERSION})
            self.send({"method":"initialized","params":{}})
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self,*_):
        with contextlib.suppress(BrokenPipeError):self.p.stdin.close()
        try:
            self.p.wait(timeout=4)
        except subprocess.TimeoutExpired:
            self.p.terminate()
            try:self.p.wait(timeout=3)
            except subprocess.TimeoutExpired:self.p.kill();self.p.wait()
        self.p.stdout.close()

    def send(self,d):
        self.p.stdin.write(json.dumps(d)+"\n")
        self.p.stdin.flush()

    def next(self):
        line=self.p.stdout.readline()
        need(line,"App Server 提前退出，检查登录或版本")
        d=json.loads(line)
        if "method" in d and "id" in d:
            self.send({"id":d["id"],"error":{"code":-32601,"message":"Interactive action requires desktop user"}})
            raise Blocked("需要交互授权，请在桌面端核查，未自动批准")
        if d.get("method")=="model/rerouted":
            self.rerouted.add(d["params"]["turnId"])
        if d.get("method")=="turn/completed":
            t=d["params"]["turn"]
            self.done[t["id"]]=t
        return d

    def call(self,m,**kw):
        self.seq+=1
        self.send(dict(id=self.seq,method=m,params=kw))
        while True:
            d=self.next()
            if d.get("id")==self.seq:
                if "error" in d:raise RpcError(m,d["error"] or {})
                need("result" in d, m+" 未成功，请核查本机 Codex 状态")
                return d["result"]

    def history(self,t):
        check_thread(self.call("thread/read",threadId=t,includeTurns=False)["thread"])
        cur=None
        while True:
            r=self.call("thread/turns/list",threadId=t,itemsView="full",sortDirection="desc",limit=10,cursor=cur)
            for v in r["data"]:
                if v["status"]=="inProgress":raise PendingAnchor("发现进行中的轮次")
                yield v
            cur=r.get("nextCursor")
            if not cur:break

    def metadata(self,t):
        x=self.call("thread/read",threadId=t,includeTurns=False)["thread"]
        check_thread(x)
        return settings(x)

    def resume(self,t,anchor):
        before=self.metadata(t)
        last=next(self.history(t),{})
        need(last.get("id")==anchor,"对话已变化，暂停发送。先核实用户新增要求")
        r=self.call("thread/resume",threadId=t,excludeTurns=True)
        check_thread(r["thread"])
        confirm_settings(r,before)
        confirm_settings(r["thread"],before)
        need(next(self.history(t),{}).get("id")==anchor,"恢复期间对话发生变化")

        confirm_settings(self.metadata(t),before)
        return before

    def fork(self,t,anchor,pair):
        last=next(self.history(t),{})
        need(anchor and last.get("id")==anchor and last.get("status")=="completed","只能从未变化的已完成轮次分叉")
        confirm_settings(self.metadata(t),pair)
        r=self.call("thread/fork",threadId=t,lastTurnId=anchor,excludeTurns=True,
                    model=pair["model"],config={"model_reasoning_effort":pair["reasoningEffort"]})
        u=r["thread"]["id"]
        need(u!=t,"分叉未生成独立对话")
        check_thread(r["thread"])
        for x in (r,r["thread"],self.metadata(u),self.metadata(t)):confirm_settings(x,pair)
        for key in (u,t):
            need(next(self.history(key),{}).get("id")==anchor,"分叉期间历史发生变化，未发消息")
        return u

    def ask(self,s,prompt):
        t=s["thread"]
        # Preserve the session defaults. Turn-level model/effort overrides are sticky.
        opts={"approvalsReviewer":"auto_review"} if s.get("auto_review") else {}
        r=self.call("turn/start",threadId=t,input=[{"type":"text","text":prompt}],**opts)
        k=r["turn"]["id"]
        save(s,active_turn=k)
        while k not in self.done:self.next()
        if k in self.rerouted:
            save(s,rerouted_turn=k)
            raise Blocked("服务报告模型重新路由，暂停核查")
        need(self.done[k]["status"]=="completed","任务未正常结束")
        v=next(self.history(t),{})
        need(v.get("id")==k,"发现其他轮次或历史未同步，暂停")
        need(sum(i["type"]=="userMessage" for i in v["items"])==1,"检测到插话，暂停自动互审，请先核查")
        confirm_settings(self.metadata(t),s["settings"])
        return final(v),k

def private_dir(path, create=True):
    if create:
        path.mkdir(mode=0o700, exist_ok=True, parents=True)
    info = path.lstat()
    need(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
         and stat.S_IMODE(info.st_mode) == 0o700, f"请检查 {path}，要求本人所有的 0700 目录")


def require_thread(state):
    need(state["thread"] == os.getenv("CODEX_THREAD_ID"), "请在原 Codex 会话中调用 $duo")


JOIN_RECEIPT = object()


def writer_conflict(error):
    details = error.details
    return (details["method"] == "thread/resume" and details["kind"] == "ACTIVE_WRITER"
            and details.get("sent") is False)


def resume_discussion(app, path, state, pending, comment=None):
    """Called under the task lock, strictly before turn/start."""
    thread = state["thread"]
    try:
        return app.resume(thread, state["anchor"])
    except RpcError as exc:
        if not writer_conflict(exc):
            raise

    info = app.call("thread/read", threadId=thread, includeTurns=False)["thread"]
    check_thread(info)
    need(info["id"] == thread, "原对话不匹配")
    confirm_settings(info, state["settings"])
    last = next(app.history(thread), {})
    need(last.get("id") == state["anchor"] and (not last or last.get("status") == "completed"),
         "原对话已变化，暂停接入")
    if comment is not None:
        atomic(path/f"round{pending}_gemini.md", comment, True)
    else:
        state["parallel"] = True
    state["pending"] = pending
    return begin_join(state, switched=True, title=info.get("name"))


def begin_join(state, switched=False, title=None):
    now_s = time.time()
    save(state, mode="join", status="waiting_join", join_anchor=state["anchor"],
         expires=now_s+1800, round_expires=now_s+600)
    emit(dict(status="waiting_join", task=state["task"], thread=state["thread"],
              round=state["round"], pending=state["pending"], switched_to_join=switched,
              title=title, **state["settings"]))
    return JOIN_RECEIPT


def change_stage(state, status, **fields):
    save(state, status=status, round_expires=time.time()+600, **fields)


def join_task(expected=None):
    thread = os.getenv("CODEX_THREAD_ID")
    need(thread, "无法识别当前原会话")
    matches = [s for s in states() if s["thread"] == thread and s["cwd"] == str(CWD)
               and s.get("mode") == "join" and s["status"] in LOCKED]
    need(len(matches)==1, "当前目录和会话需要恰好一个待接入任务")
    key = matches[0]["task"]
    need(expected is None or expected==key, "接入任务已变化")
    with lock(key):
        path, state = get(key)
        require_thread(state)
        need(state["status"] in LOCKED, "任务已结束")
        # A process can exit after sealing the file but before committing the stage.
        n = state["pending"]
        if state["status"] in ("drafting","answering") and pair_ready(path,state,n):
            advance_pair(path,state,n)
        if time.time() >= min(state["expires"], state["round_expires"]):
            save(state, expires=time.time()+1800, round_expires=time.time()+600)
        if state["status"] == "waiting_join":
            change_stage(state, "answering" if state["pending"] else "drafting")
        emit(join_payload(path,state))


def join_payload(path,state,incremental=False):
    """Pure projection of one atomic state plus immutable, already sealed bodies."""
    require_thread(state)
    n = state["pending"]
    out = dict(task=state["task"], status=state["status"], round=n, **state["settings"])
    if state["status"]=="drafting":
        if (path/"round0_codex.md").exists():
            out["status"]="waiting_draft"
        else:
            if state.get("protocol")==2:out["prompt"]=prompt(path,0)
            else:out["request"]=request_body(path,state)
    elif state["status"]=="answering":
        if state.get("protocol")==2:
            out.update(previous_round=state["round"],prompt=prompt(path,n,state.get("parallel")))
            if not incremental:out["discussion"]=discussion(path,state,omit_first_gemini=n==1)
            return out
        if incremental and n>1:
            out["previous_round"]=state["round"]
        else:
            out["discussion"]=discussion(path,state)
        out["comment"]=SYNTH if n==1 and state.get("parallel") else (path/f"round{n}_gemini.md").read_text()
    elif state["status"]=="finalizing":
        out["final"]=final_text(path,state)
    return out


def pair_ready(path,state,n):
    return ((n==1 and state.get("parallel")) or (path/f"round{n}_gemini.md").exists()) and (path/f"round{n}_codex.md").exists()


def advance_pair(path,state,n):
    state.setdefault("round_settings",{})[str(n)]=state["settings"]
    if not n and state.get("parallel"):
        change_stage(state,"answering",round=0,pending=1)
    else:
        change_stage(state,"candidate" if n else "review",round=n)




def seal_join(path, state, who, n, body, quiet=False):
    need(state["status"] in LOCKED and time.time() < min(state["expires"],state["round_expires"]),
         "任务已结束或等待超时，查看 tasks，超时后可在原会话重新接入")
    if who == "codex":
        require_thread(state)
    dest = path/f"round{n}_{who}.md"
    if dest.exists() and (state["pending"] != n or state["status"] not in ("waiting_join","drafting","answering")):
        need(dest.read_text() == body, "已封存，不能覆盖")
        return None if quiet else emit(dict(status="sealed",round=n))
    need(n == state["pending"] and (who=="codex" or n==0), "轮次不匹配")
    if who=="codex":
        need(state["status"] == ("answering" if n else "drafting"), "请先接入原会话")
    atomic(dest,body,True)
    if pair_ready(path,state,n):
        advance_pair(path,state,n)
    if not quiet:emit(dict(status="sealed",round=n))


def final_status(disputed, no_action):
    need(not (disputed and no_action), "争议与无需执行互斥")
    if no_action:
        return "no_action"
    return "disputed" if disputed else "awaiting_execution"


def final_text(path,state):
    body = (path/f"round{state['round']}_codex.md").read_text().strip()
    digest = hashlib.sha256(body.encode()).hexdigest()
    need(digest==state["plan_sha256"],"定稿校验失败")
    label = "争议记录" if state["disputed"] else "联合定稿"
    if state.get("no_action"):
        label = "讨论结论"
    return f"{body}\n\n【{label} {state['task']} {digest[:12]}】"


class PendingAnchor(Blocked):
    pass


class PendingTurn(PendingAnchor):
    def __init__(self,turn):
        self.turn=turn
        super().__init__("原会话尚未写完，等待同一轮次完成")


class MissingBody(PendingAnchor):
    def __init__(self,turn):
        self.turn=turn
        super().__init__("已完成的接入轮次暂缺最终正文")


def anchor_join(path,state,expected_turn=None):
    need(state["status"]=="finalizing", "请先确定候选版本")
    expected = final_text(path,state)
    with App() as app:
        confirm_settings(app.metadata(state["thread"]),state["settings"])
        history = app.history(state["thread"])
        last = next(history,{})
        if not last.get("id") or last["id"] == state["join_anchor"]:
            raise PendingAnchor("等待原会话提交定稿")
        need(expected_turn is None or last["id"]==expected_turn,"等待期间末轮已变化")
        # An independent server may reconstruct an active desktop turn as interrupted.
        transitional=(last.get("status")=="interrupted" and last.get("completedAt") is None
                      and last.get("error") is None)
        need(transitional or (last.get("status")=="completed" and last.get("error") is None),
             "接入轮次失败或取消，暂停定稿")
        # No unrelated user turns may intervene, even across explicit recovery.
        for turn in itertools.chain([last],history):
            if turn["id"] == state["join_anchor"]:
                break
            messages = [item for item in turn["items"] if item["type"]=="userMessage"]
            need(len(messages)==1, "接入期间出现插话，暂停定稿")
            content = messages[0]["content"]
            plain = "".join(i.get("text","") for i in content if i["type"]=="text").strip()
            mention = any(i["type"]=="skill" and i.get("name")=="duo" for i in content)
            need(plain in ("$duo","[$duo](skill://duo)") or (mention and not plain)
                 or re.fullmatch(r"\[\$duo\]\([^\n]*?/duo/SKILL\.md\)",plain),
                 "接入后存在其他用户消息，暂停定稿")
        else:
            need(state["join_anchor"] is None,"未找到接入前轮次")
        if transitional:
            raise PendingTurn(last["id"])
        if not any(i["type"]=="agentMessage" and i.get("phase")!="commentary" and i.get("text","").strip() for i in last["items"]):
            raise MissingBody(last["id"])
        need(final(last).strip()==expected,"末轮与封存定稿不一致，暂停核查")
    with lock(state["task"]):
        _, current = get(state["task"])
        need(current["status"]=="finalizing" and current["round"]==state["round"] and current["join_anchor"]==state["join_anchor"]
             and final_text(path,current)==expected, "定稿已改变或取消")
        disputed = state["disputed"]
        atomic(path/("disputed_plan.md" if disputed else "final_plan.md"),
               (path/f"round{state['round']}_codex.md").read_text(),True)
        save(current,status=final_status(disputed, state.get("no_action")),final_plan_turn_id=last["id"])
    emit(dict(status=current["status"],task=current["task"],final_plan_turn_id=last["id"]))


def wait_anchor(key, seconds=120):
    end = time.monotonic() + seconds
    missing_turn=None
    while True:
        path, state = get(key)
        if state["status"] != "finalizing":
            return emit(dict(status=state["status"], task=key, final_plan_turn_id=state.get("final_plan_turn_id")))
        if time.time() >= min(state["expires"], state["round_expires"]):
            return emit(dict(status="timeout", stage="finalizing", task=key))
        try:
            return anchor_join(path, state, missing_turn)
        except PendingAnchor as exc:
            if isinstance(exc,(PendingTurn,MissingBody)):
                missing_turn=exc.turn
            if isinstance(exc,MissingBody):
                end=min(end,time.monotonic()+8)
            remaining = end - time.monotonic()
            if remaining <= 0:
                return emit(dict(status="finalizing", task=key))
            time.sleep(min(2, remaining))


def initial_material(path,state):
    if state.get("protocol")!=2:return discussion(path,state)
    return (path/"round0_codex.md").read_text()


def wait_event(key, side, seconds, initial=False):
    """Poll atomic snapshots. Never hold a task lock while the other side works."""
    limit = 300 if side=="gemini" else 90
    if seconds is None:
        seconds = 180 if side=="gemini" else 60
    need(0 <= seconds <= limit, f"单次等待范围为 0 到 {limit} 秒")
    end = time.monotonic() + seconds
    while True:
        path, state = get(key)
        joined = state.get("mode") == "join"
        status = state["status"]
        if side == "codex":
            need(joined, "仅用于原会话接入任务")
            require_thread(state)
        if joined and status in LOCKED and time.time() >= min(state["expires"],state["round_expires"]):
            return emit(dict(status="timeout", stage=status, task=key))
        if side=="codex" and status in ("answering","finalizing"):
            out = join_payload(path,state,incremental=True)
            if get(key)[1] == state:
                return emit(out)
            continue
        if side=="gemini" and status=="answering" and state.get("parallel") and state["pending"]==1 and initial:
            content=initial_material(path,state)
            if get(key)[1]==state:
                return emit(dict(status="synthesizing",task=key,round=0,discussion=content))
            continue
        if side=="gemini" and status in ("review","candidate") and (path/"round0_gemini.md").exists():
            if status=="candidate":
                value=dict(status=status, task=key, round=state["round"],
                           answer=(path/f"round{state['round']}_codex.md").read_text())
                if initial:value["discussion"]=initial_material(path,state)
                if get(key)[1]==state:return emit(value)
                continue
            # Both initial files are immutable. Direct start may still own its lock.
            content = initial_material(path,state)
            if get(key)[1]["status"]=="review":
                return emit(dict(status="review", task=key, round=0, discussion=content,
                                 can_synthesize=not joined and state.get("protocol")==2))
            continue
        waiting = ("waiting_join","drafting","sending","answering","review") if side=="gemini" else ("drafting","review","candidate")
        if status=="interrupted":
            return emit(dict(status=status,task=key,round=state["round"],pending=state.get("pending"),
                             failure=state.get("failure"),retry=False))
        if status not in waiting:
            return emit(dict(status=status, task=key, round=state["round"], pending=state.get("pending")))
        remaining = end - time.monotonic()
        if remaining <= 0:
            return emit(dict(status="waiting", stage=status, task=key,initial=initial))
        time.sleep(min(2, remaining))


def label(row):
    hint = {"bound":"讨论中", "active":"执行中"}.get(row["status"])
    title = " ".join(row["title"].split())
    if len(title) > 40:
        title = title[:31] + "…" + title[-8:]
    fields = [title, row["updated"], f"{row['model'] or '?'}/{row['reasoningEffort'] or '?'}"]
    if hint:
        fields.append(hint)
    return " · ".join(fields)


def choices(a, title=None):
    used = {s["thread"]: ("active" if s["status"] in ("executing","dispatching") else "bound")
            for s in states() if s["status"] in BUSY}
    # Some versions list multiple historical segments under one thread ID.
    # Keep only the newest segment across all pages, with an ID cursor.
    rows=[]
    seen=set()
    cur=None
    cursor=getattr(a,"cursor",None)
    passed=not cursor
    matches=[]
    with App() as app:
        while title or len(rows)<6:
            r=app.call("thread/list",cwd=str(CWD),limit=15 if not title else 50,sortKey="updated_at",sortDirection="desc",
                       sourceKinds=["vscode","cli"],archived=False,cursor=cur)
            for x in r["data"]:
                if Path(x["cwd"]).resolve()!=CWD or x["id"] in seen:continue
                seen.add(x["id"])
                if not passed:
                    passed=x["id"]==cursor
                    continue
                rows.append(dict(id=x["id"],model=x.get("model"),reasoningEffort=x.get("reasoningEffort"),title=x.get("name") or x["preview"].replace("\n"," ")[:60],
                            updated=dt.datetime.fromtimestamp(x["updatedAt"]).strftime("%m-%d %H:%M"),
                            status=used.get(x["id"], x["status"]["type"])))
                row=rows[-1]
                row["label"]=label(row)
                if title and x.get("name")==title:
                    matches.append(row)
                if not title and len(rows)==6:break
            if not r.get("nextCursor"):break
            need(cur!=r["nextCursor"],"分页游标异常")
            cur=r["nextCursor"]
    need(passed,"列表已变化，请重新列出")
    if len(matches)==1 and matches[0]["status"] in ("idle","notLoaded"):
        return matches[0]
    emit(dict(cwd=str(CWD),choices=rows[:5],new=True,more=rows[4]["id"] if len(rows)>5 else None,
              status="choose",reason="标题不唯一、未找到或不可直接接入" if title else None))

def revision(s):
    return hashlib.sha256(json.dumps(s,sort_keys=True).encode()).hexdigest()[:24]


def replace_join(a):
    """Only after an explicit user choice. Keep old history and never cancel first."""
    _,old=get(a.task)
    need(old.get("mode")=="join" and old["status"] in ("waiting_join","drafting","answering","review","candidate","finalizing"),
         "只能替换用户已确认停止的接入任务")
    need(revision(old)==a.revision,"原任务已变化，请重新确认")
    with App() as app:
        pair=app.metadata(old["thread"])
        previous=next(app.history(old["thread"]),{}).get("id")
    q=read_body(a)
    with lock("registry"),lock(a.task):
        need(get(a.task)[1]==old,"旧任务已变化")
        need(not any(v["thread"]==old["thread"] and v["task"]!=a.task and v["status"] in LOCKED for v in states()),"存在其他绑定")
        key=uuid.uuid4().hex[:16]
        path=ROOT/key
        path.mkdir(mode=0o700)
        atomic(path/"request.md",q,True)
        fresh=dict(task=key,protocol=2,thread=old["thread"],cwd=str(CWD),round=0,pending=0,created=now(),
                   settings=pair,anchor=previous,join_anchor=previous,mode="join",parallel=True,
                   active_turn=None,auto_review=False,replaces=a.task)
        with lock(key):
            save(fresh,status="waiting_join",expires=time.time()+1800,round_expires=time.time()+600)
            try:
                save(old,status="cancelled",replaced_by=key)
            except BaseException:
                if get(a.task)[1].get("replaced_by")!=key:
                    save(fresh,status="cancelled")
                raise
    emit(dict(status="waiting_join",task=key,thread=fresh["thread"],round=0,**pair))


def verified_report(path, state):
    need(state["status"] in ("verified","issues"), "来源任务尚未验收或已归档")
    raw=(path/"verification.md").read_bytes()
    sha=hashlib.sha256(raw).hexdigest()
    need(state.get("verification_sha256",sha)==sha, "验收报告已变化，请重新验收")
    return raw.decode(),sha


def followup_source(a):
    path,source=get(a.from_task)
    _,sha=verified_report(path,source)
    need(sha==a.verification_hash, "验收报告版本不符")
    need(a.thread in (None,source["thread"]), "必须使用原验收会话")
    return source


def previous_selection(a,source,body):
    for prior in states():
        if prior.get("from_task")==a.from_task and prior.get("selection_id")==a.selection_id:
            need(prior["verification_hash"]==a.verification_hash and prior["selection_digest"]==digest(body),
                 "同一选择已提交不同内容")
            return dict(status="already_submitted",task=prior["task"],stage=prior["status"])
    need(source.get("selection_id")==a.selection_id, "选择卡已更新，请重新选择")
    return None


def init(a):
    parent=getattr(a,"from_task",None)
    if any(getattr(a,k,None) is not None for k in ("from_task","verification_hash","selection_id")):
        need(parent and a.verification_hash and a.selection_id, "跟进参数不完整")
        need(a.title is None and not (a.fork or a.join or a.parallel or a.auto_review), "跟进仅使用原会话及默认审批")
        source=followup_source(a)
        a.thread=source["thread"]
    if getattr(a,"title",None) is not None:
        need(a.title.strip() and a.thread is None and not (a.fork or a.join or a.parallel),"标题直达不可同时指定会话或接入方式")
        match=choices(a,a.title)
        if not match:return
        a.thread=match["id"]
    need(a.thread,"需要会话 ID 或标题")
    q=read_body(a)
    if parent:
        # A retry may arrive while the first turn is running. Recheck under registry lock below.
        duplicate=previous_selection(a,source,q)
        if duplicate:
            return emit(duplicate)
    branch=getattr(a,"fork",False)
    joined=getattr(a,"join",False)
    need(joined or not getattr(a,"parallel",False),"直连请使用 synthesize")
    need(not joined or (a.thread!="new" and not branch),"接入需要指定已有原会话")
    need(not branch or a.thread!="new","新对话不能同时分叉")
    with App() as app:
        t=a.thread
        if t=="new":
            created=app.call("thread/start",cwd=str(CWD),ephemeral=False)
            pair=settings(created)
            x=created["thread"]
            check_thread(x)
            t=x["id"]
            anchor=None
        else:
            need(str(uuid.UUID(t))==t,"无效对话 ID")
            pair=app.metadata(t)
            if getattr(a,"title",None):
                current=app.call("thread/read",threadId=t,includeTurns=False)["thread"]
                check_thread(current)
                need(current.get("name")==a.title,"目标会话已改名")
                confirm_settings(pair,match)
            anchor=next(app.history(t),{}).get("id")
        if branch:
            need(not any(s["thread"]==t and s["status"] in BUSY for s in states()),"原对话仍有讨论")
            t=app.fork(t,anchor,pair)
        source_lock=lock(parent) if parent else contextlib.nullcontext()
        with lock("registry"), source_lock:
            if parent:
                source=followup_source(a)
                duplicate=previous_selection(a,source,q)
                if duplicate:
                    return emit(duplicate)
            need(not any(s["thread"]==t and s["status"] in BUSY for s in states()),"已有未结束的讨论")
            key=uuid.uuid4().hex[:16]
            p=ROOT/key
            p.mkdir(mode=0o700)
            s=dict(task=key,protocol=2,cwd=str(CWD),thread=t,created=now(),round=0,status="drafting",
                   anchor=anchor,active_turn=None,settings=pair,auto_review=a.auto_review)
            if parent:
                s.update(from_task=parent, verification_hash=a.verification_hash,
                         selection_id=a.selection_id, selection_digest=digest(q))
            if branch:s.update(forked_from=a.thread,fork_anchor=anchor)
            atomic(p/"request.md",q,True)
            if joined:
                s["parallel"]=getattr(a,"parallel",False)
                s["pending"]=0
                return begin_join(s)
            save(s)

        # A just-created empty thread is not persistent until its first turn.
        with lock(key):
            try:
                if a.thread!="new" and not branch:
                    resumed = resume_discussion(app, p, s, 0)
                    if resumed is JOIN_RECEIPT:
                        return resumed
                    confirm_settings(resumed, pair)
                emit(dict(task=key,thread=t,status="drafting",forked_from=s.get("forked_from"),**pair))
                send_round(p,s,app,prompt(p,0),0)
            except BaseException:
                if s["status"]=="drafting":save(s,status="cancelled",pending=0)
                raise

def discussion(p,s,omit_first_gemini=False):
    rows=["# 联合讨论",s["created"],"## 原始需求",request_body(p,s)]
    if s.get("from_task"):
        rows[2]="## 验收跟进"
        rows.insert(2, f"来源任务 {s['from_task']} · 验收版本 {s['verification_hash'][:12]}")
    for n in range(s["round"]+1):
        for who in ("gemini","codex"):
            if omit_first_gemini and n==0 and who=="gemini":continue
            if n==1 and who=="gemini" and s.get("parallel"):
                rows.append("## 第 1 轮 · 两份独立初稿并行互审")
                continue
            rows.extend(["## 第 %d 轮 · %s"%(n,who),(p/("round%d_%s.md"%(n,who))).read_text()])
    return "\n\n".join(rows)+"\n"

def report(p,s):
    atomic(p/"discussion.md",discussion(p,s))

def failure_info(s,n,exc,stage):
    # Only fixed categories are persisted. Never copy raw RPC errors, prompts or paths.
    detail=str(exc)
    reason="请求中断，请核对原会话"
    for marker,desc in (("交互授权","需要交互授权"),("模型","模型或推理设置变化"),
                        ("插话","检测到用户插话"),("未同步","会话历史尚未同步"),
                        ("超时","请求超时或中止"),("提前退出","App Server 提前退出"),
                        ("未正常结束","模型轮次未正常结束"),("最终答复","没有最终答复")):
        if marker in detail:
            reason=desc
            break
    if isinstance(exc,RpcError):reason="App Server 接口错误"
    if isinstance(exc,OSError):reason="本机输入输出失败"
    return dict(stage=stage,round=n,reason=reason,
                delivery="accepted" if s.get("active_turn") else "unknown",retry=False,at=now())


def send_round(p,s,app,q,n,receipt=False):
    s.setdefault("round_settings",{})[str(n)]=s["settings"]
    save(s,status="sending",pending=n,active_turn=None,failure=None)
    stage="turn/start"
    try:
        if receipt:emit(dict(status="sending",task=s["task"],pending=n))
        answer,k=app.ask(s,q)
        stage="seal"
        atomic(p/("round%d_codex.md"%n),answer,True)
        save(s,anchor=k,round=n,status="candidate" if n else "review",active_turn=None)
    except BaseException as exc:
        if stage=="turn/start" and s.get("active_turn"):stage="turn/completion"
        save(s,status="interrupted",failure=failure_info(s,n,exc,stage))
        raise
    if n:
        report(p,s)
        emit(dict(status="candidate",thread=s["thread"],round=n,answer=answer,**s["settings"]))
    else:
        emit(dict(status="sealed",task=s["task"]))

def digest(body):
    return hashlib.sha256(body.strip().encode()).hexdigest()


def progress(s):
    keys=("task","status","thread","execution_turn_id","execution_started","execution_finished","failure","stop_requested","auto_verify")
    return {k:s[k] for k in keys if k in s}


def run_execution(app,path,s,message,auto_verify=False):
    """The owning process alone can interrupt its own accepted turn."""
    import threading
    t=s["thread"]
    result=app.call("turn/start",threadId=t,input=[dict(type="text",text=message)])
    k=result["turn"]["id"]
    need(k,"执行轮次缺失")
    save(s,status="executing",execution_turn_id=k,auto_verify=auto_verify)
    signal.alarm(0)
    try:emit(progress(s))
    except BrokenPipeError:pass
    done=threading.Event()
    def monitor():
        while not done.wait(0.5):
            if (path/"stop.request").exists() and (path/"stop.request").read_text()==k:
                with contextlib.suppress(OSError,ValueError):
                    app.send(dict(id="stop-"+k,method="turn/interrupt",params=dict(threadId=t,turnId=k)))
                return
    watcher=threading.Thread(target=monitor,daemon=True)
    watcher.start()
    try:
        while k not in app.done:
            event=app.next()
            if event.get("id")=="stop-"+k:
                save(s,stop_requested="rejected" if "error" in event else "acknowledged")
    finally:
        done.set()
        watcher.join(timeout=2)
    need(k not in app.rerouted,"模型发生变化")
    need(app.done[k]["status"]=="completed","执行轮次未正常结束")
    confirm_settings(app.metadata(t),s["settings"])
    v=next(app.history(t),{})
    need(v.get("id")==k,"会话历史未同步")
    final(v)
    save(s,status="returned",execution_finished=now(),failure=None)


def worker_progress(state):
    """A live execution holds the task lock. Never create locks or rewrite state here."""
    if state["status"] not in ("dispatching","executing"):
        return progress(state)
    task=state["task"]
    try:
        with (ROOT/(task+".lock")).open("rb") as handle:
            try:
                fcntl.flock(handle,fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return progress(get(task)[1])
            view=progress(get(task)[1])
    except FileNotFoundError:
        view=progress(get(task)[1])
    if view["status"] in ("dispatching","executing"):
        view["status"]="needs_reconciliation"
    return view


def execution_action(a):
    path,s=get(a.task)
    if a.cmd=="progress":
        deadline=time.monotonic()+a.wait_seconds
        while True:
            view=worker_progress(s)
            if (path/"stop.request").exists():
                view.setdefault("stop_requested","pending")
            remaining=deadline-time.monotonic()
            if (view["status"] not in ("executing","dispatching") or remaining<=0
                    or view.get("stop_requested") or view.get("failure")):
                break
            time.sleep(min(remaining,1))
            path,s=get(a.task)
        if view["status"]=="returned":
            try:
                with App() as app:
                    latest=next(app.history(s["thread"]),{})
            except PendingAnchor:
                view["history_changed"]=True
            else:
                if latest.get("id") and latest["id"]==view.get("execution_turn_id"):
                    answer=final(latest)
                    view["history_changed"]=sum(i["type"]=="userMessage" for i in latest["items"])!=1
                    clean=(view.get("auto_verify") is True and not view.get("stop_requested")
                           and not view.get("failure") and not view["history_changed"])
                    if not (a.brief and clean):
                        view["answer"]=answer
                else:view["history_changed"]=True
        return emit(view)
    if a.cmd=="stop":
        need(s["status"]=="executing" and a.turn and a.turn==s.get("execution_turn_id"),"执行轮次不匹配")
        atomic(path/"stop.request",a.turn,True)
        return emit(dict(status="stop_requested",task=a.task,turn=a.turn))
    with lock(a.task):
        path,s=get(a.task)
        need(s.get("mode")=="direct" and s.get("protocol")==2,"仅支持新版直连定稿")
        if a.cmd=="reconcile":
            need(s["status"] in ("dispatching","executing","execution_interrupted"),"无需对账")
            with App() as app:
                rows=[]
                for v in app.history(s["thread"]):
                    if v["id"]==s["final_plan_turn_id"]:break
                    rows.append(v)
                else:raise Blocked("定稿锚点缺失")
                need(len(rows)==1,"送达未知或存在其他消息，请人工核查，禁止重发")
                v=rows[0]
                need(not s.get("execution_turn_id") or v["id"]==s["execution_turn_id"],"执行轮次已变化")
                msgs=[i["content"] for i in v["items"] if i["type"]=="userMessage"]
                need(len(msgs)==1 and len(msgs[0])==1 and digest(msgs[0][0].get("text",""))==s["execution_digest"],"派发消息不符")
                final(v)
                confirm_settings(app.metadata(s["thread"]),s["settings"])
                save(s,status="returned",auto_verify=False,execution_turn_id=v["id"],execution_finished=now(),failure=None)
            return emit(progress(s))
        need(s["status"]=="awaiting_execution" and not s.get("execution_digest"),"任务不在待执行状态")
        need(a.card and a.card==s.get("card_id") and time.time()<s.get("card_until",0),"确认已失效，请改在原对话确认")
        need(a.plan_hash==s.get("plan_sha256")==digest((path/"final_plan.md").read_text()),"定稿版本不符")
        if a.cmd=="decline":
            save(s,card_id=None)
            return emit(dict(task=a.task,status="desktop_only"))
        note=sys.stdin.read(16385) if a.decision=="adjust" else ""
        need(a.decision=="confirm" or (note.strip() and len(note)<=16384),"调整意见为空或过长")
        msg=(f"【确认执行联合定稿 {a.task} {a.plan_hash[:12]}】用户已确认按定稿执行。"
             "仅实施确认范围，遵守原审批要求。")
        if note:
            msg+="先判断补充要求是否仅为范围内微调；若不明确、改变主要方案、扩大授权、存在冲突或风险升级，先暂停并说明，等待重新确认。"
        msg+="执行后核实并汇报结果。"
        if note:msg+="\n\n【用户选择调整后执行，原文】\n"+note
        with App() as app:
            try:
                pair = app.resume(s["thread"], s["final_plan_turn_id"])
            except RpcError as exc:
                if not writer_conflict(exc):
                    raise
                save(s, card_id=None)
                return emit(dict(status="desktop_only", task=a.task, thread=s["thread"],
                                 reason="active_writer", sent=False, adjustment=note))
            confirm_settings(pair, s["settings"])
            v=next(app.history(s["thread"]),{})
            need(v.get("id")==s["final_plan_turn_id"] and digest(final(v))==a.plan_hash,"原对话已变化")
            with lock("registry"):
                need(not any(x["thread"]==s["thread"] and x["status"] in BUSY for x in states()),"对话已有任务")
                save(s,status="dispatching",card_id=None,execution_started=now(),worker_pid=os.getpid(),
                     execution_digest=digest(msg),failure=None)
            try:
                run_execution(app,path,s,msg,a.auto_verify)
            except BaseException as exc:
                failure=failure_info(s,s["round"],exc,"execution")
                if s.get("execution_turn_id") and app.done.get(s["execution_turn_id"],{}).get("status")=="interrupted":
                    failure["reason"]="执行轮次已中断，外部任务需另行核查"
                failure["delivery"]="accepted" if s.get("execution_turn_id") else "unknown"
                save(s,status="execution_interrupted",auto_verify=False,failure=failure,execution_finished=now())
                if not s.get("execution_turn_id"):emit(progress(s))
                return


def auto_history(path,state,turns):
    need(len(turns)==1 and turns[0]["id"]==state["execution_turn_id"],"后续对话有变化，请手动验收")
    msgs=[i["content"] for i in turns[0]["items"] if i["type"]=="userMessage"]
    need(len(msgs)==1 and len(msgs[0])==1 and digest(msgs[0][0].get("text",""))==state["execution_digest"],
         "执行消息已变化，请手动验收")
    need(not (path/"stop.request").exists() and not state.get("stop_requested") and not state.get("failure"),
         "执行曾中止或异常，请手动验收")
    need(digest((path/"final_plan.md").read_text())==state["plan_sha256"],"定稿版本不符")
    final(turns[0])
    return digest(render(turns[0]))


def verify_open(a):
    automatic=getattr(a,"auto",False)
    expected=getattr(a,"expect_turn",None)
    need((not automatic and expected is None) or
         (automatic and expected and a.task and a.end is None and not a.report),"自动验收需指定任务和执行轮次，不允许指定范围或重看报告")
    if getattr(a,"report",False):
        need(a.task and not a.end, "重看验收报告需要指定原任务且不能指定结束轮次")
        need(re.fullmatch("[a-f0-9]{16}",a.task),"任务标识无效")
        with lock(a.task):
            path,state=get(a.task)
            report,sha=verified_report(path,state)
            save(state,verification_sha256=sha,selection_id=uuid.uuid4().hex)
            return emit(dict(task=a.task,status=state["status"],report=report,
                             verification_sha256=sha,selection_id=state["selection_id"]))
    eligible=("awaiting_execution","returned","checking","issues","executing","dispatching","execution_interrupted")
    if not a.task:
        need(not a.end,"需先指定任务")
        rows=[s for s in states() if s["cwd"]==str(CWD) and s["status"] in eligible]
        if len(rows)!=1:
            choices=[dict(task=s["task"],updated=s["updated"],status=s["status"],
                          subject=request_subject(ROOT/s["task"],s,90))
                     for s in sorted(rows,key=lambda v:v["updated"],reverse=True)]
            return emit(dict(status="choose" if choices else "none",tasks=choices))
        a.task=rows[0]["task"]
    path,state=get(a.task)
    if automatic:
        need(state.get("mode")=="direct" and state.get("auto_verify") is True
             and state["status"]=="returned" and state.get("execution_turn_id")==expected
             and not state.get("verification_sha256"),"本次执行不满足自动验收条件")
    need(state["status"] in eligible,"任务不可验收")
    if state["status"] in ("executing","dispatching") or (state["status"]=="execution_interrupted" and not state.get("execution_turn_id")):
        return emit(worker_progress(state))
    turns=[]
    try:
        with App() as app:
            for v in app.history(state["thread"]):
                if v["id"]==state["final_plan_turn_id"]:
                    if automatic:need(digest(final(v))==state["plan_sha256"],"原对话定稿有变化")
                    break
                turns.append(v)
            else:raise Blocked("找不到定稿锚点")
    except PendingAnchor:
        return emit(dict(status="running",task=a.task))
    turns.reverse()
    if not turns:
        return emit(dict(status="not_started",task=a.task))
    if state.get("execution_turn_id"):
        need(turns[0]["id"]==state["execution_turn_id"],"执行轮次不符，请核查原对话")
    if state["status"]=="execution_interrupted" and len(turns)==1:
        return emit(progress(state))
    if a.end:
        ids=[v["id"] for v in turns]
        need(a.end in ids,"结束轮次不匹配")
        turns=turns[:ids.index(a.end)+1]
    else:
        msg=[i for i in turns[0]["items"] if i["type"]=="userMessage"]
        text="".join(c.get("text","") for i in msg for c in i["content"] if c["type"]=="text").strip()
        explicit=re.fullmatch(r"(?:(?:好的|同意|可以)[，, ]*)?(?:确认|请)?(?:按(?:上述|该|最终|这个|定稿|确认的)?方案|按定稿)?(?:开始)?(?:执行|实施|完成优化|完成修改|按方案做)[。！! ]*",text)
        if state.get("execution_turn_id"):explicit=turns[0]["id"]==state["execution_turn_id"]
        if len(turns)!=1 or not explicit or len(msg)!=1:
            return emit(dict(status="select_end",task=a.task,bounds=[(v["id"],v["status"],render(v)[:90]) for v in turns]))
    final(turns[-1])
    with lock(a.task):
        need(get(a.task)[1]==state,"验收状态已变化")
        snapshot=auto_history(path,state,turns) if automatic else None
        save(state,status="checking",execution_end_turn_id=turns[-1]["id"],auto_snapshot=snapshot)
    emit(dict(status="checking",task=a.task,plan=(path/"final_plan.md").read_text(),turns=[render(v) for v in turns]))


def run(a):
    if getattr(a,"wait_seconds",None) is not None:
        need(0<=a.wait_seconds<={"reply":90,"finish":120,"progress":90}.get(a.cmd,300),"等待时长超出范围")
    if getattr(a,"consume",False):
        need(a.input_file,"--consume 仅适用于私有 inbox 文件")
    if a.cmd=="anchor":
        path,state=get(a.task)
        need(state.get("mode")=="join","仅用于原会话接入")
        return wait_anchor(a.task,0)
    receipt = dispatch(a)
    cleanup(a)
    if receipt is JOIN_RECEIPT:
        return
    if getattr(a,"wait_open",False):
        return wait_event(a.task,"gemini",a.wait_seconds,initial=True)
    if getattr(a,"wait",False):
        _,s=get(a.task)
        if s.get("mode")=="join" and not getattr(a,"join",False):
            return wait_event(a.task,"codex" if a.cmd=="reply" else "gemini",60 if a.cmd=="reply" and a.wait_seconds is None else a.wait_seconds)
    if getattr(a,"wait_anchor",False) and get(a.task)[1].get("mode")=="join":
        return wait_anchor(a.task,a.wait_seconds if a.wait_seconds is not None else 120)


def dispatch(a):
    if a.cmd in ("execute","decline","progress","stop","reconcile"):
        return execution_action(a)
    if a.cmd=="verify-open":
        return verify_open(a)
    if a.cmd=="prepare":return emit(dict(inbox=str(ROOT.parent/"inbox")))
    if a.cmd=="join":return join_task()
    if a.cmd=="wait":return wait_event(a.task,a.side,a.seconds,getattr(a,"initial",False))
    if a.cmd=="list":return choices(a)
    if a.cmd=="start":return init(a)
    if a.cmd=="replace-join":return replace_join(a)
    if a.cmd=="tasks":
        rows=[dict({k:v[k] for k in ("task","status","thread","updated","round")},mode=v.get("mode","direct"),pending=v.get("pending"),revision=revision(v),failure=v.get("failure"),
                   subject=request_subject(ROOT/v["task"],v,65)) for v in states()
              if v["cwd"]==str(CWD) and (getattr(a,"all",False) or v["status"] not in ("verified","cancelled","disputed","no_action","archived"))]
        return emit(sorted(rows,key=lambda x:x["updated"],reverse=True))
    p,s=get(a.task)
    if a.cmd=="open":
        # Last committed round only. No locks, publication, or changes to clocks.
        need(s["status"] in ("review","candidate","answering","sending","interrupted","finalizing")
             and pair_ready(p,s,0),"双方尚未提交或讨论已结束")
        body=discussion(p,s)
        need(get(a.task)[1]==s,"讨论阶段已变化，重新读取")
        return emit(dict(task=a.task,status=s["status"],round=s["round"],pending=s.get("pending"),
                         discussion=body,failure=s.get("failure")))
    if a.cmd=="draft" and s.get("mode")!="join":
        need(s["status"] in ("drafting","sending","review","interrupted") and s.get("pending",0)==0,"不在首轮")
        atomic(p/"round0_gemini.md",read_body(a),True)
        if not a.wait_open:emit({"status":"sealed"})
        return
    with lock(s["task"]):
        p,s=get(a.task)
        st=s["status"]
        joined=s.get("mode")=="join"
        if a.cmd in ("draft","reply"):
            need(joined,"仅用于原会话接入")
            return seal_join(p,s,"gemini" if a.cmd=="draft" else "codex",
                             0 if a.cmd=="draft" else a.round,read_body(a),getattr(a,"wait_open",False) or getattr(a,"wait",False))
        if a.cmd=="archive":
            need(st in ("awaiting_execution","returned","issues","verified","disputed","no_action","cancelled"),"不可归档进行中的任务")
            save(s,status="archived",previous_status=st,archived_at=now(),card_id=None)
            return emit(dict(status=s["status"],task=a.task))
        if a.cmd=="restore":
            need(st=="archived" and s.get("previous_status") in ("awaiting_execution","returned","issues","verified","disputed","no_action","cancelled"),"无法恢复该任务")
            save(s,status=s["previous_status"])
            return emit(dict(status=s["status"],task=a.task))
        if a.cmd=="reconfirm":
            need(joined and st=="finalizing","仅可重新确认尚未锚定的原会话定稿")
            final_text(p,s)
            with App() as app:
                confirm_settings(app.metadata(s["thread"]),s["settings"])
                last=next(app.history(s["thread"]),{})
            need(last.get("id") and last["status"]=="completed","请先等待原会话完成")
            if not a.after:
                return emit(dict(status="confirm_required",task=a.task,after=last["id"],
                                 plan=final_text(p,s),latest=render(last)[:160]))
            need(a.after==last["id"],"确认后会话又有变化，暂停恢复")
            need(final(last).strip()!=final_text(p,s),"定稿已显示，请优先核查 anchor")
            s.setdefault("reconfirmations",[]).append(dict(previous=s["join_anchor"],after=a.after,at=now()))
            save(s,join_anchor=a.after,expires=time.time()+1800,round_expires=time.time()+600)
            return emit(dict(status="reconfirmed",task=a.task))
        if a.cmd=="synthesize":
            need(not joined and st=="review" and s["round"]==0 and (p/"round0_gemini.md").exists(),"需直连且双方初稿已封存，禁止重复综合")
            with App() as app:
                pair = resume_discussion(app, p, s, 1)
                if pair is JOIN_RECEIPT:
                    return pair
                confirm_settings(pair,s["settings"])
                s["parallel"]=True
                return send_round(p,s,app,prompt(p,1,True),1,a.receipt)
        if a.cmd=="cancel":
            need(st in LOCKED,"仅能取消仍在讨论的任务，历史任务请归档")
            save(s,status="cancelled")
        elif a.cmd=="recover":
            need(st in ("interrupted","sending","drafting"),"如已提交，使用 open 继续")
            need(not s.get("rerouted_turn"),"已发生模型路由变化，请人工核查")
            need(s.get("active_turn"),"未确认请求 ID，请人工核对对话。不会自动重发")
            with App() as app:
                v=next(app.history(s["thread"]),{})
                if s.get("settings"):confirm_settings(app.metadata(s["thread"]),s["settings"])
            need(v.get("id")==s["active_turn"] and sum(i["type"]=="userMessage" for i in v["items"])==1,
                 "出现用户更改或后续消息，请人工确认")
            n=s["pending"]
            atomic(p/("round%d_codex.md"%n),final(v),True)
            save(s,anchor=v["id"],round=n,status="candidate" if n else "review",active_turn=None,failure=None)
        elif a.cmd=="send":
            need(st in ("review","candidate") and (p/"round0_gemini.md").exists(),"首轮未解锁或已停止")
            n=s["round"]+1
            need(a.round is None or a.round==n,"轮次不匹配，先核对 tasks")
            comment=read_body(a)
            if a.join or joined:
                need(not a.fork and a.round==n,"接入时需指定正确的 --round，不能同时分叉")
                if not joined:
                    with App() as app:
                        confirm_settings(app.metadata(s["thread"]),s["settings"])
                        need(next(app.history(s["thread"]),{}).get("id")==s["anchor"],"原会话已变化")
                else:
                    need(st!="waiting_join" and time.time()<min(s["round_expires"],s["expires"]),"等待超时，请重新接入")
                report(p,s)
                atomic(p/f"round{n}_gemini.md",comment,True)
                s["pending"]=n
                if not joined:return begin_join(s)
                change_stage(s,"answering")
                if not a.wait:emit(dict(status="answering",round=n,task=s["task"]))
                return
            with App() as app:
                if a.fork:
                    src=s["thread"]
                    pair=app.metadata(src)
                    dst=app.fork(src,s["anchor"],pair)
                    s.setdefault("branches",[]).append(dict(source=src,anchor=s["anchor"],target=dst))
                    save(s,thread=dst,settings=pair)
                else:
                    pair = resume_discussion(app, p, s, n, comment)
                    if pair is JOIN_RECEIPT:
                        return pair
                s["settings"]=pair
                atomic(p/("round%d_gemini.md"%n),comment,True)
                return send_round(p,s,app,prompt(p,n),n,a.receipt)
        elif a.cmd=="finish":
            outcome=final_status(a.disputed, a.no_action)
            need(st=="candidate","没有定稿候选")
            need(a.round is None or a.round==s["round"],"候选轮次已变化")
            if joined:
                report(p,s)
                need(time.time()<min(s["expires"],s["round_expires"]),"等待超时，请重新接入")
                need(a.round==s["round"],"确认轮次错误")
                body=(p/f"round{s['round']}_codex.md").read_text().strip()
                change_stage(s,"finalizing",disputed=a.disputed,no_action=a.no_action,plan_sha256=hashlib.sha256(body.encode()).hexdigest())
                if not a.wait_anchor:emit(dict(status="finalizing",task=s["task"]))
                return
            with App() as app:
                v=next(app.history(s["thread"]),{})
                need(v.get("id")==s["anchor"],"对话已更新，不得自动定稿")
            atomic(p/("disputed_plan.md" if a.disputed else "final_plan.md"),(p/("round%d_codex.md"%s["round"])).read_text(),True)
            save(s,status=outcome,final_plan_turn_id=s["anchor"],
                 mode="direct",plan_sha256=digest((p/"final_plan.md").read_text()) if not a.disputed else None,
                 card_id=uuid.uuid4().hex if outcome=="awaiting_execution" and s.get("protocol")==2 else None,
                 card_until=time.time()+900 if outcome=="awaiting_execution" else None)
            if s["card_id"]:
                return emit(dict(s,confirmation_question="是否执行，或调整并执行",
                                 confirmation_options=["执行并自动验收","仅执行","取消"],default="取消"))
        elif a.cmd=="verify":
            need(st in ("awaiting_execution","returned","checking","issues"),"没有可验收的定稿")
            rows=[]
            with App() as app:
                for v in app.history(s["thread"]):
                    if v["id"]==s["final_plan_turn_id"]:break
                    rows.append(v)
                else:raise Blocked("未找到原定稿，拒绝跨任务读取")
            need(rows,"定稿后暂无执行记录")
            rows.reverse()
            if a.end:
                ids=[x["id"] for x in rows]
                need(a.end in ids,"结束轮次不匹配")
                rows=rows[:ids.index(a.end)+1]
            need(len(rows)==1 or a.end,"请先用 bounds 确认执行结束轮次，再传 --end")
            need(rows[-1]["status"]=="completed","末轮未成功完成")
            save(s,status="checking",execution_end_turn_id=rows[-1]["id"],auto_snapshot=None)
            return emit(dict(plan=(p/"final_plan.md").read_text(),turns=[render(x) for x in rows]))
        elif a.cmd=="bounds":
            need(st in ("awaiting_execution","returned","checking","issues"),"没有可验收的定稿")
            rows=[]
            with App() as app:
                for v in app.history(s["thread"]):
                    if v["id"]==s["final_plan_turn_id"]:break
                    rows.append((v["id"],v["status"],render(v)[:90]))
                else:raise Blocked("定稿定位失败")
            return emit(rows[::-1])
        elif a.cmd=="result":
            need(st=="checking","先读取本次执行记录")
            body=read_body(a)
            if s.get("auto_snapshot"):
                need(a.expect_turn==s["execution_turn_id"],"验收轮次不符")
                with App() as app:
                    latest=next(app.history(s["thread"]),{})
                need(latest and auto_history(p,s,[latest])==s["auto_snapshot"],"验收期间执行记录已变化")
            else:
                need(a.expect_turn is None,"自动验收已失效，请手动核对")
            atomic(p/"verification.md",body)
            sha=hashlib.sha256((p/"verification.md").read_bytes()).hexdigest()
            save(s,status="issues" if a.issues else "verified",
                 verification_sha256=sha,selection_id=uuid.uuid4().hex)
            return emit({k:s[k] for k in ("task","status","verification_sha256","selection_id")})
        emit(s)

def body_args(parser):
    group=parser.add_mutually_exclusive_group()
    group.add_argument("--input-file")
    group.add_argument("--text",help="仅用于非敏感短文本，参数可能出现在进程列表中")
    parser.add_argument("--consume",action="store_true",help="提交成功后删除指定的私有临时输入文件")


def main():
    os.umask(0o077)
    ap=argparse.ArgumentParser()
    sub=ap.add_subparsers(dest="cmd",required=True)
    sub.add_parser("list").add_argument("--cursor")
    sub.add_parser("prepare")
    sub.add_parser("join")
    for op in ("execute","decline","progress","stop","reconcile"):
        cmd=sub.add_parser(op)
        cmd.add_argument("task")
        if op in ("execute","decline"):
            cmd.add_argument("--card",required=True)
            cmd.add_argument("--plan-hash",required=True)
        if op=="execute":
            cmd.add_argument("--decision",required=True,choices=["confirm","adjust"])
            cmd.add_argument("--auto-verify",action="store_true")
        if op=="progress":
            cmd.add_argument("--wait-seconds",type=int,default=0)
            cmd.add_argument("--brief",action="store_true")
        if op=="stop":cmd.add_argument("--turn",required=True)
    wait=sub.add_parser("wait")
    wait.add_argument("task")
    wait.add_argument("--side",choices=["codex","gemini"],required=True)
    wait.add_argument("--seconds",type=int)
    wait.add_argument("--initial",action="store_true")
    start=sub.add_parser("start")
    start.add_argument("--join",action="store_true")
    start.add_argument("--parallel",action="store_true")
    start.add_argument("thread",nargs="?")
    start.add_argument("--title")
    start.add_argument("--from-task")
    start.add_argument("--verification-hash")
    start.add_argument("--selection-id")
    start.add_argument("--fork",action="store_true")
    body_args(start)
    start.add_argument("--auto-review",action="store_true",help="使用 Codex 官方自动审批，仅限用户明确选择时")
    sub.add_parser("tasks").add_argument("--all",action="store_true")
    replace=sub.add_parser("replace-join")
    replace.add_argument("task")
    replace.add_argument("--revision",required=True)
    body_args(replace)
    auto=sub.add_parser("verify-open")
    auto.add_argument("task",nargs="?")
    auto.add_argument("--end")
    auto.add_argument("--auto",action="store_true")
    auto.add_argument("--expect-turn")
    auto.add_argument("--report",action="store_true")
    synth=sub.add_parser("synthesize")
    synth.add_argument("task")
    synth.add_argument("--receipt",action="store_true")
    recovery=sub.add_parser("reconfirm")
    recovery.add_argument("task")
    recovery.add_argument("--after")
    for cmd in "archive restore draft open send finish bounds verify result cancel recover reply anchor".split():
        c=sub.add_parser(cmd)
        c.add_argument("task")
        if cmd in ("draft","send","reply","finish"):c.add_argument("--wait-seconds",type=int)
        if cmd in ("reply","send"):c.add_argument("--wait",action="store_true")
        if cmd=="send":
            c.add_argument("--receipt",action="store_true")
            c.add_argument("--fork",action="store_true")
            c.add_argument("--join",action="store_true")
        if cmd in ("send","reply","finish"):c.add_argument("--round",type=int,required=cmd=="reply")
        if cmd in ("draft","send","result","reply"):body_args(c)
        if cmd=="draft":c.add_argument("--wait-open",action="store_true")
        if cmd=="finish":c.add_argument("--wait-anchor",action="store_true")
        if cmd=="finish":
            outcome=c.add_mutually_exclusive_group()
            outcome.add_argument("--disputed",action="store_true")
            outcome.add_argument("--no-action",action="store_true")
        if cmd=="verify":c.add_argument("--end")
        if cmd=="result":
            c.add_argument("--issues",action="store_true")
            c.add_argument("--expect-turn")
    a=ap.parse_args()
    def timeout(*_):raise Blocked("请求超时或被中止，请先核查会话")
    signal.signal(signal.SIGALRM,timeout)
    signal.signal(signal.SIGTERM,timeout)
    signal.alarm(1800 if a.cmd!="execute" else 120)
    try:
        readonly = a.cmd in ("wait","tasks","open","progress")
        private_dir(ROOT.parent, not readonly)
        private_dir(ROOT, not readonly)
        if not readonly:
            private_dir(ROOT.parent/"inbox")
        run(a)
    except (Blocked,OSError,ValueError,KeyError,KeyboardInterrupt) as e:
        emit(dict(status="BLOCKED",reason=str(e)[:250],**getattr(e,"details",{})))
        sys.exit(2)

if __name__=="__main__":main()
