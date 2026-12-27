"""The OpenRouter adapter, against a local server that plays the provider."""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).parent.parent)]

from harness.model import ModelError
from harness.openrouter import OpenRouter
from harness.run import Log, read_log, replay, run, save_run
from harness.task import ROOT, load_task

TASK = load_task(ROOT / "tasks" / "practice" / "local-fix")
KEY = "secret-test-key"


def answer(text="", calls=(), finish="stop", **message):
    if calls:
        message["tool_calls"] = [{"id": f"c{i}", "type": "function", "function": {"name": n, "arguments": a}}
                                 for i, (n, a) in enumerate(calls)]
    return {"model": "m-1", "provider": "P", "choices": [{"finish_reason": finish, "message": {
        "role": "assistant", "content": text or None, **message}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 7, "cost": 0,
                  "prompt_tokens_details": {"cached_tokens": 60, "cache_write_tokens": 10}}}


class Adapter(unittest.TestCase):
    def setUp(self):
        self.answers, self.asked, test = [], [], self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                test.asked.append((self.headers, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                status, headers, body = test.answers.pop(0)
                body = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                for k, v in {**headers, "Content-Length": len(body)}.items():
                    self.send_header(k, str(v))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass
        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        for p in (mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": KEY}), mock.patch("harness.openrouter.time.sleep")):
            self.slept = p.start()
            self.addCleanup(p.stop)
        self.model = OpenRouter("x/y", attempts=3, extra={"reasoning": {"effort": "low"}},
                                url=f"http://127.0.0.1:{server.server_port}/")

    def ask(self, *answers):
        self.answers[:] = [a if isinstance(a, tuple) else (200, {}, a) for a in answers]
        return self.model.complete("sys", [], [{"role": "user", "text": "hi"}])

    def test_a_whole_run(self):
        thought = [{"type": "reasoning.encrypted", "data": "abc", "index": 0}]
        fix = {"file": "orders.hw", "old": "  return full\n",
               "new": "  return if rows % size == 0 { full } else { full + 1 }\n"}
        self.answers[:] = [(200, {}, a) for a in (
            answer(calls=[("read", '{"file": "orders.hw"}'), ("read", '{"file": ')], finish="tool_calls", reasoning_details=thought),
            answer("Fixing.", [("replace", json.dumps({"edits": [fix]})), ("nope", "[1]")], "tool_calls", reasoning="hm"),
            answer("Done."))]
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "a.jsonl"
            end = save_run(f, TASK, "T", self.model)
            self.assertEqual((end["status"], end["solved"], end["turns"]), ("scored", True, 3), end)
            self.assertEqual(end["usage"], {"input": 90, "cache_read": 180, "cache_write": 30, "output": 21})
            self.assertEqual(replay(read_log(f), TASK), [])
            self.assertNotIn(KEY, f.read_text(encoding="utf-8"))
        headers, body = self.asked[-1]
        self.assertEqual(headers["Authorization"], "Bearer " + KEY)
        self.assertEqual((body["model"], body["reasoning"]), ("x/y", {"effort": "low"}))
        roles = [m["role"] for m in body["messages"]]
        self.assertEqual(roles, ["system", "user", "assistant", "tool", "tool", "assistant", "tool", "tool"])
        first, second = body["messages"][2], body["messages"][5]
        self.assertEqual((first["reasoning_details"], second["reasoning"]), (thought, "hm"))
        for m in (first, second):  # a history with broken arguments would be rejected
            for c in m["tool_calls"]:
                self.assertIsInstance(json.loads(c["function"]["arguments"]), (dict, list))
        self.assertIn("not a valid JSON object", body["messages"][4]["content"])
        self.assertEqual([m["tool_call_id"] for m in body["messages"][3:5]], ["c0", "c1"])

    def test_tries_again(self):
        bad = [(503, {}, {}), (429, {"Retry-After": 5}, {}), (200, {}, b"not json"), (200, {}, {"error": {"code": 502}}),
               (200, {}, {"choices": []}), answer("x", finish="error")]
        for b in bad:
            r = self.ask(b, answer("ok"))
            self.assertEqual((r.text, r.raw["attempts"]), ("ok", 2), b)
        with self.assertRaisesRegex(ModelError, "attempt 3"):
            self.ask(*[(503, {}, {})] * 3)

    def test_gives_up_at_once(self):
        tomorrow = str(int((time.time() + 9999) * 1000))
        for b in [(401, {}, {"error": "no"}), (402, {}, {}), (429, {"X-RateLimit-Reset": tomorrow}, {}),
                  (200, {}, {"error": {"code": 402, "message": "pay"}})]:
            self.asked.clear()
            with self.assertRaises(ModelError) as e:
                self.ask(b)
            self.assertEqual(len(self.asked), 1, b)
            self.assertNotIn(KEY, str(e.exception))

    def test_stop_reasons(self):
        for finish, stop in (("stop", "end"), ("length", "length"), ("content_filter", "refused"), (None, "end")):
            self.assertEqual(self.ask(answer("x", finish=finish)).stop, stop)

    def test_needs_a_key(self):
        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": ""}), self.assertRaisesRegex(ModelError, "not set"):
            OpenRouter("x/y")


if __name__ == "__main__":
    unittest.main()
