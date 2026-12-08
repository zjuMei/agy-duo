import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import codex_bridge as b

def turn(t,status="completed"):
    return dict(id=t,status=status,items=[
        dict(type="userMessage",content=[dict(type="text",text="user "+t)]),
        dict(type="commandExecution",text="PRIVATE"),
        dict(type="agentMessage",text="result "+t,phase="final_answer")])

class TestBridge(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        for m in [patch.object(b,"ROOT",Path(temp.name)/"sessions"),patch.object(b.signal,"alarm"),patch.object(b,"App")]:
            v=m.start()
            self.addCleanup(m.stop)
        self.app=v.return_value.__enter__.return_value
        self.app.resume.return_value=dict(model="m",reasoningEffort="high")
        self.key="a"*16
        self.p=b.ROOT/self.key
        self.p.mkdir(parents=True)
        b.ROOT.chmod(0o700)
        self.s=dict(created=b.now(),task=self.key,cwd=str(b.CWD),thread="t",round=0,status="review",anchor="0")
        b.save(self.s)
        b.atomic(self.p/"request.md","Q")
        b.atomic(self.p/"round0_codex.md","draft-A")

    def cli(self,*args,body="",blocked=False):
        out=io.StringIO()
        with patch.object(sys,"argv",["bridge",args[0],self.key,*args[1:]]),patch.object(sys,"stdin",io.StringIO(body)),patch.object(sys,"stdout",out):
            if blocked:
                with self.assertRaises(SystemExit):b.main()
                self.assertEqual(json.loads(out.getvalue())["status"],"BLOCKED")
            else:b.main()
        return json.loads(out.getvalue())

    def ready(self):
        b.save(self.s,protocol=2,status="candidate",settings=self.app.resume.return_value,round=1,anchor="plan")
        b.atomic(self.p/"round0_gemini.md","G")
        b.atomic(self.p/"round1_codex.md","result plan")
        b.atomic(self.p/"round1_gemini.md","note")
        self.app.history.side_effect=lambda t:iter([turn("plan")])
        self.app.metadata.return_value=self.app.resume.return_value
        s=self.cli("finish","--round","1")
        self.assertEqual(s["plan_sha256"],b.digest("result plan"))
        self.assertEqual(s["confirmation_options"],["执行并自动验收","仅执行","取消"])
        self.assertEqual(s["confirmation_question"],"是否执行，或调整并执行")
        self.assertEqual(s["default"],"取消")
        return ["--card",s["card_id"],"--plan-hash",s["plan_sha256"]]

    def run_auto(self,adjust=False,enabled=True):
        args=self.ready()
        self.app.call.return_value={"turn":{"id":"x"}}
        self.app.done={"x":turn("x")}
        self.app.rerouted=set()
        def history(_):
            if not self.app.call.called:return iter([turn("plan")])
            v=turn("x")
            v["items"][0]["content"][0]["text"]=self.app.call.call_args.kwargs["input"][0]["text"]
            return iter([v,turn("plan")])
        self.app.history.side_effect=history
        out=self.cli("execute",*args,"--decision","adjust" if adjust else "confirm",
                     *(["--auto-verify"] if enabled else []),body="仅改标题" if adjust else "")
        self.assertEqual(out["auto_verify"],enabled)
        return ("verify-open","--auto","--expect-turn","x")

    def test_auto_confirm_once(self):
        args=self.run_auto()
        brief=self.cli("progress","--brief","--wait-seconds","60")
        self.assertNotIn("answer",brief)
        self.assertFalse(brief["history_changed"])
        self.assertEqual(self.cli("progress")["answer"],"result x")
        self.cli(*args[:-1],"wrong",blocked=True)
        self.cli(*args,"--end","x",blocked=True)
        self.cli(*args,"--report",blocked=True)
        self.assertEqual(self.cli(*args)["status"],"checking")
        self.cli(*args,blocked=True)
        self.cli("result",body="wrong",blocked=True)
        self.assertEqual(self.cli("result","--expect-turn","x",body="OK")["status"],"verified")
        self.cli("result","--expect-turn","x",body="dup",blocked=True)
        self.cli(*args,blocked=True)

    def test_auto_adjust_and_new_message(self):
        args=self.run_auto(True)
        self.assertIn("仅改标题",self.cli(*args)["turns"][0])
        self.app.history.side_effect=lambda t:iter([turn("other")])
        self.cli("result","--expect-turn","x",body="OK",blocked=True)
        self.assertFalse((self.p/"verification.md").exists())

    def test_auto_manual_reopen_invalidates_old_checker(self):
        args=self.run_auto()
        self.cli(*args)
        self.cli("verify-open")
        self.cli("result","--expect-turn","x",body="stale",blocked=True)
        self.cli("result",body="manual")

    def test_legacy_verify_takeover(self):
        self.cli(*self.run_auto())
        self.assertTrue(b.get(self.key)[1]["auto_snapshot"])
        self.cli("verify")
        state=b.get(self.key)[1]
        self.assertIsNone(state["auto_snapshot"])
        self.assertTrue(state["auto_verify"])
        self.assertEqual(state["execution_end_turn_id"],"x")
        self.cli("result","--expect-turn","x",body="stale",blocked=True)
        self.assertFalse((self.p/"verification.md").exists())
        self.assertEqual(self.cli("result",body="manual")["status"],"verified")

    def test_legacy_verify_takeover_invalid_end(self):
        self.cli(*self.run_auto())
        snapshot=b.get(self.key)[1]["auto_snapshot"]
        self.assertTrue(snapshot)
        self.cli("verify","--end","missing",blocked=True)
        self.assertEqual(b.get(self.key)[1]["auto_snapshot"],snapshot)
        self.assertEqual(self.cli("result","--expect-turn","x",body="auto")["status"],"verified")

    def test_auto_declined_and_manual_ok(self):
        args=self.run_auto(True,False)
        self.assertIn("answer",self.cli("progress","--brief"))
        self.cli(*args,blocked=True)
        self.cli("verify-open")
        self.cli("result",body="OK")

    def test_auto_stop_blocks(self):
        args=self.run_auto()
        b.atomic(self.p/"stop.request","x")
        self.assertIn("answer",self.cli("progress","--brief"))
        self.cli(*args,blocked=True)

    def test_auto_inserted_turn(self):
        args=self.run_auto()
        original=list(self.app.history("t"))
        self.app.history.side_effect=lambda t:iter([turn("later"),*original])
        self.assertTrue(self.cli("progress","--brief")["history_changed"])
        self.assertEqual(self.cli(*args)["status"],"select_end")
        self.assertEqual(b.get(self.key)[1]["status"],"returned")

    def test_auto_modified_execution(self):
        args=self.run_auto()
        self.app.history.side_effect=lambda t:iter([turn("x"),turn("plan")])
        self.cli(*args,blocked=True)

    def test_progress_wait_release(self):
        b.save(self.s,status="executing")
        with patch.object(b,"worker_progress",side_effect=[dict(status="executing"),dict(status="needs_reconciliation")]),patch.object(b.time,"sleep") as sleep:
            self.assertEqual(self.cli("progress","--wait-seconds","60")["status"],"needs_reconciliation")
            sleep.assert_called_once()
            self.app.history.assert_not_called()
        self.cli("progress","--wait-seconds","91",blocked=True)
        self.cli("progress","--wait-seconds","-1",blocked=True)

    def test_auto_mcp_fields(self):
        import mcp_server as m
        def args(op,**kw):return m.arguments(dict(action=op,task=self.key,**kw))
        self.assertIn("--auto-verify",args("execute",card_id="a"*32,plan_hash="b"*64,decision="confirm",auto_verify=True))
        self.assertIn("--wait-seconds=60",args("progress",wait_seconds=60,brief=True))
        self.assertIn("--auto",args("verify-open",auto=True,expect_turn="x"))
        self.assertIn("--expect-turn=x",args("result",expect_turn="x",body="OK"))
        for op,kw in [("wait",dict(auto_verify=True)),("progress",dict(wait_seconds=True)),("progress",dict(wait_seconds=91)),
                      ("verify-open",dict(auto=True)),("verify-open",dict(auto=True,expect_turn="x",end="x")),
                      ("verify-open",dict(auto=True,expect_turn="x",report=True)),("tasks",dict(brief=True)),
                      ("result",dict(auto=True)),("start",dict(expect_turn="x"))]:
            with self.assertRaises(ValueError):args(op,**kw)

    def test_duo_recovery_dedup(self):
        self.parallel()
        self.cli("draft",body="独立草案甲")
        self.cli("reply","--round","0",body="独立草案乙")
        self.assertEqual(self.join()["prompt"].count("独立草案甲"),1)
        self.assertNotIn("独立草案甲",self.join()["discussion"])
        self.assertIn("独立草案乙",self.join()["discussion"])
        self.assertIn("独立草案甲",self.cli("open")["discussion"])
        self.cli("reply","--round","1","--wait","--wait-seconds","91",body="X",blocked=True)
        with patch.object(b,"wait_event") as wait,patch.object(b,"emit"):
            with patch.object(sys,"argv",["bridge","reply",self.key,"--round","1","--wait","--text","X"]):
                b.main()
            wait.assert_called_once_with(self.key,"codex",60)

    def test_mcp_combined_synthesis(self):
        import mcp_server as m
        b.save(self.s,protocol=2,settings=self.app.resume.return_value)
        review=self.cli("draft","--wait-open",body="draft-B")
        self.assertTrue(review["can_synthesize"])
        args=dict(action="draft",task=self.key,body="draft-B",synthesize=True,cwd=str(b.CWD))
        for receipt in (dict(task=self.key,status="sending",pending=1),
                        dict(task=self.key,status="waiting_join",pending=1,switched_to_join=True),
                        dict(status="BLOCKED",reason="busy")):
            with patch.object(m,"invoke",side_effect=[review,receipt]) as inv:
                out=m.call(args)
                self.assertEqual(inv.call_count,2)
                self.assertEqual(inv.call_args.args[0]["action"],"synthesize")
                self.assertEqual(out["status"],"synthesizing" if receipt["status"]=="sending" else receipt["status"])
                if out["status"]!="BLOCKED":self.assertEqual(out["discussion"],"draft-A")
        for action,value in (("wait",review),("draft",dict(review,status="waiting")),
                             ("draft",dict(review,can_synthesize=False)),("draft",dict(review,task="b"*16))):
            with patch.object(m,"invoke",return_value=value) as inv:
                self.assertEqual(m.call(dict(args,action=action)),value)
                inv.assert_called_once()
        with self.assertRaises(ValueError):m.arguments(dict(action="wait",task=self.key,synthesize=True))
        self.app.ask.return_value=("candidate","1")
        self.cli("synthesize")
        self.cli("synthesize",blocked=True)
        self.app.ask.assert_called_once()

    def test_mcp_stop_during_wait(self):
        import threading
        import mcp_server as m
        stop=threading.Event()
        def call(a,fixed):
            if a["action"]=="stop":
                stop.set()
                return dict(status="stop_requested")
            return dict(status="stopped" if stop.wait(2) else "timed_out")
        stream=io.StringIO()
        requests=[dict(id=i,method="tools/call",params=dict(name="duo_bridge",arguments=arg))
                  for i,arg in enumerate([dict(action="progress",wait_seconds=60),dict(action="stop")])]
        with patch.object(m,"call",side_effect=call),patch.object(sys,"stdout",stream),patch.object(sys,"stdin",io.StringIO("\n".join(map(json.dumps,requests)))):
            m.serve()
        results={r["id"]:json.loads(r["result"]["content"][0]["text"])["status"] for r in map(json.loads,stream.getvalue().splitlines())}
        self.assertEqual(results,{0:"stopped",1:"stop_requested"})

    def test_plain_confirmation(self):
        args=self.ready()
        self.app.call.return_value={"turn":{"id":"x"}}
        self.app.done={"x":turn("x")}
        self.app.rerouted=set()
        self.cli("execute",*args,"--decision","confirm")
        self.assertNotIn("补充要求",self.app.call.call_args.kwargs["input"][0]["text"])

    def test_no_action_direct(self):
        b.save(self.s,protocol=2,status="candidate",round=1)
        b.atomic(self.p/"round0_gemini.md","G")
        b.atomic(self.p/"round1_gemini.md","comment")
        b.atomic(self.p/"round1_codex.md","维持现状")
        self.app.history.return_value=iter([turn("0")])
        out=self.cli("finish","--round","1","--no-action")
        self.assertEqual(out["status"],"no_action")
        self.assertEqual(out["plan_sha256"],b.digest("维持现状"))
        self.assertFalse(out.get("card_id"))
        self.assertNotIn("confirmation_options",out)
        self.assertNotIn("no_action",b.BUSY)
        self.cli("verify-open",blocked=True)
        self.cli("archive")
        self.assertEqual(self.cli("restore")["status"],"no_action")
        self.assertEqual((b.publish(out)/"02 最终方案.md").read_text(),"维持现状")
        with patch.object(b,"emit") as emit:
            b.dispatch(b.argparse.Namespace(cmd="tasks"))
            emit.assert_called_once_with([])
            b.dispatch(b.argparse.Namespace(cmd="tasks",all=True))
            self.assertEqual(emit.call_args.args[0][0]["status"],"no_action")

    def test_no_action_join(self):
        self.parallel()
        self.cli("draft",body="G")
        self.cli("reply","--round","0",body="C")
        self.cli("reply","--round","1",body="无需改动")
        self.cli("finish","--round","1","--no-action")
        v=turn("joined")
        v["items"][0]["content"][0]["text"]="$duo"
        v["items"][-1]["text"]=self.join()["final"]
        self.assertIn("【讨论结论 ",v["items"][-1]["text"])
        self.app.history.side_effect=lambda t:iter([v,turn("base")])
        self.assertEqual(self.cli("anchor")["status"],"no_action")
        self.cli("verify-open",blocked=True)

    def report_args(self,issues=False):
        thread=str(b.uuid.uuid4())
        b.save(self.s,status="checking",thread=thread)
        self.app.metadata.return_value=self.app.resume.return_value
        self.app.history.side_effect=lambda t:iter([turn("0")])
        self.app.ask.return_value=("answer","next")
        out=self.cli("result",*(["--issues"] if issues else []),body="1. 问题甲\n2. 问题乙")
        return dict(action="start",from_task=self.key,verification_hash=out["verification_sha256"],
                    selection_id=out["selection_id"],body="1. 问题甲")

    def start_followup(self,args):
        import mcp_server as m
        out=io.StringIO()
        with patch.object(sys,"argv",["bridge",*m.arguments(args)]),patch.object(sys,"stdin",io.StringIO(args["body"])),patch.object(sys,"stdout",out):
            b.main()
        return json.loads(out.getvalue().splitlines()[0])

    def test_followup_repeat_and_reopen(self):
        import mcp_server as m
        args=self.report_args()
        first=self.start_followup(args)
        self.assertEqual(first["thread"],self.s["thread"])
        self.assertIn(b.FOLLOWUP,self.app.ask.call_args.args[1])
        self.assertNotIn("问题乙",self.app.ask.call_args.args[1])
        path,state=b.get(first["task"])
        self.assertEqual(state["from_task"],self.key)
        self.assertEqual((path/"request.md").read_text(),args["body"])
        self.assertEqual(state["selection_digest"],b.digest(args["body"]))
        with patch.object(self.app,"history",side_effect=b.PendingAnchor("busy")):
            self.assertEqual(self.start_followup(args)["status"],"already_submitted")
        with self.assertRaises(SystemExit):self.start_followup(dict(args,body="changed"))
        reopen=m.arguments(dict(action="verify-open",task=self.key,report=True))
        new=self.cli("verify-open","--report")
        self.assertIn("--report",reopen)
        self.assertIn("问题乙",new["report"])
        other=dict(args,selection_id=new["selection_id"],body="2. 问题乙")
        with self.assertRaises(SystemExit):self.start_followup(other)
        b.save(state,status="no_action")
        self.assertEqual(self.start_followup(args)["task"],first["task"])
        self.assertNotEqual(self.start_followup(other)["task"],first["task"])
        self.assertEqual(self.app.ask.call_count,2)
        self.assertEqual(b.get(self.key)[1]["status"],"verified")

    def test_followup_join(self):
        args=self.report_args(True)
        self.mock_writer(self.s["thread"])
        receipt=self.start_followup(args)
        self.assertEqual(receipt["status"],"waiting_join")
        with patch.dict(b.os.environ,CODEX_THREAD_ID=self.s["thread"]):
            self.assertIn(b.FOLLOWUP,self.join()["prompt"])
        self.app.ask.assert_not_called()

    def test_followup_subjects_and_history(self):
        expected={}
        for key, title, prefix in [("a"*16,"修复状态误判",b.LEGACY_FOLLOWUP),
                                   ("b"*16,"优化确认卡","")]:
            path=b.ROOT/key
            path.mkdir(exist_ok=True)
            body="【用户选中项】\n① "+title+"\n② 检查提示词\n\n【客观核查依据】\n证据"
            state=dict(self.s,task=key,protocol=2,from_task="c"*16,
                       verification_hash="d"*64,selection_digest=b.digest(body))
            b.atomic(path/"request.md",prefix+body)
            b.atomic(path/"round0_codex.md","independent")
            b.atomic(path/"round0_gemini.md","无标题")
            b.save(state,status="issues")
            expected[key]="跟进 · ① "+title+" ② 检查提示词"
            dest=b.publish(state)
            self.assertIn(title,dest.name)
            for output in ((dest/"01 讨论过程.md").read_text(),b.discussion(path,state)):
                self.assertIn(body,output)
                self.assertNotIn("以下事项来自上一轮",output)
            self.assertEqual(b.prompt(path,0).count(b.FOLLOWUP),1)
            self.assertEqual((path/"request.md").read_text(),prefix+body)
            renamed=dest.with_name(state["created"][:10]+" · 原有目录"+key[:1])
            dest.rename(renamed)
            self.assertEqual(b.publish(state),renamed)
        with patch.object(b,"emit") as emit:
            b.dispatch(b.argparse.Namespace(cmd="tasks"))
            self.assertEqual({r["task"]:r["subject"] for r in emit.call_args.args[0]},expected)
            b.dispatch(b.argparse.Namespace(cmd="verify-open",task=None,end=None))
            self.assertEqual({r["task"]:r["subject"] for r in emit.call_args.args[0]["tasks"]},expected)

    def test_followup_prompt_parity(self):
        args=self.report_args()
        first=self.start_followup(args)
        direct=self.app.ask.call_args.args[1]
        _,state=b.get(first["task"])
        b.save(state,status="no_action")
        args["selection_id"]=self.cli("verify-open","--report")["selection_id"]
        self.mock_writer(self.s["thread"])
        self.start_followup(args)
        with patch.dict(b.os.environ,CODEX_THREAD_ID=self.s["thread"]):
            self.assertEqual(self.join()["prompt"],direct)
        for text in ("提交前不查看对方本轮初稿","本轮仅讨论","维持现状",b.FOLLOWUP):
            self.assertEqual(direct.count(text),1)

    def test_literal_template_in_request(self):
        body=b.LEGACY_FOLLOWUP+"用户引用的提示词"
        b.atomic(self.p/"request.md",body)
        self.assertEqual(b.prompt(self.p,0),b.FIRST+body)
        self.assertEqual(b.request_subject(self.p,self.s,65),body[:65])
        b.save(self.s,from_task="d"*16,selection_digest=b.digest(body))
        self.assertEqual(b.request_body(self.p,self.s),body)

    def test_followup_mismatch(self):
        import mcp_server as m
        args=self.report_args()
        with self.assertRaises(ValueError):m.arguments(dict(action="finish",task=self.key,round=1,disputed=True,no_action=True))
        self.assertIn("--no-action",m.arguments(dict(action="finish",task=self.key,round=1,no_action=True)))
        with self.assertRaises(ValueError):m.arguments(dict(args,selection_id=""))
        for bad in (dict(thread=str(b.uuid.uuid4())),dict(verification_hash="0"*64),dict(selection_id="0"*32)):
            with self.assertRaises(SystemExit):self.start_followup(dict(args,**bad))
        b.atomic(self.p/"verification.md","changed")
        with self.assertRaises(SystemExit):self.start_followup(args)
        self.app.ask.assert_not_called()

    def test_progress_desktop_busy_after_return(self):
        b.save(self.s,status="returned",execution_turn_id="original")
        self.app.history.side_effect=b.PendingAnchor("新一轮正在运行")
        view=self.cli("progress")
        self.assertEqual(view["status"],"returned")
        self.assertTrue(view["history_changed"])
        self.assertNotIn("answer",view)
        self.app.history.side_effect=b.Blocked("目录错误")
        self.cli("progress",blocked=True)

    def test_verify_worker_liveness(self):
        for stage in ("dispatching","executing"):
            b.save(self.s,status=stage)
            with b.lock(self.key):
                for cmd in ("progress","verify-open"):
                    self.assertEqual(self.cli(cmd)["status"],stage)
            for cmd in ("progress","verify-open"):
                self.assertEqual(self.cli(cmd)["status"],"needs_reconciliation")
            self.assertEqual(b.get(self.key)[1]["status"],stage)
        self.app.history.assert_not_called()

    def test_handoff_after_interruption(self):
        self.ready()
        b.save(b.get(self.key)[1],status="execution_interrupted",execution_turn_id="exec")
        self.app.history.side_effect=lambda t:iter([turn("manual"),turn("exec","interrupted"),turn("plan")])
        self.assertEqual(self.cli("verify-open")["status"],"select_end")
        self.assertEqual(len(self.cli("verify-open","--end","manual")["turns"]),2)

    def test_no_card_after_archive(self):
        args=self.ready()
        self.cli("archive")
        self.cli("restore")
        self.cli("execute",*args,"--decision","confirm",blocked=True)
        self.app.call.assert_not_called()

    def test_card_cancel(self):
        args=self.ready()
        self.assertEqual(self.cli("decline",*args)["status"],"desktop_only")
        self.cli("execute",*args,"--decision","confirm",blocked=True)
        self.app.call.assert_not_called()

    def test_invalid_target(self):
        args=self.ready()
        for fields in [dict(mode="join"),dict(status="disputed"),dict(card_until=0),dict(settings=dict(model="x"))]:
            orig=b.get(self.key)[1]
            b.save(dict(orig),**fields)
            self.cli("execute",*args,"--decision","confirm",blocked=True)
            b.save(orig)
        self.cli("execute",*args,"--decision","adjust",blocked=True)
        self.cli("execute",*args[:-1],"e"*64,"--decision","confirm",blocked=True)
        self.app.history.side_effect=lambda t:iter([turn("extra")])
        self.cli("execute",*args,"--decision","confirm",blocked=True)
        self.app.call.assert_not_called()

    def test_execute_adjust_once(self):
        args=self.ready()
        self.app.call.return_value={"turn":{"id":"x"}}
        self.app.history.side_effect=[iter([turn("plan")]),iter([turn("x")]),iter([turn("x")]),iter([turn("x"),turn("plan")])]
        self.app.done={"x":turn("x")}
        self.app.rerouted=set()
        out=self.cli("execute",*args,"--decision","adjust",body="仅改标题")
        self.assertEqual(out["execution_turn_id"],"x")
        self.assertIn("先判断补充要求",self.app.call.call_args.kwargs["input"][0]["text"])
        self.assertTrue(self.app.call.call_args.kwargs["input"][0]["text"].endswith("仅改标题"))
        self.assertEqual(self.cli("progress")["status"],"returned")
        self.cli("execute",*args,"--decision","confirm",blocked=True)
        self.assertEqual(self.app.call.call_count,1)
        self.assertEqual(self.cli("verify-open")["status"],"checking")

    def test_interactive_no_retry(self):
        args=self.ready()
        self.app.call.return_value={"turn":{"id":"x"}}
        self.app.done={}
        self.app.next.side_effect=b.Blocked("需要交互授权")
        self.cli("execute",*args,"--decision","confirm")
        out=self.cli("progress")
        self.assertEqual(out["failure"]["delivery"],"accepted")
        self.assertEqual(out["status"],"execution_interrupted")
        self.cli("execute",*args,"--decision","confirm",blocked=True)
        self.assertEqual(self.app.call.call_count,1)

    def test_unknown_delivery_reconcile(self):
        args=self.ready()
        self.app.call.side_effect=BrokenPipeError()
        out=self.cli("execute",*args,"--decision","confirm")
        self.assertEqual(out["failure"]["delivery"],"unknown")
        self.cli("execute",*args,"--decision","confirm",blocked=True)
        v=turn("later")
        self.app.history.side_effect=lambda t:iter([v,turn("plan")])
        self.cli("reconcile",blocked=True)
        v["items"][0]["content"]=self.app.call.call_args.kwargs["input"]
        self.assertEqual(self.cli("reconcile")["execution_turn_id"],"later")
        self.assertEqual(self.app.call.call_count,1)

    def test_cross_channel_payloads(self):
        self.parallel()
        self.assertEqual(self.join()["prompt"],b.FIRST+"question")
        self.cli("draft",body="G")
        first=self.cli("reply","--round","0","--wait",body="C")
        self.cli("reply","--round","1",body="P")
        self.cli("send","--round","2",body="change")
        second=self.cli("wait","--side","codex","--seconds","0")
        self.assertNotIn("discussion",first)
        self.assertNotIn("discussion",second)
        self.assertEqual(second["prompt"],self.join()["prompt"])
        self.key="a"*16
        b.save(self.s,protocol=2,settings=self.app.resume.return_value)
        self.cli("draft",body="G")
        self.app.ask.return_value=("P","1")
        self.cli("synthesize")
        self.assertEqual(first["prompt"],self.app.ask.call_args.args[1])
        self.app.ask.return_value=("P2","2")
        self.cli("send","--round","2",body="change")
        self.assertEqual(second["prompt"],self.app.ask.call_args.args[1])

    def test_gemini_first_late(self):
        self.parallel()
        self.assertTrue(self.cli("draft","--wait-open","--wait-seconds","0",body="G")["initial"])
        self.cli("reply","--round","0",body="C")
        self.cli("reply","--round","1",body="P")
        late=self.cli("wait","--side","gemini","--initial","--seconds","0")
        self.assertEqual(late["answer"],"P")
        self.assertEqual(late["discussion"],"C")

    def test_exec_mcp(self):
        import mcp_server as m
        data=dict(action="execute",task=self.key,card_id="a"*32,plan_hash="b"*64,decision="confirm")
        self.assertIn("--decision=confirm",m.arguments(data))
        for extra in [dict(body="untrusted"),dict(decision="adjust"),dict(thread="new"),dict(decision="ok")]:
            with self.assertRaises((KeyError,ValueError)):m.arguments(dict(data,**extra))
        self.assertNotIn("title",m.arguments(dict(data,decision="adjust",body="title")))
        self.assertIn("--initial",m.arguments(dict(action="wait",task=self.key,initial=True)))

    def test_seal(self):
        self.cli("open",blocked=True)
        self.cli("send",body="x",blocked=True)
        self.cli("draft",body="draft-B")
        self.cli("draft",body="overwrite",blocked=True)
        self.assertIn("draft-A",self.cli("open")["discussion"])

    def test_cycles(self):
        self.cli("draft",body="draft-B")
        for i in range(1,6):
            self.app.ask.return_value=("proposal",str(i))
            self.cli("send",body="review")
        self.cli("send","--round","5",body="stale",blocked=True)
        self.assertEqual(self.app.ask.call_count,5)
        self.app.history.return_value=iter([turn("extra")])
        self.cli("finish",blocked=True)
        self.app.history.return_value=iter([turn("5")])
        self.cli("finish")
        self.assertEqual((self.p/"final_plan.md").read_text(),"proposal")

    def test_safe_consume(self):
        f=b.ROOT.parent/"inbox"/"fresh.txt"
        b.private_dir(f.parent)
        f.write_text("gemini")
        out=self.cli("draft","--consume","--input-file",str(f),"--wait-open")
        self.assertIn("draft-A",out["discussion"])
        self.assertFalse(f.exists())
        f.write_text("changed")
        self.cli("draft","--consume","--input-file",str(f),blocked=True)
        self.assertTrue(f.exists())
        a=b.argparse.Namespace(consume=True,input_file=str(f))
        b.read_body(a)
        f.rename(f.with_suffix(".md"))
        f.write_text("different")
        with patch.object(sys,"stderr",io.StringIO()):
            b.cleanup(a)
        self.assertEqual(f.read_text(),"different")
        self.cli("draft","--consume","--text","unsafe",blocked=True)

    def test_short_text(self):
        self.cli("draft","--text","x"*2049,blocked=True)
        self.cli("draft","--text","$(not-a-command)")
        self.assertIn("$(not-a-command)",self.cli("open")["discussion"])

    def test_join_long_and_anchor(self):
        self.start_join()
        self.join()
        self.cli("reply","--round","0",body="A")
        out=self.cli("draft","--wait-open",body="B")
        self.assertIn("A",out["discussion"])
        self.cli("wait","--side","codex","--seconds","91",blocked=True)
        self.cli("wait","--side","gemini","--seconds","301",blocked=True)
        for n in range(1,6):
            self.cli("send","--round",str(n),body="audit")
            out=self.cli("wait","--side","codex")
            self.assertEqual((out["round"],out["prompt"]),(n,b.prompt(b.ROOT/self.key,n)))
            self.cli("reply","--round",str(n),body=f"plan {n}")
            out=self.cli("wait","--side","gemini","--seconds","300")
            self.assertEqual(out["answer"],f"plan {n}")
        v=turn("joined")
        v["items"][0]["content"][0]["text"]="$duo"
        def and_publish(_):
            out=self.cli("wait","--side","codex")
            v["items"][-1]["text"]=out["final"]
            self.app.history.side_effect=lambda t:iter([v,turn("base")])
        with patch.object(b.time,"sleep",side_effect=and_publish):
            out=self.cli("finish","--round","5","--wait-anchor")
        self.assertEqual(out["final_plan_turn_id"],"joined")
        self.app.history.side_effect=lambda t:iter([turn("execute"),v])
        self.assertEqual(len(self.cli("verify")["turns"]),1)

    def test_cancel_during_wait(self):
        self.start_join()
        self.join()
        with patch.object(b.time,"sleep",side_effect=lambda _:self.cli("cancel")):
            out=self.cli("draft","--wait-open",body="private B")
        self.assertEqual(out["status"],"cancelled")
        self.assertNotIn("discussion",out)

    def test_wait_blind(self):
        self.start_join()
        self.join()
        self.cli("draft",body="hidden")
        self.assertNotIn("hidden",str(self.cli("wait","--side","codex","--seconds","0")))
        self.assertEqual(self.cli("wait","--side","gemini","--seconds","0")["status"],"waiting")

    def test_direct_wait_unlocked(self):
        b.save(self.s,status="sending",pending=0)
        def submit(_):
            with b.lock(self.key):
                b.save(self.s,status="review")
        with patch.object(b.time,"sleep",side_effect=submit):
            self.assertIn("draft-A",self.cli("draft","--wait-open",body="B")["discussion"])

    def test_verify_scope(self):
        b.save(self.s,status="awaiting_execution",final_plan_turn_id="0")
        self.app.history.side_effect=lambda t:iter(map(turn,["unrelated","2","1","0","prior"]))
        self.cli("verify",blocked=True)
        b.atomic(self.p/"final_plan.md","approved")
        rows=self.cli("verify","--end","2")["turns"]
        self.assertEqual(rows,["用户\nuser 1\n\nCodex\nresult 1","用户\nuser 2\n\nCodex\nresult 2"])
        self.cli("result","--issues",body="pending")
        self.assertEqual(b.get(self.key)[1]["status"],"issues")

    def test_recover(self):
        b.save(self.s,status="interrupted",pending=1,active_turn="r1")
        self.app.history.return_value=iter([turn("r1")])
        self.cli("recover")
        self.assertEqual(b.get(self.key)[1]["status"],"candidate")
        self.app.ask.assert_not_called()

    def test_exclusive_lock(self):
        with b.lock(self.key):
            self.cli("cancel",blocked=True)
        self.cli("cancel")
        self.cli("send",body="x",blocked=True)

    def test_busy(self):
        for state in ["active","systemError"]:
            with self.assertRaises(b.Blocked):
                b.check_thread(dict(cwd=str(b.CWD),source="vscode",status=dict(type=state)))

    def test_missing_anchor(self):
        b.save(self.s,status="awaiting_execution",final_plan_turn_id="gone")
        self.app.history.return_value=iter([turn("x")])
        self.cli("bounds",blocked=True)

    def test_wrong_project(self):
        b.save(self.s,cwd="/not-this-one")
        self.cli("open",blocked=True)

    def test_list_unique_pages(self):
        ids=["0","1","1","2","3","4","5","6","7","0","8"]
        data=[dict(id=k,source="vscode",cwd=str(b.CWD),preview="title",updatedAt=1,status=dict(type="idle")) for k in ids]
        self.app.call.return_value={"data":data,"nextCursor":None}
        def read(cursor):
            with patch.object(b,"emit") as e:
                b.choices(type("Args",(),{"cursor":cursor}))
                return e.call_args.args[0]
        first=read(None)
        rest=read(first["more"])
        self.assertEqual([x["id"] for x in first["choices"]+rest["choices"]],list("012345678"))
        self.assertIsNone(rest["more"])

    def test_dispute_unbinds(self):
        b.save(self.s,status="candidate",round=1)
        b.atomic(self.p/"round1_codex.md","unresolved")
        self.app.history.return_value=iter([turn("0")])
        self.cli("finish","--disputed")
        self.assertNotIn(b.get(self.key)[1]["status"],b.LOCKED)
        self.assertFalse((self.p/"final_plan.md").exists())
        self.assertEqual((self.p/"disputed_plan.md").read_text(),"unresolved")
        with patch.object(b,"emit") as out:
            b.run(b.argparse.Namespace(cmd="tasks"))
            out.assert_called_once_with([])

    def failure(self,stage):
        t=str(b.uuid.uuid4())
        self.app.metadata.return_value=self.app.resume.return_value
        self.app.history.return_value=iter([turn("old")])
        getattr(self.app,stage).side_effect=b.Blocked("test")
        with patch.object(b,"stdin",return_value="abc"),patch.object(b,"emit"),self.assertRaises(b.Blocked):
            b.init(b.argparse.Namespace(thread=t,auto_review=False))
        return next(s for s in b.states() if s["thread"]==t)

    def test_before_dispatch_unbinds(self):
        self.assertEqual(self.failure("resume")["status"],"cancelled")
        self.app.ask.assert_not_called()

    def test_uncertain_dispatch_keeps_lock(self):
        s=self.failure("ask")
        self.assertIn(s["status"],b.LOCKED)
        self.assertIsNone(s["active_turn"])
        self.assertEqual(self.app.ask.call_args.args[1],b.FIRST+"abc")
        self.assertEqual((b.ROOT/s["task"]/"request.md").read_text(),"abc")

    def test_settings_missing_and_changed(self):
        for change in [dict(model="other"),dict(reasoningEffort="xhigh"),dict(reasoningEffort=None)]:
            expected=dict(model="m",reasoningEffort="high")
            with self.assertRaises(b.Blocked):
                b.confirm_settings(dict(expected,**change),expected)

    def test_use_latest_user_setting(self):
        self.cli("draft",body="draft-B")
        self.app.ask.return_value=("result","1")
        self.cli("send",body="a")
        self.app.resume.return_value=dict(model="m",reasoningEffort="xhigh")
        self.app.ask.return_value=("result","2")
        self.cli("send",body="b")
        h=b.get(self.key)[1]["round_settings"]
        self.assertEqual([h[k]["reasoningEffort"] for k in ["1","2"]],["high","xhigh"])

    def mock_writer(self, thread="t"):
        self.app.resume.side_effect=b.RpcError("thread/resume",dict(code=-32600,message="thread already has an active writer"))
        self.app.metadata.return_value=self.app.resume.return_value
        self.app.history.side_effect=lambda _:iter([turn("0")])
        self.app.call.return_value=dict(thread=dict(id=thread,cwd=str(b.CWD),name="合作",source="vscode",
                                                   status={"type":"notLoaded"},**self.app.resume.return_value))

    def test_writer_before_draft(self):
        thread=str(b.uuid.uuid4())
        self.mock_writer(thread)
        with patch.object(b,"stdin",return_value="question"),patch.object(b,"emit") as out:
            b.init(b.argparse.Namespace(thread=thread,auto_review=False))
        out.assert_called_once()
        receipt=out.call_args.args[0]
        self.assertEqual((receipt["status"],receipt["pending"],receipt["title"]),("waiting_join",0,"合作"))
        self.key=receipt["task"]
        self.cli("draft",body="sealed")
        with patch.dict(b.os.environ,CODEX_THREAD_ID=thread):
            self.assertEqual(self.join()["prompt"],b.FIRST+"question")
            first=self.cli("reply","--round","0","--wait",body="answer")
            self.assertEqual(first["prompt"],b.SYNTH+"\n\n【Gemini 独立初稿】\nsealed")
        self.app.ask.assert_not_called()

    def test_writer_synthesis_continuity(self):
        b.save(self.s,protocol=2,settings=self.app.resume.return_value)
        self.cli("draft",body="draft-B")
        self.mock_writer()
        r=self.cli("synthesize","--receipt")
        self.assertEqual((r["task"],r["pending"],r["switched_to_join"]),(self.key,1,True))
        self.cli("synthesize","--receipt",blocked=True)
        self.assertFalse((self.p/"round1_gemini.md").exists())
        with patch.dict(b.os.environ,CODEX_THREAD_ID="t"):
            self.assertEqual(self.join()["prompt"],b.SYNTH+"\n\n【Gemini 独立初稿】\ndraft-B")
            self.cli("reply","--round","1",body="plan")
            self.cli("finish","--round","1")
            answer=self.join()["final"]
            v=turn("joined")
            v["items"][0]["content"][0]["text"]="$duo"
            v["items"][-1]["text"]=answer
            self.app.history.side_effect=lambda _:iter([v,turn("0")])
            self.assertEqual(self.cli("anchor")["final_plan_turn_id"],"joined")
        self.app.ask.assert_not_called()

    def test_writer_followup_no_extra_wait(self):
        self.cli("draft",body="G")
        b.save(self.s,protocol=2,settings=self.app.resume.return_value)
        self.app.ask.return_value=("plan","0")
        self.cli("synthesize")
        self.mock_writer()
        args=("send","--round","2","--receipt","--wait","--wait-seconds","90")
        with patch.object(b,"wait_event",side_effect=AssertionError):
            out=self.cli(*args,body="changes")
            self.assertEqual((out["status"],out["pending"]),("waiting_join",2))
            self.cli(*args,body="different",blocked=True)
        with patch.dict(b.os.environ,CODEX_THREAD_ID="t"):
            payload=self.join()
            self.assertEqual(payload["prompt"],"联合互审第 2 轮。"+b.SYNTH+"\n\n【Gemini 审查意见】\nchanges")
            self.assertIn("plan",payload["discussion"])
        self.assertEqual(self.app.ask.call_count,1)

    def test_writer_recheck(self):
        self.cli("draft",body="G")
        b.save(self.s,protocol=2,settings=self.app.resume.return_value)
        self.mock_writer()
        self.app.history.side_effect=lambda _:iter([turn("changed")])
        self.cli("synthesize",blocked=True)
        self.app.history.side_effect=lambda _:iter([turn("0")])
        self.app.call.return_value["thread"]["model"]="changed"
        self.cli("synthesize",blocked=True)
        self.app.resume.side_effect=b.RpcError("turn/start",dict(message="already has an active writer"))
        self.cli("synthesize",blocked=True)
        self.assertEqual(b.get(self.key)[1]["status"],"review")
        self.app.ask.assert_not_called()

    def test_execution_writer_revokes_card(self):
        args=self.ready()
        self.mock_writer()
        out=self.cli("execute",*args,"--decision","adjust",body="仅标题")
        self.assertEqual((out["status"],out["reason"],out["sent"],out["adjustment"]),
                         ("desktop_only","active_writer",False,"仅标题"))
        self.assertIsNone(b.get(self.key)[1]["card_id"])
        self.assertEqual(b.get(self.key)[1]["status"],"awaiting_execution")
        self.cli("execute",*args,"--decision","confirm",blocked=True)
        self.app.call.assert_not_called()

    def test_short_labels(self):
        import mcp_server as m
        row=dict(status="idle",title="合作",updated="12-07 22:40",model="m",reasoningEffort="high")
        self.assertEqual(b.label(row),"合作 · 12-07 22:40 · m/high")
        self.assertIn("新建对话",m.options(dict(choices=[])))
        self.assertTrue(b.label(dict(row,status="bound")).endswith("讨论中"))
        self.assertTrue(b.label(dict(row,status="active")).endswith("执行中"))
        self.assertLessEqual(len(b.label(dict(row,title="字"*70)).split(" · ")[0]),40)

    def test_writer_error(self):
        e=b.RpcError("thread/resume",dict(code=-32600,message="thread t already has an active writer"))
        self.assertEqual(e.details["kind"],"ACTIVE_WRITER")
        self.assertFalse(e.details["sent"])
        self.assertNotIn("sent",b.RpcError("turn/start",dict(message="already has an active writer")).details)

    def test_branch_mid_review(self):
        self.cli("draft",body="B")
        self.app.metadata.return_value=self.app.resume.return_value
        self.app.fork.return_value="child"
        self.app.ask.return_value=("proposal","1")
        self.cli("send","--fork",body="comment")
        self.app.resume.assert_not_called()
        self.assertEqual(b.get(self.key)[1]["thread"],"child")
        self.assertEqual(self.app.ask.call_args.args[0]["thread"],"child")

    def test_tilde_inbox_and_consume(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)/"inbox"
            folder.mkdir(mode=0o700)
            f=folder/"input.txt"
            f.write_text("hello")
            # Keep the real tilde expansion while routing all file I/O to the test directory.
            relative=Path(b.os.path.relpath(tmp,Path.home()))
            root=Path.home()/relative
            inbox=Path("~")/relative/"inbox"
            with patch.object(b,"ROOT",root/"sessions"):
                owner=b.argparse.Namespace()
                self.assertEqual(b.stdin(inbox/"input.txt",owner),"hello")
                self.assertTrue(owner.consumed[0].samefile(f))
                with self.assertRaises(b.Blocked):
                    b.stdin(inbox/".."/"input.txt")
                link=folder/"link.txt"
                link.symlink_to(f)
                with self.assertRaises(OSError):
                    b.stdin(inbox/"link.txt")
                b.cleanup(owner)
                self.assertFalse(f.exists())

    def test_input_file(self):
        with tempfile.TemporaryDirectory() as d,patch.object(b,"ROOT",Path(d)/"sessions"):
            folder=Path(d)/"inbox"
            folder.mkdir(mode=0o700)
            f=folder/"q.txt"
            f.write_text("hello")
            self.assertEqual(b.stdin(str(f)),"hello")
            link=folder/"link.txt"
            link.symlink_to(f)
            with self.assertRaises(OSError):b.stdin(str(link))
            with self.assertRaises(b.Blocked):b.stdin(str(Path(d)/"q.txt"))

    def start_join(self):
        self.thread=str(b.uuid.uuid4())
        self.app.metadata.return_value=self.app.resume.return_value
        self.app.history.side_effect=lambda t: iter([turn("base")])
        with patch.object(b,"emit") as out,patch.object(b,"stdin",return_value="question"):
            b.init(b.argparse.Namespace(thread=self.thread,auto_review=False,join=True))
            self.key=out.call_args.args[0]["task"]
        self.p=b.ROOT/self.key
        env=patch.dict(b.os.environ,CODEX_THREAD_ID=self.thread)
        env.start()
        self.addCleanup(env.stop)
        self.app.resume.assert_not_called()
        self.app.ask.assert_not_called()

    def join(self):
        with patch.object(b,"emit") as out:
            b.join_task()
            return out.call_args.args[0]

    def parallel(self):
        self.start_join()
        path,state=b.get(self.key)
        b.save(state,parallel=True)
        self.join()

    def test_parallel_readonly_wait(self):
        self.parallel()
        self.cli("reply","--round","0",body="independent A")
        out=self.cli("draft","--wait-open",body="independent B")
        self.assertEqual(out["status"],"synthesizing")
        def view():
            with patch.object(b,"lock",side_effect=AssertionError),patch.object(b,"save",side_effect=AssertionError),patch.object(Path,"mkdir",side_effect=AssertionError):
                return self.cli("wait","--side","codex","--seconds","0")
        self.assertIn("independent B",view()["prompt"])
        self.assertNotIn("discussion",view())
        self.assertFalse((self.p/"round1_gemini.md").exists())
        self.cli("reply","--round","1",body="proposal")
        self.cli("send","--round","2","--wait","--wait-seconds","0",body="correction")
        self.assertTrue(view()["prompt"].endswith("correction"))
        self.cli("reply","--round","2",body="final plan")
        self.cli("finish","--round","2")
        with b.lock(self.key):
            self.assertTrue(view()["final"].startswith("final plan"))
        with patch.dict(b.os.environ,CODEX_THREAD_ID="wrong"):
            self.cli("wait","--side","codex","--seconds","0",blocked=True)
        (self.p/"round2_codex.md").write_text("changed")
        self.cli("wait","--side","codex","--seconds","0",blocked=True)

    def test_parallel_other_order(self):
        self.parallel()
        self.cli("draft",body="B")
        self.assertNotIn("discussion",self.join())
        out=self.cli("reply","--round","0","--wait",body="A")
        self.assertEqual((out["status"],out["round"]),("answering",1))
        self.cli("reply","--round","1",body="p")
        self.cli("finish","--round","1")
        self.app.history.side_effect=lambda _:iter([turn("interruption"),turn("base")])
        request=self.cli("reconfirm")
        self.assertEqual(request["status"],"confirm_required")
        self.cli("reconfirm","--after","stale",blocked=True)
        self.cli("reconfirm","--after",request["after"])
        v=turn("new")
        v["items"][0]["content"][0]["text"]="$duo"
        v["items"][-1]["text"]=self.join()["final"]
        self.app.history.side_effect=lambda _:iter([v,turn("interruption"),turn("base")])
        self.assertEqual(self.cli("anchor")["final_plan_turn_id"],"new")
        self.assertEqual(b.get(self.key)[1]["reconfirmations"][0]["previous"],"base")

    def test_direct_synthesis(self):
        self.s["settings"]=self.app.resume.return_value
        b.save(self.s)
        self.cli("synthesize",blocked=True)
        self.cli("draft",body="B")
        self.app.ask.return_value=("proposal","plan")
        self.assertEqual(self.cli("synthesize")["answer"],"proposal")
        self.cli("synthesize",blocked=True)
        self.assertEqual(self.app.ask.call_count,1)

    def test_verify_auto(self):
        b.save(self.s,status="awaiting_execution",final_plan_turn_id="0")
        b.atomic(self.p/"final_plan.md","approved")
        v=turn("1")
        self.app.history.side_effect=lambda _:iter([v,turn("0")])
        self.assertEqual(self.cli("verify-open")["status"],"select_end")
        v["items"][0]["content"][0]["text"]="按定稿执行"
        self.assertEqual(self.cli("verify-open")["plan"],"approved")
        self.app.history.side_effect=lambda _:iter([turn("2"),v,turn("0")])
        self.assertEqual(self.cli("verify-open")["status"],"select_end")
        self.assertEqual(len(self.cli("verify-open","--end","1")["turns"]),1)

    def test_mcp_args(self):
        import mcp_server as m
        for invalid in (dict(action="shell"),dict(action="result",task=self.key,body="x",path="/tmp/x"),dict(action="wait",task="--help")):
            with self.assertRaises(ValueError):m.arguments(invalid)
        self.assertNotIn("$(echo test)",m.arguments(dict(action="draft",body="$(echo test)",task=self.key)))
        self.assertIn("--disputed",m.arguments(dict(action="finish",task=self.key,round=1,disputed=True,toolSummary="Finish")))
        with tempfile.TemporaryDirectory() as d1, tempfile.TemporaryDirectory() as d2:
            self.assertEqual(m.resolve_project(dict(action="tasks",cwd=d1)),Path(d1).resolve())
            self.assertEqual(m.resolve_project(dict(action="tasks",cwd=d2)),Path(d2).resolve())
            for bad in ({},dict(cwd="relative"),dict(cwd="/"),dict(cwd=str(Path(d1)/"missing"))):
                with self.assertRaises(ValueError):m.resolve_project(bad)
            with self.assertRaises(ValueError):m.resolve_project(dict(cwd=d2),fixed=Path(d1).resolve())
            self.assertEqual(m.tool_def(None)["inputSchema"]["required"],["action","cwd"])

    def test_title_duplicates(self):
        data=[dict(id=k,source="vscode",cwd=str(b.CWD),name="same",updatedAt=1,status=dict(type="idle")) for k in "1234567"]
        self.app.call.return_value={"data":data,"nextCursor":None}
        with patch.object(b,"emit") as e:
            self.assertIsNone(b.choices(b.argparse.Namespace(),"same"))
            self.assertEqual(len(e.call_args.args[0]["choices"]),5)
            self.assertNotIn("writer_status",e.call_args.args[0]["choices"][0])
            data[0]["name"]="unique"
            self.assertEqual(b.choices(b.argparse.Namespace(),"unique")["id"],"1")
            self.assertIsNone(b.choices(b.argparse.Namespace(),"uni"))
        self.app.ask.assert_not_called()

    def test_archive(self):
        self.cli("archive",blocked=True)
        b.save(self.s,status="awaiting_execution")
        self.assertEqual(self.cli("archive")["status"],"archived")
        self.cli("verify-open",blocked=True)
        self.assertEqual(self.cli("restore")["status"],"awaiting_execution")
        self.assertEqual((self.p/"request.md").read_text(),"Q")

    def test_incremental(self):
        self.parallel()
        self.cli("draft",body="A")
        self.cli("reply","--round","0",body="B")
        self.cli("reply","--round","1",body="first")
        self.cli("send","--round","2",body="next")
        out=self.cli("wait","--side","codex","--seconds","0")
        self.assertNotIn("discussion",out)
        self.assertEqual(out["previous_round"],1)
        self.assertIn("first",self.join()["discussion"])

    def setup_anchor(self):
        self.parallel()
        self.cli("draft",body="independent")
        self.cli("reply","--round","0",body="A")
        self.cli("reply","--round","1",body="plan")
        self.cli("finish","--round","1")
        v=turn("live","interrupted")
        v.update(error=None,completedAt=None)
        v["items"][0]["content"][0]["text"]="$duo"
        v["items"][-1].update(phase="commentary",text="正在生成")
        self.app.history.side_effect=lambda _:iter([v,turn("base")])
        return v

    def test_live_interrupted_to_complete(self):
        v=self.setup_anchor()
        body=self.join()["final"]
        def progress(_):
            with b.lock(self.key):
                self.assertEqual(b.get(self.key)[1]["status"],"finalizing")
            v.update(status="completed",completedAt=123)
            v["items"].append(dict(type="agentMessage",phase="final_answer",text=body))
        with patch.object(b.time,"sleep",side_effect=progress) as sleep,patch.object(b,"emit") as out:
            b.wait_anchor(self.key,60)
            sleep.assert_called_once()
            self.assertEqual(out.call_args.args[0]["final_plan_turn_id"],"live")

    def test_interrupted_timeout(self):
        self.setup_anchor()
        self.assertEqual(self.cli("anchor")["status"],"finalizing")
        self.assertNotIn("final_plan_turn_id",b.get(self.key)[1])
        self.assertFalse((self.p/"final_plan.md").exists())

    def test_interrupted_reject(self):
        v=self.setup_anchor()
        for attr in [dict(error={"code":"failed"}),dict(completedAt=10),dict(status="cancelled"),dict(status="failed")]:
            with patch.dict(v,attr):
                self.cli("anchor",blocked=True)
        v["items"][0]["content"][0]["text"]="改需求"
        self.cli("anchor",blocked=True)
        v["items"][0]["content"][0]["text"]="$duo"
        def changed(_):v.update(id="other")
        with patch.object(b.time,"sleep",side_effect=changed),self.assertRaisesRegex(b.Blocked,"末轮已变化"):
            b.wait_anchor(self.key,60)

    def test_readonly_reopen(self):
        self.parallel()
        self.cli("draft",body="private B")
        self.cli("open",blocked=True)
        self.cli("reply","--round","0",body="private A")
        with patch.object(b,"lock",side_effect=AssertionError),patch.object(b,"atomic",side_effect=AssertionError),patch.object(Path,"mkdir",side_effect=AssertionError):
            out=self.cli("open")
        self.assertEqual(out["status"],"answering")
        self.assertIn("private A",out["discussion"])
        self.assertIn("private B",out["discussion"])
        self.cli("reply","--round","1",body="candidate")
        self.cli("send","--round","2",body="unfinished")
        self.assertNotIn("unfinished",self.cli("open")["discussion"])

    def test_background_failure(self):
        self.cli("draft",body="review")
        def fail(s,prompt):
            b.save(s,active_turn="accepted-id")
            raise b.Blocked("需要交互授权 TOKEN=SENSITIVE")
        self.app.ask.side_effect=fail
        with patch.object(b,"emit") as e,self.assertRaises(b.Blocked):
            b.send_round(self.p,dict(self.s,settings=self.app.resume.return_value),self.app,"hidden",1,True)
        self.assertEqual(e.call_args.args[0]["status"],"sending")
        out=self.cli("wait","--side","gemini","--seconds","0")
        self.assertEqual(out["failure"]["delivery"],"accepted")
        self.assertEqual(out["failure"]["stage"],"turn/completion")
        self.assertFalse(out["retry"])
        self.assertNotIn("SENSITIVE",(self.p/"session.json").read_text())
        with patch.object(b,"emit") as e:
            b.run(b.argparse.Namespace(cmd="tasks"))
            self.assertEqual(e.call_args.args[0][0]["failure"],out["failure"])
        self.assertEqual(self.app.ask.call_count,1)

    def test_first_and_review_prompts(self):
        for q in ("这一轮何时完成？","比较甲乙两种方案","立即执行脚本修改配置"):
            with self.subTest(q=q):
                self.app.ask.reset_mock()
                self.app.ask.return_value=("draft","t")
                self.app.metadata.return_value=self.app.resume.return_value
                self.app.history.return_value=iter([turn("old")])
                with patch.object(b,"read_body",return_value=q),patch.object(b,"emit"):
                    b.init(b.argparse.Namespace(thread=str(b.uuid.uuid4()),auto_review=False))
                prompt=self.app.ask.call_args.args[1]
                self.assertEqual(prompt.split("【用户原文】")[1].strip(),q)
                self.assertIn("不执行方案",prompt)
                self.assertIn("不查看对方",prompt)
        b.save(self.s,settings=self.app.resume.return_value)
        self.cli("draft",body="material")
        self.cli("synthesize")
        self.assertIn(b.SYNTH,self.app.ask.call_args.args[1])
        self.cli("send","--round","2",body="comment")
        self.assertIn(b.SYNTH,self.app.ask.call_args.args[1])

    def test_mcp_title_fallback(self):
        import mcp_server as m
        args=dict(action="start",title="same",body="Q",cwd=str(b.CWD))
        req=dict(id=2,method="tools/call",params=dict(name="duo_bridge",arguments=args))
        value=dict(status="choose",choices=[dict(id="id1",label="same",status="idle")],more="next")
        with patch.object(sys,"stdin",io.StringIO(json.dumps(req))),patch.object(sys,"stdout",io.StringIO()) as stream,patch.object(m,"call",return_value=value) as call:
            m.serve()
        call.assert_called_once()
        payload=json.loads(json.loads(stream.getvalue())["result"]["content"][0]["text"])
        self.assertEqual(payload["options"]["1. same"]["thread"],"id1")
        self.assertEqual(payload["options"]["查看更多"]["cursor"],"next")
        self.assertEqual(payload["selection_ui"],"native")

    def test_missing_body_retry(self):
        self.parallel()
        self.cli("draft",body="A")
        self.cli("reply","--round","0",body="B")
        self.cli("reply","--round","1",body="first")
        self.cli("finish","--round","1")
        v=turn("new")
        v["items"][0]["content"][0]["text"]="$duo"
        v["items"][-1]["text"]=""
        self.app.history.side_effect=lambda _:iter([v,turn("base")])
        path,state=b.get(self.key)
        with self.assertRaises(b.MissingBody):b.anchor_join(path,state)
        with self.assertRaises(b.Blocked):b.anchor_join(path,state,"other")
        v["status"]="failed"
        with self.assertRaises(b.Blocked) as exc:b.anchor_join(path,state)
        self.assertNotIsInstance(exc.exception,b.PendingAnchor)
        v["status"]="completed"
        v["items"][-1]["text"]=self.join()["final"]
        with patch.object(b,"emit") as out:b.anchor_join(path,state,"new")
        self.assertEqual(out.call_args.args[0]["final_plan_turn_id"],"new")

    def test_choices_form(self):
        import mcp_server as m
        result=dict(status="choose",choices=[dict(id="t",label="demo",status="idle")],more=None)
        def run(cap):
            req=[dict(id=1,method="initialize",params=dict(protocolVersion="2025-11-25",capabilities=cap)),
                 dict(id=2,method="tools/call",params=dict(name="duo_bridge",arguments=dict(action="list",pick=True)))]
            stream=io.StringIO()
            with patch.object(sys,"stdin",io.StringIO("".join(json.dumps(x)+"\n" for x in req))),patch.object(sys,"stdout",stream),patch.object(m,"call",return_value=result):
                m.serve()
            return [json.loads(x) for x in stream.getvalue().splitlines()]
        for cap in ({},{"elicitation":{"url":{}}},{"elicitation":{"form":{}}},{"elicitation":{}}):
            rows=run(cap)
            self.assertEqual(len(rows),2)
            payload=json.loads(rows[1]["result"]["content"][0]["text"])
            self.assertEqual(payload["status"],"choose")
            self.assertFalse(payload["options"]["1. demo"]["join"])

    def test_confirm(self):
        b.save(self.s,status="awaiting_execution",final_plan_turn_id="0")
        b.atomic(self.p/"final_plan.md","approved")
        v=turn("1")
        self.app.history.side_effect=lambda _:iter([v,turn("0")])
        for phrase,expected in [("开始","select_end"),("同意，执行","checking"),("可以，按方案做","checking"),("开始另一项构建","select_end")]:
            v["items"][0]["content"][0]["text"]=phrase
            self.assertEqual(self.cli("verify-open")["status"],expected)

    def test_replace_join(self):
        self.start_join()
        old=b.get(self.key)[1]
        self.cli("replace-join","--revision","stale",body="new",blocked=True)
        self.assertEqual(b.get(self.key)[1],old)
        write=b.save
        def fail(s,**kw):
            if s["task"]==self.key:raise OSError("write failed")
            return write(s,**kw)
        with patch.object(b,"save",side_effect=fail):
            self.cli("replace-join","--revision",b.revision(old),body="new",blocked=True)
        self.assertEqual(b.get(self.key)[1],old)
        result=self.cli("replace-join","--revision",b.revision(old),body="new")
        self.assertEqual(result["status"],"waiting_join")
        self.assertEqual(b.get(self.key)[1]["replaced_by"],result["task"])
        self.assertEqual(self.join()["prompt"],b.FIRST+"new")

    def test_topic_names(self):
        self.cli("draft",body="# 讨论主题：API / 配置优化")
        d=b.publish(self.s)
        self.assertEqual(d.name,self.s["created"][:10]+" · API 配置优化")
        self.assertEqual(b.publish(self.s),d)
        other=dict(self.s,task="b"*16)
        second=b.view_dir(d.parent,self.p,other)
        self.assertEqual(second.name,d.name+"（2）")
        self.assertEqual(b.view_dir(d.parent,self.p,other),second)
        self.assertEqual((d/".task-id").read_text(),self.key)

    def test_custom_log_location(self):
        logs = b.ROOT.parent / "custom logs"
        with patch.object(b, "DEFAULT_ROOT", b.ROOT), patch.dict(b.RUNTIME, logs=str(logs)):
            self.cli("draft", body="B")
            dest = b.publish(self.s)
            self.assertEqual(dest.parent.parent, logs)
            self.assertFalse((b.ROOT.parent / "logs").exists())

    def test_visible_copies(self):
        self.assertIsNone(b.publish(self.s))
        self.cli("draft",body="B")
        dest=b.publish(self.s)
        self.assertEqual(dest.stat().st_mode&0o777,0o700)
        self.assertEqual([f.name for f in dest.glob("*.md")],["01 讨论过程.md"])
        b.atomic(self.p/"final_plan.md","final",True)
        b.save(self.s,status="awaiting_execution")
        plan=dest/"02 最终方案.md"
        self.assertEqual(plan.read_text(),"final")
        self.assertFalse(plan.samefile(self.p/"final_plan.md"))
        self.assertEqual(plan.stat().st_mode&0o777,0o400)
        self.assertFalse((dest/"session.json").exists())

    def test_sealed_join_and_anchor(self):
        self.start_join()
        self.cli("draft",body="private gemini")
        record=self.join()
        self.assertEqual(record["prompt"],b.FIRST+"question")
        self.assertNotIn("private gemini",str(record))
        self.cli("open",blocked=True)
        self.cli("reply","--round","0",body="private codex")
        self.assertIn("private gemini",self.cli("open")["discussion"])
        self.cli("send","--round","1",body="review")
        self.assertTrue(self.join()["prompt"].endswith("review"))
        self.cli("reply","--round","1",body="plan")
        self.cli("reply","--round","1",body="changed",blocked=True)
        self.cli("finish","--round","1")
        self.cli("verify",blocked=True)
        v=turn("joined")
        v["items"][0]["content"][0]["text"]="$duo"
        self.app.history.side_effect=lambda t:iter([v,turn("base")])
        self.cli("anchor",blocked=True)
        v["items"][-1]["text"]=self.join()["final"]
        self.app.history.side_effect=lambda t:iter([v,turn("unrelated"),turn("base")])
        self.cli("anchor",blocked=True)
        self.app.history.side_effect=lambda t:iter([v,turn("base")])
        self.assertEqual(self.cli("anchor")["final_plan_turn_id"],"joined")
        self.app.history.side_effect=lambda t:iter([turn("execute"),v])
        self.assertEqual(len(self.cli("verify")["turns"]),1)
        self.assertEqual(self.cli("result",body="OK")["status"],"verified")

    def test_interleaved_join(self):
        self.start_join()
        first=self.key
        self.join()
        self.cli("reply","--round","0",body="A")
        self.assertEqual(self.join()["status"],"waiting_draft")
        self.cli("open",blocked=True)
        self.start_join()
        self.assertEqual(self.join()["task"],self.key)
        with self.assertRaises(b.Blocked):
            b.require_thread(b.get(first)[1])
        self.cli("cancel")
        with self.assertRaises(b.Blocked):self.join()

    def test_resume_join_timeout(self):
        self.start_join()
        self.join()
        self.cli("reply","--round","0",body="A")
        self.cli("draft",body="B")
        self.cli("send","--round","1",body="opinion")
        b.save(b.get(self.key)[1],round_expires=0)
        self.assertEqual(self.cli("wait","--side","gemini","--seconds","0")["status"],"timeout")
        self.assertTrue(self.join()["prompt"].endswith("opinion"))
        self.cli("reply","--round","1",body="answer")
        self.cli("send","--round","1",body="duplicate",blocked=True)
        self.assertEqual(b.get(self.key)[1]["round"],1)

    def test_mid_join(self):
        self.cli("draft",body="B")
        self.app.metadata.return_value=self.app.resume.return_value
        self.app.history.return_value=iter([turn("0")])
        b.save(self.s,settings=self.app.metadata.return_value)
        self.cli("send","--join","--round","1",body="opinion")
        with patch.dict(b.os.environ,CODEX_THREAD_ID="t"):
            self.assertEqual(self.join()["comment"],"opinion")
            self.cli("reply","--round","1",body="answer")
        self.assertIn("answer",self.cli("open")["discussion"])
        self.app.ask.assert_not_called()

    def test_verification_receipt_is_minimal(self):
        self.cli(*self.run_auto())
        receipt=self.cli("result","--expect-turn","x",body="OK")
        self.assertEqual(set(receipt), {"task","status","verification_sha256","selection_id"})
        self.assertIn("execution_turn_id", b.get(self.key)[1])

    def test_inbox_init(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"inbox"
            b.private_dir(p)
            self.assertEqual(p.stat().st_mode & 0o777,0o700)
            p.chmod(0o755)
            with self.assertRaises(b.Blocked):b.private_dir(p)
