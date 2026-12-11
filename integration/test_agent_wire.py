"""A coding agent sends a read_file transcript to a live LiteLLM proxy."""
import json
import unittest
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

from test_chat_ingress import live_gateway, post

SOURCE = "def estimate_quota(units):\n    return units * 137 + 1234567"
EXCERPT = "def estimate_quota(units):\n\treturn units*137+1234567"
WIDTH = 48


def transcript(*, result="The public documentation is ready.", arguments='{"path":"README.md"}',
               description="Relative path to read"):
    function = {
        "name": "read_file",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": description}},
            "required": ["path"],
        },
    }
    call = {
        "id": "call_1", "type": "function",
        "function": {"name": "read_file", "arguments": arguments},
    }
    return json.dumps({
        "model": "demo",
        "tools": [{"type": "function", "function": function}],
        "messages": [
            {"role": "user", "content": "Summarize the file."},
            {"role": "assistant", "content": None, "tool_calls": [call]},
            {"role": "tool", "tool_call_id": call["id"], "content": result},
        ],
    }).encode()


class AgentWireTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        stack = ExitStack()
        cls.addClassCleanup(stack.close)
        fixture = Path(stack.enter_context(TemporaryDirectory())).resolve() / "protected.py"
        fixture.write_text("# synthetic fixture\n" + SOURCE + "\n", encoding="utf-8")
        cls.port, cls.mock, cls.probe = stack.enter_context(live_gateway(
            policy_settings={
                "dlp_agent_mode": True, "dlp_code_files": [str(fixture)], "dlp_code_width": WIDTH,
                "dlp_rename_tokens": 12, "dlp_patterns": [r"\bWHEEL-[0-9]{6}\b", r"\b4[0-9]{15}\b"],
                "dlp_luhn": [1], "dlp_cross_turn": True,
                "dlp_signals": {"patterns": ["postal=", "birth="], "groups": [[0, 1]], "window": 2},
            },
            spool_thresholds={"disk": 64},
        ))

    def assert_denied(self, chunks, mode, *, downstream=False):
        before = self.mock.snapshot()
        entries = self.probe.entered
        status, reply = post(self.port, chunks, mode)
        self.assertEqual(status, 400, reply[:1000])
        self.assertIn(b"Request matched DLP policy", reply)
        self.assertEqual(self.probe.entered - entries, int(mode == "baseline" or downstream))
        self.assertEqual(self.mock.snapshot(), before)

    def test_precision_rules_stop_provider_egress(self):
        data = json.loads(transcript(result="birth=2000"))
        data["messages"][0]["content"] = "postal=A"
        for mode in ("baseline", "stream"):
            for raw in (transcript(result="4111111111111111"),
                        transcript(result="def cost(n): return n * 137 + 1234567"), json.dumps(data).encode()):
                with self.subTest(mode=mode):
                    self.assert_denied([raw[:-6], raw[-6:]], mode)
            before, size = self.mock.snapshot()
            status, reply = post(self.port, [transcript(result="4111111111111119")], mode)
            self.assertEqual(status, 200, reply[:400])
            self.assertEqual(self.mock.snapshot()[0], before + 1)
            self.assertGreater(self.mock.snapshot()[1], size)

    def test_clean_tool_round_trip(self):
        for mode in ("baseline", "stream"):
            with self.subTest(mode=mode):
                before, size = self.mock.snapshot()
                raw = transcript()
                status, reply = post(self.port, [raw], mode)
                self.assertEqual(status, 200, reply[:1000])
                after, received = self.mock.snapshot()
                self.assertEqual(after, before + 1)
                self.assertGreater(received, size)
                body = self.mock.last_body
                expected = json.loads(raw)
                self.assertEqual(body["tools"][0]["function"]["parameters"],
                                 expected["tools"][0]["function"]["parameters"])
                call = body["messages"][1]["tool_calls"][0]
                self.assertEqual(call["function"]["name"], "read_file")
                self.assertEqual(json.loads(call["function"]["arguments"]), {"path": "README.md"})
                self.assertEqual(body["messages"][2]["tool_call_id"], call["id"])
                self.assertEqual(body["messages"][2]["content"], expected["messages"][2]["content"])

    def test_policy_checks_tool_definition_arguments_and_result(self):
        cases = {
            "schema description": transcript(description="WHEEL-123456"),
            "escaped argument": transcript(arguments=r'{"path":"WHEEL-\u003123456"}'),
            "tool result": transcript(result="origin -> target"),
        }
        for name, raw in cases.items():
            for mode in ("baseline", "stream"):
                with self.subTest(name=name, mode=mode):
                    self.assert_denied((raw[i:i + 7] for i in range(0, len(raw), 7)), mode)

    def test_read_file_decided_by_final_byte(self):
        self.assertEqual(len("".join(EXCERPT.split())), WIDTH)
        raw = transcript(result=EXCERPT)
        split = raw.index(b"1234567") + 6
        prefix, tail = raw[:split], raw[split:]
        self.assert_denied([prefix, tail], "baseline")
        for mode in ("stream", "disk"):
            with self.subTest(mode=mode):
                before, entries = self.mock.snapshot(), self.probe.entered

                def paused_upload(entries=entries, before=before):
                    yield prefix
                    self.probe.wait_for(lambda: len(prefix) in self.probe.waiting_after.values())
                    self.assertEqual(self.probe.entered, entries)
                    self.assertEqual(self.mock.snapshot(), before)
                    yield tail

                self.assert_denied(paused_upload(), mode)
                status, reply = post(self.port, [prefix, b"8" + tail[1:]], mode)
                self.assertEqual(status, 200, reply[:1000])
                self.assertEqual(self.mock.last_body["messages"][-1]["content"], EXCERPT[:-1] + "8")
                accepted, received = self.mock.snapshot()
                self.assertEqual(accepted, before[0] + 1)
                self.assertGreater(received, before[1])
                print(f"\n{mode}: final read_file match sent 0 connections and 0 body bytes. "
                      f"One-byte near miss delivered {received - before[1]} bytes.", flush=True)

    def test_large_and_small_tool_arguments_reach_provider_only_on_allow(self):
        self.mock.capture_limit = 2 << 20
        self.addCleanup(delattr, self.mock, "capture_limit")
        for size in (32, 1 << 20):
            prefix = "x" * size + " "
            for stream in (False, True):
                for mark in ("WHEEL-123456", r"WHEEL-\u003123456", "WHEEL-12345X"):
                    args = '{"path":"' + prefix + mark + '"}'
                    data = json.loads(transcript(arguments=args))
                    data["stream"] = stream
                    raw = json.dumps(data).encode()
                    cut = raw.index(mark[-5:].encode()) + 4
                    before = self.mock.snapshot()
                    status, reply = post(self.port, [raw[:cut], raw[cut:]], "baseline")
                    with self.subTest(size=size, stream=stream, mark=mark):
                        if mark.endswith("X"):
                            self.assertEqual(status, 200, reply[:200])
                            self.assertIn(b"[DONE]" if stream else b'"ok"', reply)
                            count, nbytes = self.mock.snapshot()
                            self.assertEqual(count, before[0] + 1)
                            self.assertGreater(nbytes, before[1])
                        else:
                            self.assertEqual(status, 400, reply[:200])
                            self.assertIn(b"Request matched DLP policy", reply)
                            self.assertEqual(self.mock.snapshot(), before)

    def test_pre_call_rechecks_tool_result_after_downstream_rewrite(self):
        self.assert_denied([transcript(result="add test identifier")], "stream", downstream=True)


if __name__ == "__main__":
    unittest.main()
