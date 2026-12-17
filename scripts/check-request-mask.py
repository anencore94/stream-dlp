"""Probe the installed request masker locally, without a proxy or network calls."""
import sys


def main():
    try:
        from streamredact_adapter.findings import NamedRules

        policy = NamedRules({"dlp_patterns": [r"DEMO-[0-9]{6}\b"]})
        count = 1001
        control = "DEMO-1234567"
        actual, names = policy.mask("DEMO-123456 " * count + control)
    except Exception:
        print("Cannot run the mask check. Check the StreamRedact installation in this interpreter.",
              file=sys.stderr)
        return 2

    expected = "[REDACTED:pattern/0] " * count + control
    if actual != expected or names != ["pattern/0"] * count:
        print("Request mask check failed. Keep dlp_action set to block.", file=sys.stderr)
        return 1
    print("Request mask check passed. All 1,001 matches replaced and the near miss preserved.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
