"""No external calls. Every HTTP constructor is replaced."""

import json
import os
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from .adapter import INTENTS, MAX_BYTES, propose
from .evaluate import load, run


def envelope(content='{"intent":"RECEIPT_FIRST"}', finish="stop", **extra):
    return json.dumps(
        {
            "choices": [
                {
                    "finish_reason": finish,
                    "message": {"role": "assistant", "content": content, **extra},
                }
            ]
        }
    ).encode()


class AdapterTests(unittest.TestCase):
    def setUp(self):
        for name in ("HTTPSConnection", "HTTPConnection"):
            mocked = patch("ai.adapter.http.client." + name)
            setattr(self, name, mocked.start())
            self.addCleanup(mocked.stop)
        env = patch.dict(
            os.environ,
            {"PROCESSSHIFT_AI": "openrouter", "OPENROUTER_API_KEY": "synthetic-token"},
            clear=True,
        )
        env.start()
        self.addCleanup(env.stop)
        self.cloud = self.HTTPSConnection.return_value
        self.resp = self.cloud.getresponse.return_value.__enter__.return_value
        self.resp.status = 200
        self.resp.read.return_value = envelope()

    def test_explicit_opt_in(self):
        self.assertEqual(propose("hello").reason, "offline")
        os.environ.clear()
        self.assertEqual(propose("hello", allow_remote=True).reason, "offline")
        os.environ["PROCESSSHIFT_AI"] = "openrouter"
        self.assertEqual(propose("hello", allow_remote=True).reason, "missing_or_invalid_key")
        self.HTTPSConnection.assert_not_called()
        self.HTTPConnection.assert_not_called()

    def test_input_limits(self):
        for q in ["", "  ", "x" * 401, 7]:
            self.assertEqual(propose(q, allow_remote=True).reason, "bad_question")
        self.HTTPSConnection.assert_not_called()

    def test_cost_and_payload(self):
        p = propose("Test", allow_remote=True)
        self.assertEqual(
            (p.status, p.intent, p.reason), ("PROPOSED", "RECEIPT_FIRST", "review_required")
        )
        self.HTTPSConnection.assert_called_once_with("openrouter.ai", timeout=12)
        method, path, body, headers = self.cloud.request.call_args.args
        self.assertEqual((method, path), ("POST", "/api/v1/chat/completions"))
        self.assertEqual(headers["Authorization"], "Bearer synthetic-token")
        self.assertNotIn(b"synthetic-token", body)
        obj = json.loads(body)
        self.assertEqual(obj["model"], "openrouter/free")
        self.assertEqual(obj["provider"]["max_price"], dict(prompt=0, completion=0, request=0))
        self.assertFalse(obj["provider"]["allow_fallbacks"])
        self.assertEqual(obj["messages"][1], {"role": "user", "content": "Test"})
        self.assertNotIn("tools", obj)
        self.cloud.close.assert_called_once()

    def test_all_intents(self):
        for label in INTENTS:
            self.resp.read.return_value = envelope(json.dumps({"intent": label}))
            self.assertEqual(propose("test", allow_remote=True).intent, label)

    def test_malformed(self):
        for body in [
            b"{}",
            b"[]",
            b"invalid",
            envelope("invalid"),
            envelope("[]"),
            envelope('{"intent":"FAKE"}'),
            envelope('{"intent":"CLARIFY","sql":1}'),
            envelope('{"intent":"CLARIFY","intent":"SHOW_BASELINE"}'),
            envelope(finish="length"),
            envelope(tool_calls=[{}]),
            envelope(refusal="no"),
        ]:
            with self.subTest(body=body):
                self.resp.read.return_value = body
                self.assertEqual(propose("demo", allow_remote=True).reason, "invalid_response")
        self.resp.read.return_value = b"x" * (MAX_BYTES + 1)
        self.assertEqual(propose("demo", allow_remote=True).reason, "oversize_response")

    def test_no_retry_or_redirect(self):
        for code in (301, 401, 402, 429, 500):
            self.resp.status = code
            self.assertEqual(propose("demo", allow_remote=True).reason, f"http_{code}")
        self.cloud.request.side_effect = TimeoutError()
        self.assertEqual(propose("demo", allow_remote=True).reason, "unavailable")
        self.assertEqual(self.cloud.request.call_count, 6)
        self.HTTPConnection.assert_not_called()

    def test_local_isolated(self):
        self.assertEqual(propose("x", local_model="unknown").reason, "bad_configuration")
        self.assertEqual(
            propose("x", local_model="qwen3:1.7b", allow_remote=True).reason, "bad_configuration"
        )
        self.HTTPConnection.assert_not_called()
        conn = self.HTTPConnection.return_value
        resp = conn.getresponse.return_value.__enter__.return_value
        resp.status = 200
        resp.read.return_value = json.dumps(
            {
                "done": True,
                "done_reason": "stop",
                "message": {"role": "assistant", "content": '{"intent":"CLARIFY"}'},
            }
        ).encode()
        self.assertEqual(propose("demo", local_model="qwen3:0.6b").intent, "CLARIFY")
        self.HTTPConnection.assert_called_once_with("127.0.0.1", 11434, timeout=30)
        self.assertNotIn("Authorization", conn.request.call_args.args[3])
        self.HTTPSConnection.assert_not_called()

    def test_dataset_and_scoring(self):
        rows = load(Path(__file__).with_name("intents.csv"))
        counts = Counter((r["lang"], r["intent"]) for r in rows)
        self.assertEqual((len(counts), set(counts.values())), (12, {3}))
        # A constant prediction gives known scores. This checks arithmetic only.
        resp = self.HTTPConnection.return_value.getresponse.return_value.__enter__.return_value
        resp.status = 200
        resp.read.return_value = json.dumps(
            {
                "done": True,
                "done_reason": "stop",
                "message": {"role": "assistant", "content": '{"intent":"RECEIPT_FIRST"}'},
            }
        ).encode()
        stats = run(rows, "qwen3:0.6b")["metrics"]
        self.assertEqual(
            (stats["accuracy"], stats["macro_f1"], stats["false_receipt_first"]), (0.25, 0.1, 27)
        )
        self.HTTPSConnection.assert_not_called()
