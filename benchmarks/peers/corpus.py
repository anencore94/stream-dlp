"""Deterministic, synthetic text fields. Labels describe a policy, not live credentials."""

import hashlib
import json
import string
from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class Case:
    name: str
    family: str
    text: str
    deny: bool


def custom_rules(n):
    return [rf"\bLAB{i:03}-[0-9]{{6}}\b" for i in range(n)]


# A narrow example policy, not built-in support or a checksum/issuer validator.
COVERAGE = [r"\bAKIA[A-Z0-9]{16}\b", r"\bghp_[A-Za-z0-9]{36}\b",
            r"\b4[0-9]{3}(?:[ -]?[0-9]{4}){3}\b",
            r"\b[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,128}\.[A-Za-z]{2,16}\b"]


def synthetic(label, size, alphabet):
    data = hashlib.shake_256(label.encode()).digest(size)
    return "".join(alphabet[b % len(alphabet)] for b in data)


def coverage():
    for i in range(6):
        aws = "AKIA" + synthetic(f"test-aws-{i}", 16, string.ascii_uppercase + string.digits)
        git = "ghp_" + synthetic(f"test-git-{i}", 36, string.ascii_letters + string.digits)
        # Published test card format. Invalid check digits must not trigger the card policy.
        card = ("4111111111111111", "4242424242424242")[i % 2]
        separator = ("", "-", " ")[i // 2]
        card = separator.join(card[p:p+4] for p in range(0, 16, 4))
        email = f"demo{i}@example.org"
        for family, key, value, near in (
            ("aws", "aws_access_key_id", aws, aws[:-1]),
            ("github", "github_token", git, git[:-1]),
            ("card", "card number", card, card[:-1] + "9"),
            ("email", "contact email", email, email.replace("@", " at ")),
        ):
            template = ("{} = {}", "tool output · {}: {}.", '  {{"{}":"{}"}}',
                        "테스트 {} = {}\n", "build log\n{}: {}\nend", "field {}: [{}]")[i]
            for label, data, deny in (("match", value, True), ("near", near, False)):
                yield Case(f"{family}-{i}-{label}", family, template.format(key, data), deny)
    for i, text in enumerate(("public repository", "build finished", "query returned no records",
                              "코드 검토 완료", "no credential configured", '{"ok":true}', "hello world", "x" * 4096)):
        yield Case(f"benign-{i}", "benign", text, False)


def custom(n):
    for i in sorted({0, n // 2, n - 1}):
        prefix = f"LAB{i:03}-"
        for j, (text, deny) in enumerate((
            (prefix + "123456", True), (prefix.lower() + "123456", True),
            (f"file: {prefix}000012.", True), (f'{{"result":"{prefix}654321"}}', True),
            (prefix + "12345", False), (prefix + "1234567", False),
            ("x" + prefix + "123456", False), (prefix + "123456_", False),
        )):
            yield Case(f"lab-{n}-{i}-{j}", "lab", text, deny)
    yield Case(f"lab-{n}-unconfigured", "lab", f"LAB{n:03}-123456", False)
    yield Case(f"lab-{n}-clean", "lab", "public notes", False)


def fragments():
    """One fresh session per split. A denial is expected only at the final field."""
    for value, deny in (("LAB000-123456", True), ("LAB000-12345x", False)):
        for cut in range(1, len(value)):
            yield f"{deny}-split-{cut}", [value[:cut], value[cut:]], deny
        yield f"{deny}-bytes", list(value), deny
        yield f"{deny}-three", [value[:3], value[3:10], value[10:]], deny


def payload(size, rules, late, *, dense=False):
    tail = (f" LAB{rules-1:03}-123456" if late else " public.").encode()
    block = b" LAB000-12345x " if dense else b"public build completed. review source changes. "
    body = (block * (size // len(block) + 1))[:size - len(tail)] + tail
    assert len(body) == size
    return body.decode()


def fingerprint():
    cases = [asdict(case) for case in coverage()]
    for n in (1, 32, 128):
        cases.extend(asdict(case) for case in custom(n))
    data = [cases, list(fragments()), COVERAGE, custom_rules(128)]
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
