import base64
import re
from pathlib import Path

from PIL import Image

root = Path(__file__).resolve().parents[1]
text = (root / "glitch.html").read_text(encoding="utf-8")
out = Path(__file__).resolve().parent / "assets"
out.mkdir(parents=True, exist_ok=True)


def save(name, mime, payload):
    ext = "png" if "png" in mime else "jpg"
    path = out / f"{name}.{ext}"
    path.write_bytes(base64.b64decode(payload))
    print(f"{path.name} {path.stat().st_size}")


pairs = re.findall(
    r"(base|patch)\.src='(data:image/[a-z]+);base64,([A-Za-z0-9+/=]+)'",
    text,
)
for name, mime, payload in pairs:
    save(name, mime, payload)

bg = re.search(r'bgSrc="(data:image/[a-z]+);base64,([A-Za-z0-9+/=]+)"', text)
save("work", bg.group(1), bg.group(2))

for name, mime, payload in re.findall(
    r'\{"name": "([a-z]+)".*?"src": "(data:image/[a-z]+);base64,([A-Za-z0-9+/=]+)"\}',
    text,
):
    save("cube-" + name, mime, payload)

base = Image.open(out / "base.jpg").convert("RGB").resize((768, 512), Image.Resampling.LANCZOS)
base.save(out / "base.jpg", "JPEG", quality=90, optimize=True)
patch = Image.open(out / "patch.png").convert("RGBA").resize((145, 105), Image.Resampling.LANCZOS)
patch.save(out / "patch.png", "PNG")
