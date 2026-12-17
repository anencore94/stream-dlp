"""Run the CLI with the Python interpreter that installed StreamRedact."""

from streamredact_adapter.cli import main

if __name__ == "__main__":
    raise SystemExit(main(prog="python -m streamredact"))
