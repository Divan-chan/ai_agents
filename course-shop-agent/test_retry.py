import json
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import URLError, HTTPError
from policy import post
from evaluate import evaluate, cases, trial

class RetryTests(unittest.TestCase):
    def test_disconnect(self):
        errors=[URLError(ConnectionRefusedError(10061,"refused")),TimeoutError(),{"ok":True}]
        with patch("policy.send",side_effect=errors), patch("policy.time.sleep") as wait, redirect_stdout(StringIO()):
            self.assertTrue(post("test",{})["ok"])
            self.assertEqual([x.args[0] for x in wait.call_args_list],[5,10,20])

    def test_key(self):
        error=HTTPError("test",401,"denied",{},None)
        with patch("policy.time.sleep"), patch("policy.send",side_effect=error) as send, self.assertRaises(HTTPError):
            post("test",{})
        self.assertEqual(send.call_count,1)

    def test_resume(self):
        def simulate(c,mode):
            return trial(c,"local")
        with TemporaryDirectory() as folder, patch("evaluate.root",return_value=Path(folder)):
            path=Path(folder)/"runs/json.jsonl"
            path.parent.mkdir()
            (Path(folder)/"cases.jsonl").write_bytes(Path(__file__).with_name("cases.jsonl").read_bytes())
            rows=[]
            for c in cases()[:9]:
                for i in range(1,4):
                    rows.append(dict(trial(c,"local"),model="test",repeat=i,mode="json"))
            rows.append(dict(id="C10",repeat=1,status="error",model="test"))
            path.write_text("".join(json.dumps(r)+"\n" for r in rows),encoding="utf-8")
            with patch("evaluate.trial",side_effect=simulate) as call, patch("evaluate.model",return_value="test"), patch("evaluate.save_report"), redirect_stdout(StringIO()):
                evaluate("json")
            self.assertEqual(call.call_args_list[0].args[0]["id"],"C10")
            self.assertEqual(call.call_count,117)
            results=list(map(json.loads,path.read_text(encoding="utf-8").splitlines()))
            self.assertEqual(len(results),144)
            self.assertEqual(results[:27],rows[:27])
            self.assertEqual(len({(r["id"],r["repeat"]) for r in results}),144)
