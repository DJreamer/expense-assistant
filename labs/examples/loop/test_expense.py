"""离线执行 python -B -m unittest -v，不发送请求。"""
import io
import json
import time
import unittest
from unittest.mock import patch

import chat_io
from expense_loop import (CASES, Stopped, declare, dispatch, dumps, make_case,
                          offline, reply, run_agent, tool_call)


def demo(case="normal", model=offline, **kwargs):
    return run_agent(model, *make_case(case), log=lambda _: None, **kwargs)


class LessonTests(unittest.TestCase):
    def test_history_grows_2_5_7(self):
        requests = []

        def record(payload, deadline):
            requests.append(payload)
            return offline(payload, deadline)

        _, history = demo(model=record)
        self.assertEqual([len(r["messages"]) for r in requests], [2, 5, 7])
        self.assertNotIn("INV_001", dumps(requests[0]))
        self.assertIn("INV_001", dumps(requests[1]))
        self.assertEqual(len(history), 8)
        self.assertEqual([m["role"] for m in history],
                         ["system", "user", "assistant", "tool", "tool", "assistant", "tool", "assistant"])
        self.assertEqual([m["tool_call_id"] for m in history if m["role"] == "tool"],
                         [c["id"] for m in history for c in m.get("tool_calls", [])])

    def test_equal_total_different_outcomes(self):
        for case, expected in [("normal", "PASS"), ("over", "OVER_LIMIT"), ("missing", "NEED_DETAILS")]:
            with self.subTest(case=case):
                answer, history = demo(case)
                self.assertEqual(json.loads(history[4]["content"])["total_fen"], 80000)
                self.assertEqual(json.loads(history[-2]["content"])["status"], expected)
                self.assertIn("尚未提交", answer)

    def test_lookup_only(self):
        for case, text in [("timeout", "R52"), ("unknown", "待核实")]:
            self.assertEqual(list(make_case(case)[1]), ["get_expense_status"])
            answer, history = demo(case)
            self.assertIn(text, answer)
            self.assertEqual(len([m for m in history if m["role"] == "tool"]), 1)

    def test_declaration_is_restricted(self):
        reg = make_case("normal")[1]
        fn = declare(reg["validate_expense"])["function"]
        self.assertTrue(fn["strict"])
        self.assertEqual(fn["parameters"]["required"], ["trip_id", "invoice_id"])
        self.assertFalse(fn["parameters"]["additionalProperties"])

    def test_unknown_tool_cannot_execute(self):
        fn = tool_call("x", "submit_expense", amount=800)["function"]
        self.assertEqual(dispatch(fn, make_case("normal")[1]), {"error": "TOOL_NOT_ALLOWED"})

    def test_arguments(self):
        for args in ['{', '[]', '{}', '{"city":8}', '{"city":""}', '{"city":"上海","employee":"other"}']:
            fn = {"name": "get_trip_record", "arguments": args}
            self.assertIn("error", dispatch(fn, make_case("normal")[1]))

    def test_mismatched_record(self):
        fn = tool_call("x", "validate_expense", trip_id="TRIP_001", invoice_id="other")["function"]
        self.assertIn("error", dispatch(fn, make_case("normal")[1]))

    def test_recoverable_error_is_returned_under_original_id(self):
        def model(payload, _):
            if len(payload["messages"]) == 2:
                return reply(tool_call("x", "nonexistent"))
            last = payload["messages"][-1]
            self.assertEqual(last["tool_call_id"], "x")
            self.assertEqual(json.loads(last["content"])["error"], "TOOL_NOT_ALLOWED")
            return reply(text="找不到该工具。")

        self.assertEqual(demo(model=model)[0], "找不到该工具。")

    def test_no_partial_batch_on_budget_limit(self):
        with patch("expense_loop.dispatch") as execute:
            with self.assertRaisesRegex(Stopped, "预算"):
                demo(max_calls=1)
            execute.assert_not_called()

    def test_endless_requests_are_bounded(self):
        def looping(payload, _):
            return reply(tool_call(str(len(payload["messages"])), "get_trip_record", city="上海"))

        with self.assertRaisesRegex(Stopped, "轮次"):
            demo(model=looping, max_rounds=2)

    def test_deadline(self):
        with self.assertRaisesRegex(Stopped, "超时"):
            demo(seconds=0)

    def test_truncated_response_never_dispatches(self):
        data = reply(tool_call("x", "get_trip_record", city="上海"))
        data["choices"][0]["finish_reason"] = "length"
        with patch("expense_loop.dispatch") as execute:
            with self.assertRaises(Stopped):
                demo(model=lambda *_: data)
            execute.assert_not_called()

    def test_refusal_and_empty_text(self):
        refusal = reply(text="...")
        refusal["choices"][0]["message"]["refusal"] = "无法响应"
        for data in (refusal, reply(text="   "), {"choices": []}):
            with self.assertRaises(Stopped):
                demo(model=lambda *_: data)

    def test_duplicate_id(self):
        call = tool_call("x", "get_trip_record", city="上海")
        with patch("expense_loop.dispatch") as execute:
            with self.assertRaisesRegex(Stopped, "编号"):
                demo(model=lambda *_: reply(call, call))
            execute.assert_not_called()

    def test_stream_equals_plain_in_all_cases(self):
        def stream(payload, deadline):
            return chat_io.merge(chat_io.simulate_chunks(offline(payload, deadline)))
        for case in CASES:
            with self.subTest(case=case):
                self.assertEqual(demo(case), demo(case, stream, stream=True))

    def test_lost_or_conflicting_chunks(self):
        response = reply(tool_call("x", "get_trip_record", city="上海"))
        chunks = list(chat_io.simulate_chunks(response))
        with self.assertRaises(ValueError):
            chat_io.merge(chunks[:-1])
        chunks[2]["choices"][0]["delta"]["tool_calls"][0]["id"] = "y"
        with self.assertRaises(ValueError):
            chat_io.merge(chunks)

    def test_missing_sse_done(self):
        with self.assertRaisesRegex(ValueError, "DONE"):
            list(chat_io.read_sse([b'data: {"choices":[]}\n'], time.monotonic() + 5))

    def test_mock_http_and_sse(self):
        def fake(req, timeout):
            self.assertEqual(req.full_url, "https://api.openai.com/v1/chat/completions")
            self.assertLessEqual(timeout, 30)
            payload = json.loads(req.data)
            self.assertNotIn("fake-test-key", dumps(payload))
            result = offline(payload, None)
            if not payload["stream"]:
                return io.BytesIO(dumps(result).encode())
            events = [f"data: {dumps(c)}\n\n" for c in chat_io.simulate_chunks(result)]
            events.extend(['data: {"choices":[]}\n\n', 'data: [DONE]\n\n'])
            return io.BytesIO("".join(events).encode())

        with patch.dict("os.environ", {"OPENAI_API_KEY": "fake-test-key"}):
            with patch("urllib.request.urlopen", side_effect=fake) as http:
                for stream in (False, True):
                    self.assertEqual(demo(model=chat_io.live, stream=stream), demo())
                self.assertEqual(http.call_count, 6)


if __name__ == "__main__":
    unittest.main()
