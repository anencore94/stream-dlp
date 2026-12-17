"""Incremental byte filtering with the native StreamRedact engine."""

from collections.abc import AsyncIterable, AsyncIterator, Iterable, Iterator
from os import PathLike

from streamredact_native import Redactor, Scanner

__all__ = ["Redactor", "Scanner", "load_redaction_policy", "redact_chunks", "redact_chunks_async"]

_Chunk = bytes | bytearray | memoryview


def load_redaction_policy(path: str | PathLike[str]) -> Scanner:
    """Compile a UTF-8 JSON file as for redact --policy. Invalid files raise ValueError."""
    from streamredact_adapter.findings import redaction_scanner
    from streamredact_adapter.rules import read_policy

    scanner: Scanner = redaction_scanner(read_policy(path))
    return scanner


def redact_chunks(
    chunks: Iterable[_Chunk], *, policy: Scanner, replacement: bytes | None = None,
) -> Iterator[bytes]:
    """Filter one byte field lazily. Only normal exhaustion flushes the tail.

    The caller owns the input. Output can be released before the final verdict,
    so use a whole-request scan instead when a denial must send zero bytes.
    """
    field = policy.redactor(replacement=replacement)
    for chunk in chunks:
        if ready := field.push(chunk):
            yield ready
    if tail := field.finish():
        yield tail


async def redact_chunks_async(
    chunks: AsyncIterable[_Chunk], *, policy: Scanner, replacement: bytes | None = None,
) -> AsyncIterator[bytes]:
    """Filter one async byte field without prefetching or flushing on cancellation.

    Consume the iterator to completion for the tail. The caller owns the input
    and must handle any output already forwarded when an error occurs.
    """
    field = policy.redactor(replacement=replacement)
    async for chunk in chunks:
        if ready := field.push(chunk):
            yield ready
    if tail := field.finish():
        yield tail
