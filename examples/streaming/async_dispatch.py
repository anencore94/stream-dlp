"""Hold one plain byte field until its final verdict, then dispatch at most once."""
import asyncio

from streamredact import Scanner


async def dispatch(chunks, policy, send, *, max_bytes=1024 * 1024):
    """Return False on a match. Propagate errors. The caller owns the source."""
    if type(max_bytes) is not int or max_bytes < 0:
        raise ValueError("max_bytes must be a non-negative integer")
    body = bytearray()
    field = policy.scan()
    async for chunk in chunks:
        if type(chunk) is not bytes:
            raise TypeError("expected immutable bytes")
        if len(chunk) > max_bytes - len(body):
            raise ValueError("request exceeds byte limit")
        if field.push(chunk) is not None:
            return False
        body.extend(chunk)
    if field.finish() is not None:
        return False
    await send(bytes(body))
    return True


async def demo():
    policy = Scanner([r"DEMO-[0-9]{6}\b"])
    sent = []

    async def receive(suffix):
        yield b"ticket DEMO-12"
        yield suffix

    async def send(body):
        # A real sender would open the provider connection here.
        sent.append(body)

    allowed = await dispatch(receive(b"3456"), policy, send)
    assert not allowed and not sent
    print("Denied", len(sent), "calls,", sum(map(len, sent)), "bytes")
    allowed = await dispatch(receive(b"34567"), policy, send)
    assert allowed and sent == [b"ticket DEMO-1234567"]
    print("Allowed", len(sent), "call,", sum(map(len, sent)), "bytes")


if __name__ == "__main__":
    asyncio.run(demo())
