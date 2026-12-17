"""Five local examples. Use one field per stream and compile rules once."""
import asyncio
import codecs
import io
import json

from streamredact import Scanner

policy = Scanner([r"DEMO-[0-9]{6}\b"], [])


def write_all(sink, data):
    """Drain a filtered chunk before reading more input."""
    if not data:
        return
    remaining = memoryview(data)
    while remaining:
        written = sink.write(remaining)
        if written is None:
            raise BlockingIOError("log sink would block")
        if type(written) is not int or not 0 < written <= len(remaining):
            raise OSError("invalid log write count")
        remaining = remaining[written:]


def log_pipe(source, sink):
    """Filter one blocking binary stream. The caller owns and flushes the sink."""
    field = policy.redactor()
    while True:
        chunk = source.read1(65536)
        if chunk is None:
            raise BlockingIOError("log source would block")
        if not chunk:
            break
        write_all(sink, field.push(chunk))
    write_all(sink, field.finish())


async def model_text(deltas):
    """Apply after extracting text deltas from one response, before framing."""
    field = policy.redactor()
    async for part in deltas:
        if clean := field.push(part.encode()):
            yield clean
    if tail := field.finish():
        yield tail


async def model_strings(deltas):
    """Yield valid text for one UI stream, even when output splits a code point."""
    decoder = codecs.getincrementaldecoder("utf-8")()
    async for chunk in model_text(deltas):
        if text := decoder.decode(chunk):
            yield text
    if tail := decoder.decode(b"", final=True):
        yield tail


def tool_result(payload):
    """Edit only the message field of a JSON tool result."""
    result = json.loads(payload)
    field = policy.redactor()
    clean = field.push(result["message"].encode()) + field.finish()
    result["message"] = clean.decode()
    return json.dumps(result)


def trace_attributes(attributes):
    """Preserve independent field boundaries on each span."""
    result = {}
    for name, value in attributes.items():
        if isinstance(value, str):
            field = policy.redactor()
            value = (field.push(value.encode()) + field.finish()).decode()
        result[name] = value
    return result


def forward_if_clean(body, send):
    """Check one complete plain-text payload before dispatch."""
    if policy.scan_chunks([body]) is None:
        send(body)


async def demo():
    sink = io.BytesIO()
    log_pipe(io.BytesIO(b"job DEMO-123456 done"), sink)
    assert sink.getvalue() == b"job  done"
    print("Log pipe     ", sink.getvalue())

    async def chunks():
        for part in ["Hello DEM", "O-123", "456!"]:
            yield part

    text = "".join([part async for part in model_strings(chunks())])
    assert text == "Hello !"
    print("Model deltas ", text)
    payload = tool_result('{"message":"DEMO-123456","ok":true}')
    assert json.loads(payload) == {"message": "", "ok": True}
    print("Tool result  ", payload)
    span = trace_attributes({"id": "DEMO-123456", "n": 4})
    assert span == {"id": "", "n": 4}
    print("Trace        ", span)
    sent = []
    forward_if_clean(b"late DEMO-123456", sent.append)
    assert not sent
    print("Denied       ", len(sent), "calls,", sum(map(len, sent)), "bytes sent")
    forward_if_clean(b"DEMO-1234567", sent.append)
    assert sent == [b"DEMO-1234567"]
    print("Allowed      ", len(sent), "call,", sum(map(len, sent)), "bytes sent")
    print("5 examples passed")


if __name__ == "__main__":
    asyncio.run(demo())
