"""Type-check the installed wheel from a consumer's perspective."""
from collections.abc import AsyncIterator, Iterator
from typing import TYPE_CHECKING, Literal

from streamredact import Redactor, Scanner, load_redaction_policy, redact_chunks, redact_chunks_async
from streamredact_native import Scan

if TYPE_CHECKING:
    from typing_extensions import assert_type


def exercise() -> None:
    scanner = Scanner([r"DEMO-[0-9]{6}"])
    stream = scanner.redactor(replacement=b"[ID]")
    output = stream.push(b"DEMO-12") + stream.push(bytearray(b"3456")) + stream.finish()
    assert output == b"[ID]"
    assert stream.replacements == 1
    scan = scanner.scan()
    hit = scanner.scan_chunks([b"DEMO-", b"123456"])
    assert hit == (0, 0, 11)
    if TYPE_CHECKING:
        async def chunks() -> AsyncIterator[bytes]:
            yield b"abc"

        assert_type(load_redaction_policy("rules.json"), Scanner)
        assert_type(redact_chunks_async(chunks(), policy=scanner), AsyncIterator[bytes])
        assert_type(redact_chunks([b"abc"], policy=scanner), Iterator[bytes])
        assert_type(stream, Redactor)
        assert_type(output, bytes)
        assert_type(stream.retained_bytes, int)
        assert_type(scanner.redactor().replacements, int | None)
        assert_type(scan, Scan)
        assert_type(scan.finish(), tuple[int, int, int] | None)
        assert_type(scanner.scan_chunks([b"a"]), tuple[int, int, int] | None)
        assert_type(scanner.chat_stream().finish(), Literal["allow", "match", "defer"])
        assert_type(scanner.turn_scan().inspect(b"abc"), bool)
        scanner.redactor(replacement="[ID]")  # type: ignore[arg-type]
        stream.push("abc")  # type: ignore[arg-type]


if __name__ == "__main__":
    exercise()
