"""Synthetic OCR and speech recognition output. No media or network access."""
import codecs
import json

from streamredact import Scanner

POLICY = Scanner([r"DEMO-[0-9]{6}\b"])


def text_deltas(parts):
    """One ordered, append-only field. Preserve the producer's exact spacing."""
    field = POLICY.redactor(replacement=b"[ID]")
    decoder = codecs.getincrementaldecoder("utf-8")()
    for part in parts:
        if text := decoder.decode(field.push(part.encode("utf-8"))):
            yield text
    if tail := decoder.decode(field.finish(), final=True):
        yield tail


def ticket(ocr_parts):
    """Only the filtered text enters the support ticket."""
    return json.dumps({"summary": "".join(text_deltas(ocr_parts))}, ensure_ascii=False)


def captions(events):
    """Each synthetic JSON event holds a draft or a new committed fragment."""
    def committed():
        for wire in events:
            event = json.loads(wire)
            if (not isinstance(event, dict) or set(event) != {"final", "text"}
                    or type(event["final"]) is not bool or not isinstance(event["text"], str)):
                raise ValueError("expected a boolean final flag and a text delta")
            if event["final"]:
                yield event["text"]

    for part in text_deltas(committed()):
        yield json.dumps({"delta": part}, ensure_ascii=False)


if __name__ == "__main__":
    print(ticket(["Screenshot: DEMO-12", "3456 closed"]))
    stream = [
        '{"final":false,"text":"Draft DEMO-999999"}',
        r'{"final":true,"text":"Call: DEMO\u002d12"}',
        '{"final":true,"text":"3456 closed"}',
    ]
    print("".join(json.loads(frame)["delta"] for frame in captions(stream)))
