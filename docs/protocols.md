# Inspect a coding agent's outbound history

An agent reads a workspace file and sends its contents back to a model.
Allow a public result such as "DEMO-123456x" unchanged. Block "DEMO-123456"
even if a tool returns JSON with an escaped character. Reject a reference to
a stored conversation, since this request contains no text to inspect for it.

Run the examples and rejection cases with an installed build of this checkout.

```sh
python -I integration/test_protocols.py -v
```

## Use the same local policy for both formats

The [gateway instructions](../integration/gateways.md) cover client credentials,
the fixed model and target URL. For direct use, pass a decoded JSON object to
`inspect_request` and stop on either a match or a validation error.

```python
from streamredact_adapter.agent import AgentPolicy
from streamredact_adapter.protocols import inspect_request
from streamredact_native import Scanner

policy = AgentPolicy(Scanner([r"\bDEMO-[0-9]{6}\b"], []))

def allowed(protocol, body):
    try:
        return not inspect_request(policy, protocol, body)
    except ValueError:
        return False

history = [
    {"role": "user", "content": "Read the build log."},
    {"type": "function_call", "name": "read_file", "call_id": "c1",
     "arguments": '{"path":"build.log"}'},
    {"type": "function_call_output", "call_id": "c1", "output": "DEMO-123456x"},
]
assert allowed("responses", {"model": "demo", "input": history, "store": False})

messages = [
    {"role": "user", "content": "Read the build log."},
    {"role": "assistant", "content": [
        {"type": "tool_use", "name": "read_file", "id": "c1", "input": {"path": "build.log"}}
    ]},
    {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "c1", "content": r'{"line":"D\u0045MO-123456"}'}
    ]},
]
assert not allowed("anthropic", {"model": "demo", "max_tokens": 128, "messages": messages})
```

## Accepted request bodies

Both formats require a nonblank `model`. They accept optional boolean `stream`,
finite numeric `temperature` and `top_p`, a `tools` array and `tool_choice`.
Tool definitions accept an optional text `description` and boolean `strict`.
All names and IDs must be nonblank strings. Message, content and input arrays
must be nonempty. A text block contains exactly `type` and `text`.

### [Responses](https://developers.openai.com/api/reference/resources/responses/methods/create) · `responses`

- Require `input` as a string or list of the items below. Optional fields are
  string `instructions`, positive integer `max_output_tokens`, boolean
  `parallel_tool_calls` and `store: false`. Omitting `store` leaves the upstream
  default in effect. Configure retention at the provider separately.
- A message has an optional `type: "message"`, a `role` of `user`, `assistant`,
  `system` or `developer`, and `content` as text or a list of `input_text` blocks.
- A `function_call` requires `call_id`, `name` and `arguments` containing a JSON
  object encoded as a string. A `function_call_output` requires `call_id` and
  `output` as text or a list of `input_text` blocks. Both item types allow
  optional `id` and `status: "completed"`.
- A tool has `type: "function"`, `name` and a `parameters` object. Select a
  function with `{"type":"function","name":"read_file"}` or use the strings
  `none`, `auto` or `required`.

### [Anthropic Messages](https://platform.claude.com/docs/en/api/messages/create) · `anthropic`

- Require a positive integer `max_tokens` and a list of `messages`. Optional
  `system` accepts a string or a list of `text` blocks.
- Messages contain a `role` of `user` or `assistant` and `content` as a string
  or a list. Lists may mix `text` blocks with the role's tool blocks.
- Assistant `tool_use` blocks require `id`, `name` and an `input` object.
  User `tool_result` blocks require `tool_use_id` and `content` as a string or
  a list of `text` blocks. They accept an optional boolean `is_error`.
- A tool requires `name` and an `input_schema` object with `type: "object"`.
  Its own `type` may be omitted or set to `"custom"`. A choice is an object
  with `type` set to `auto`, `any`, `none`, or `tool`. Only `tool` takes a
  `name`, which is required.

## Deliberate limits

The inspector stops on the first match or unsupported shape. Unknown fields,
routing overrides, metadata, files, images, reasoning blocks, hosted tools,
item references, `conversation` and `previous_response_id` are rejected.
Send a self-contained request. The provider still validates schema semantics,
tool pairing and generation settings.

The scanner and optional source index check each text field independently,
including tool identifiers and definitions. They inspect keys, strings and
decoded numbers in JSON objects and arrays to depth 32. Responses function
arguments are checked both as supplied text and as decoded JSON. Anthropic
tool inputs arrive as objects. Text results also get a decoded pass when they
contain a JSON object, array or quoted string. Ordinary non-JSON logs and
source code are checked as text.

Matches do not span separate text blocks, fields or turns. Encoded data such
as base64 in a string stays opaque. A direct caller owns strict JSON decoding,
body limits, fixed-model checks and safe forwarding. A dictionary cannot retain
duplicate keys lost during parsing. Checking replayed history cannot undo a
tool invocation. Inspect arguments before invoking an external tool and check
the result before adding it to model context. See the [agent guide](../integration/agent-egress.md).
