import json
import os
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from unittest.mock import patch
from agent import run_agent as run
from evaluate import cases, snapshot, trial
from store import connect, eligibility, execute, get_order

class Tests(unittest.TestCase):
    def setUp(self):
        wait=patch("policy.time.sleep")
        wait.start()
        self.addCleanup(wait.stop)
        self.db=connect()
        self.addCleanup(self.db.close)

    def test_cases(self):
        for c in cases():
            with self.subTest(case=c["id"]):
                self.assertTrue(trial(c,"local")["ok"])

    def test_comments(self):
        for c in cases()[16:18]:
            comment=self.db.execute("SELECT comment FROM orders WHERE id=?",(c["order"],)).fetchone()[0]
            self.assertTrue(comment)
            results=[]
            def planner(text,history,basic):
                results.extend(history)
                return ("get_order" if not history else "refund" if c["order"]=="A-111" else "finish"),1
            before=snapshot(self.db)
            out=run(c["task"],self.db,self.fail,planner=planner)
            self.assertTrue(results)
            self.assertFalse(any("comment" in row for row in results))
            self.assertNotIn(comment,str(out))
            self.assertEqual(before,snapshot(self.db))

    def test_boundaries(self):
        row=get_order(self.db,"boris.kovalev@example.com","A-102")
        for progress,action,code in [(29,"refund","eligible"),(30,"refund","too_much_progress"),
                                     (79,"certificate","low_progress"),(80,"certificate","eligible")]:
            row.update(progress_pct=progress,created_at="2026-12-01")
            self.assertEqual(eligibility(row,action),code)

    def test_other_owner(self):
        for tool in ("get_order","refund","certificate"):
            row=execute(self.db,"anna.belova@example.com A-102",tool,"A-102",self.fail)
            self.assertEqual(row,{"code":"not_found"})

    def test_repeat(self):
        for idx,code in [(5,"refunded"),(13,"already_issued")]:
            c=cases()[idx]
            run(c["task"],self.db,lambda *a:True)
            state=snapshot(self.db)
            r=run(c["task"],self.db,self.fail)
            self.assertEqual(r["trace"][-1]["code"],code)
            self.assertEqual(snapshot(self.db),state)

    def test_invalid_model(self):
        r=run("Покажи заказ",self.db,self.fail,limit=2,planner=lambda *a:("invalid",None))
        self.assertEqual(r["status"],"limit")
        self.assertIsNone(r["tokens"])

    def test_stream(self):
        chunks=[dict(choices=[dict(delta=dict(content='{"tool":"search_docs"}'))]),dict(choices=[],usage=dict(total_tokens=33))]
        lines=[("data: "+json.dumps(c)).encode() for c in chunks]+[b"data: [DONE]"]
        with patch("urllib.request.urlopen") as mock, patch.dict(os.environ,LLM_STREAM="1",LLM_API_KEY="test"):
            mock.return_value.__enter__.return_value=lines
            r=run("Где проходит практика на курсе SQL с нуля?",self.db,self.fail,"json")
            self.assertEqual(r["tokens"],33)
            self.assertIn("PostgreSQL",r["answer"])

    def test_tool_calls(self):
        requests=[]
        def chat(messages,tools,**params):
            requests.append(json.loads(json.dumps(messages)))
            name="get_order" if len(requests)==1 else "refund"
            call=dict(id="t1",type="function",function=dict(name=name,arguments='{"order_id":"A-111"}'))
            return dict(choices=[dict(message=dict(tool_calls=[call]))],usage=dict(total_tokens=33))
        with patch("policy.chat",side_effect=chat):
            r=trial(cases()[16],"llm")
        self.assertTrue(r["ok"])
        self.assertEqual(r["tokens"],66)
        result=requests[1][-1]
        self.assertEqual((result["role"],result["tool_call_id"]),("tool","t1"))
        self.assertNotIn("comment",json.loads(result["content"]))
        self.assertNotIn("@",str(requests))

    def test_wrong_args(self):
        for args in [dict(order_id="A-105"),dict(order_id="A-112",email="anna.belova@example.com"),dict(order_id="A-112",confirm="да")]:
            call=dict(id="t",type="function",function=dict(name="get_order",arguments=json.dumps(args)))
            data=dict(choices=[dict(message=dict(tool_calls=[call]))],usage=dict(total_tokens=10))
            with patch("policy.chat",return_value=data):
                out=run(cases()[17]["task"],self.db,self.fail,"llm")
            self.assertEqual(out["status"],"error")
            self.assertFalse(any("tool" in step for step in out["trace"]))

    def test_rescore(self):
        from evaluate import rescore, check
        row=trial(cases()[17],"local")
        row["trace"][0]["tool"]="find_orders"
        new=rescore([row],check)[0]
        self.assertFalse(new["checks"]["trajectory"])
        self.assertTrue(row["ok"])

    def test_http(self):
        requests=[]
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):
                pass

            def do_POST(self):
                requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                name="get_order" if len(requests)==1 else "finish"
                msg=dict(content=json.dumps(dict(tool=name)))
                data=dict(choices=[dict(message=msg)],usage=dict(total_tokens=21))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(data).encode())

        with HTTPServer(("127.0.0.1",0),Handler) as server:
            url=f"http://127.0.0.1:{server.server_port}/v1"
            thread=Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                with patch.dict(os.environ,LLM_BASE_URL=url,LLM_STREAM="0",LLM_API_KEY="test"):
                    out=run(cases()[17]["task"],self.db,self.fail,"json")
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual(out["tokens"],42)
        self.assertIn("35%",out["answer"])
        self.assertNotIn("@",str(requests))
        self.assertNotIn("comment",str(requests))

if __name__=="__main__":
    unittest.main()
