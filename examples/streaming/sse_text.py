"""One synthetic response, one text field. No network or model credentials."""
import json
import re

import httpx
from httpx_sse import connect_sse
from streamredact import Scanner, redact_chunks

PATTERN = r"DEMO-[0-9]{6}\b"
POLICY = Scanner([PATTERN])


def text_deltas(events):
    """Decode the example protocol. A disconnect before [DONE] is an error."""
    for event in events:
        if event.data == "[DONE]":
            return
        item = event.json()
        if not isinstance(item, dict) or item.keys() != {"text"} or not isinstance(item["text"], str):
            raise ValueError("expected one text delta")
        yield item["text"].encode("utf-8")
    raise EOFError("incomplete response")


def filtered(events):
    # Only the bytes yielded here should reach the display or log.
    yield from redact_chunks(text_deltas(events), policy=POLICY, replacement=b"[ID]")


def response(parts):
    frames = [b"data: " + json.dumps({"text": text}, ensure_ascii=False).encode() + b"\n\n"
              for text in parts]
    return b"".join(frames) + b"data: [DONE]\n\n"


def replay(wire, transform=filtered):
    def serve(request):
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=wire)

    with httpx.Client(transport=httpx.MockTransport(serve)) as client:
        with connect_sse(client, "GET", "https://example.invalid/events") as source:
            source.response.raise_for_status()
            yield from transform(source.iter_sse())


if __name__ == "__main__":
    # Show the unfiltered baseline only for these synthetic inputs.
    for suffix in ("3456 closed", "34567 closed"):
        wire = response(["ticket DEMO-12", suffix])
        per_event = (re.sub(PATTERN.encode(), b"[ID]", part, flags=re.I)
                     for part in replay(wire, text_deltas))
        print("Per-event regex:", b"".join(per_event).decode())
        print("StreamRedact:   ", b"".join(replay(wire)).decode())
