"""A coding agent replays a read_file call and its output to two model APIs."""

import copy
import unittest

from streamredact_adapter.agent import AgentPolicy
from streamredact_adapter.protocols import inspect_request
from streamredact_native import CodeIndex, Scanner


def responses():
    return {
        "model": "demo", "instructions": "Review this file.", "max_output_tokens": 128,
        "parallel_tool_calls": False, "store": False, "stream": True, "temperature": 0,
        "tools": [{"type": "function", "name": "read_file", "description": "Read a file",
                   "parameters": {"type": "object"}, "strict": False}],
        "tool_choice": {"type": "function", "name": "read_file"},
        "input": [
            {"role": "user", "content": [{"type": "input_text", "text": "Read this."}]},
            {"type": "function_call", "call_id": "c1", "id": "fc_1", "status": "completed",
             "name": "read_file", "arguments": '{"path":"README.md"}'},
            {"type": "function_call_output", "call_id": "c1", "output": "DEMO-123456x"},
        ],
    }


def anthropic():
    return {
        "model": "demo", "system": [{"type": "text", "text": "Review this file."}],
        "max_tokens": 128, "stream": False, "top_p": 0.8,
        "tools": [{"name": "read_file", "description": "Read a file", "input_schema": {"type": "object"}}],
        "tool_choice": {"type": "tool", "name": "read_file"},
        "messages": [
            {"role": "user", "content": "Read this."},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "c1", "name": "read_file",
                                               "input": {"path": "README.md"}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "c1",
                                          "content": "DEMO-123456x", "is_error": False}]},
        ],
    }


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        self.policy = AgentPolicy(Scanner([r"\bDEMO-[0-9]{6}\b"], [("account", "transfer", 4)]))

    def test_public_history_is_preserved_and_escaped_tool_results_block(self):
        for protocol, body, key, kind in (
            ("responses", responses(), "output", "input_text"),
            ("anthropic", anthropic(), "content", "text"),
        ):
            original = copy.deepcopy(body)
            self.assertFalse(inspect_request(self.policy, protocol, body))
            self.assertEqual(body, original)
            result = body["input"][-1] if protocol == "responses" else body["messages"][-1]["content"][0]
            for text in ("DEMO-123456", r'{"line":"D\u0045MO-123456"}', r'["account\ntransfer"]'):
                for value in (text, [{"type": kind, "text": "ok"}, {"type": kind, "text": text}]):
                    result[key] = value
                    self.assertTrue(inspect_request(self.policy, protocol, body))

    def test_multipart_tool_result_at_every_split(self):
        for protocol, body, result, key, kind in (
            ("responses", (r := responses()), r["input"][-1], "output", "input_text"),
            ("anthropic", (a := anthropic()), a["messages"][-1]["content"][0], "content", "text"),
        ):
            for text, blocked in (("DEMO-123456", True), (r'{"line":"D\u0045MO-123456"}', True),
                                  ("DEMO-12345", False)):
                for i in range(len(text) + 1):
                    result[key] = [{"type": kind, "text": t} for t in (text[:i], text[i:])]
                    self.assertEqual(inspect_request(self.policy, protocol, body), blocked)
            result[key] = [{"type": kind, "text": "DEMO-123456"}, {"type": kind, "text": "x"}]
            self.assertTrue(inspect_request(self.policy, protocol, body))

    def test_adjacent_results_are_opt_in_and_request_local(self):
        policy = AgentPolicy(self.policy.scanner, join_tool_results=True)
        for protocol, body, items, key in (
            ("responses", (r := responses()), r["input"], "output"),
            ("anthropic", (a := anthropic()), a["messages"][-1]["content"], "content"),
        ):
            items[-1][key] = "DEMO-"
            self.assertFalse(inspect_request(policy, protocol, body))
            items.append(copy.deepcopy(items[-1]))
            items[-1][key] = "123456"
            self.assertFalse(inspect_request(self.policy, protocol, body))
            self.assertTrue(inspect_request(policy, protocol, body))
            items[-1][key] = "12345"
            self.assertFalse(inspect_request(policy, protocol, body))
        first = {"role": "tool", "tool_call_id": "one", "content": "DEMO-"}
        last = {"role": "tool", "tool_call_id": "two", "content": "123456"}
        self.assertTrue(policy.inspect({"messages": [first, last]}))
        self.assertFalse(policy.inspect({"messages": [first, {"role": "user", "content": ""}, last]}))
        self.assertFalse(policy.inspect({"messages": [last]}))

    def test_text_only_requests_and_code_index(self):
        source = b"return unit_price * count - private_discount"
        index = CodeIndex([source], width=len(source.replace(b" ", b"")))
        policy = AgentPolicy(self.policy.scanner, code_index=index)
        for text, block in (("Read this.", False), ("return unit_price*count-private_discount", True)):
            self.assertEqual(inspect_request(policy, "responses", {"model": "demo", "input": text}), block)
            body = {"model": "demo", "max_tokens": 64, "system": "review",
                    "messages": [{"role": "user", "content": [{"type": "text", "text": text}]}]}
            self.assertEqual(inspect_request(policy, "anthropic", body), block)

    def test_simple_messages_and_tool_selection(self):
        body = responses()
        body["input"] = [{"type": "message", "role": role, "content": "public"}
                         for role in ("developer", "system", "user", "assistant")]
        for choice in ("auto", "none", "required"):
            body["tool_choice"] = choice
            self.assertFalse(inspect_request(self.policy, "responses", body))
        body["input"][0]["content"] = "DEMO-123456"
        self.assertTrue(inspect_request(self.policy, "responses", body))

        body = anthropic()
        body["tools"][0].update(type="custom", strict=True)
        body["messages"][1]["content"].insert(0, {"type": "text", "text": "Reading."})
        for choice in ("auto", "none", "any"):
            body["tool_choice"] = {"type": choice}
            self.assertFalse(inspect_request(self.policy, "anthropic", body))
        body["system"] = "DEMO-123456"
        self.assertTrue(inspect_request(self.policy, "anthropic", body))

    def test_arguments_are_inspected_as_json(self):
        body = responses()
        body["input"][1]["arguments"] = r'{"path":[{"file":"D\u0045MO-123456"}]}'
        self.assertTrue(inspect_request(self.policy, "responses", body))
        raw = AgentPolicy(Scanner([r'"path":"README.md"'], []))
        self.assertTrue(inspect_request(raw, "responses", responses()))
        body = anthropic()
        for value in ({"nested": [{"DEMO-123456": 0}]}, {"line": "account transfer"}):
            body["messages"][1]["content"][0]["input"] = value
            self.assertTrue(inspect_request(self.policy, "anthropic", body))

    def test_check_instructions_messages_tools_ids_and_choices(self):
        for protocol, body, schema in (("responses", responses(), "parameters"),
                                       ("anthropic", anthropic(), "input_schema")):
            if protocol == "responses":
                prompt, call, result = body["input"]
                fields = [(body, "instructions"), (prompt["content"][0], "text"), (call, "call_id"),
                          (call, "id"), (call, "name"), (result, "call_id")]
            else:
                prompt, call, result = body["messages"]
                fields = [(body["system"][0], "text"), (prompt, "content"), (call["content"][0], "id"),
                          (call["content"][0], "name"), (result["content"][0], "tool_use_id")]
            tool = body["tools"][0]
            for obj, key in fields + [(tool, "description"), (tool, "name"), (body["tool_choice"], "name")]:
                with self.subTest(protocol=protocol, key=key):
                    clean = obj[key]
                    obj[key] = "DEMO-123456"
                    self.assertTrue(inspect_request(self.policy, protocol, body))
                    obj[key] = clean
            tool[schema]["properties"] = {"DEMO-123456": {"type": "number"}}
            self.assertTrue(inspect_request(self.policy, protocol, body))
            tool[schema]["properties"] = {"code": {"enum": [123456789]}}
            numeric = AgentPolicy(Scanner([r"\b123456789\b"], []))
            self.assertTrue(inspect_request(numeric, protocol, body))

    def reject(self, protocol, body):
        with self.subTest(protocol=protocol, body=body), self.assertRaises(ValueError) as error:
            inspect_request(self.policy, protocol, body)
        self.assertNotIn("private", str(error.exception))

    def test_unknown_protocol_and_uninspected_options_fail_closed(self):
        self.reject("other", responses())
        for protocol, body in (("responses", responses()), ("anthropic", anthropic())):
            for key in ("previous_response_id", "conversation", "api_base", "extra_headers", "metadata",
                        "prompt", "input_file", "container", "another_field"):
                self.reject(protocol, {**body, key: "private"})
            for opts in ({"model": ""}, {"temperature": True}, {"top_p": float("nan")}, {"stream": 1},
                         {"tools": {}}, {"tools": [{"type": "web_search"}]}, {"tool_choice": []},
                         {"tools": [{**body["tools"][0], "unknown": "private"}]},
                         {"tools": [{**body["tools"][0], "strict": 1}]},
                         {"tool_choice": {"type": "auto", "name": "private"}}):
                self.reject(protocol, {**body, **opts})

    def test_responses_unsupported_items_and_malformed_json_fail_closed(self):
        body = responses()
        call, result = body["input"][1:]
        for value in (None, [], [{"type": "item_reference", "id": "private"}], [{"type": "reasoning"}],
                      [{"role": "user", "content": [{"type": "input_image", "image_url": "private"}]}],
                      [{"role": "assistant", "content": "ok", "extra": "private"}],
                      [{**result, "output": [{"type": "input_file", "file_id": "private"}]}],
                      [{**call, "arguments": "[]"}], [{**call, "arguments": '{"a":1,"a":2}'}],
                      [{**call, "arguments": {}}], [{**call, "arguments": '{"bad":NaN}'}],
                      [{**call, "status": "in_progress"}], "\ud800"):
            self.reject("responses", {**body, "input": value})
        for opts in ({"max_output_tokens": False}, {"store": True}, {"parallel_tool_calls": "yes"}):
            self.reject("responses", {**body, **opts})

    def test_anthropic_unsupported_blocks_and_invalid_roles_fail_closed(self):
        body = anthropic()
        call, result = [message["content"][0] for message in body["messages"][1:]]
        for role, block in (("assistant", result), ("user", call), ("user", {"type": "image"}),
                            ("user", {**result, "content": [{"type": "document"}]}),
                            ("user", {**result, "is_error": 0}), ("assistant", {**call, "input": []}),
                            ("assistant", {**call, "input": {"path": b"private"}}),
                            ("assistant", {**call, "cache_control": {}}), ("assistant", {"type": "thinking"})):
            self.reject("anthropic", {**body, "messages": [{"role": role, "content": [block]}]})
        for opts in ({"messages": []}, {"system": [call]}, {"max_tokens": True}, {"max_tokens": -1}):
            self.reject("anthropic", {**body, **opts})
        del body["max_tokens"]
        self.reject("anthropic", body)


if __name__ == "__main__":
    unittest.main()
