"""Bundle the four public synthetic fixtures into one portable demo."""
from base64 import b64encode
from pathlib import Path
import sys

root = Path(__file__).resolve().parent
page = (root / "index.html").read_text(encoding="utf-8")
for name in ("ticket.png", "masked.png", "digits.wav", "muted.wav"):
    mime = "image/png" if name.endswith(".png") else "audio/wav"
    uri = f"data:{mime};base64," + b64encode((root / name).read_bytes()).decode("ascii")
    link = f'href="{name}" target="_blank" rel="noopener">Open '
    source = f'src="{name}"'
    if page.count(link) != 1 or page.count(source) != 1:
        raise SystemExit(f"unexpected media markup for {name}")
    page = page.replace(link, f'href="{uri}" download="{name}">Save ')
    page = page.replace(source, f'src="{uri}"')
with Path(sys.argv[1]).open("x", encoding="utf-8") as output:
    output.write(page)
