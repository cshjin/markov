"""Generate MarkovStudio brand assets for the pinned desktop fork (a maintainer tool).

The Markov mark is drawn from the same geometry as ``web/public/markov.svg``. Every
upstream app icon, favicon and identity mark is regenerated at its original size and
format under ``desktop/upstream/``. Record the replaced originals afterwards:

    uv run --with pillow python scripts/brand_assets.py --source .markov/opencode-source
    uv run python scripts/prepare_opencode.py --source .markov/opencode-source --lock
"""

import argparse
import io
import subprocess
from pathlib import Path, PurePosixPath

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
BACKGROUND = (23, 62, 53, 255)  # #173e35
STROKE = (213, 243, 211, 255)  # #d5f3d3
DOT = (194, 235, 142, 255)  # #c2eb8e
CANVAS = (250, 251, 248, 255)  # #fafbf8, the web canvas
SVG = (ROOT / "web/public/markov.svg").read_text(encoding="utf-8")
# Whole channel icon trees, and the direct contents of the public/identity folders.
TREES = ("packages/desktop/icons/prod/", "packages/desktop/icons/dev/")
# packages/app/public links into packages/ui/src/assets, which holds the real files.
FOLDERS = ("packages/ui/src/assets/favicon", "packages/ui/src/assets/images", "packages/identity")
IMAGES = {".png", ".ico", ".icns", ".svg"}
# macOS draws dock/ICNS artwork inside a transparent margin; other platforms are full bleed.
INSET = 22 / 256


def mark(size: int, *, inset: float = 0.0, supersample: int = 4) -> Image.Image:
    """The Markov mark: a rounded square, an M stroke and the accent dot."""
    canvas = size * supersample
    image = Image.new("RGBA", (canvas, canvas), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    offset = canvas * inset
    unit = (canvas - 2 * offset) / 64

    def point(x: float, y: float) -> tuple[float, float]:
        return offset + x * unit, offset + y * unit

    draw.rounded_rectangle((*point(0, 0), *point(64, 64)), radius=17 * unit, fill=BACKGROUND)
    stroke = [point(15, 44), point(15, 21), point(32, 36), point(49, 21), point(49, 44)]
    width = 6 * unit
    draw.line(stroke, fill=STROKE, width=round(width), joint="curve")
    for x, y in (stroke[0], stroke[-1]):
        draw.ellipse((x - width / 2, y - width / 2, x + width / 2, y + width / 2), fill=STROKE)
    cx, cy = point(49, 20)
    radius = 5 * unit
    draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), fill=DOT)
    return image.resize((size, size), Image.Resampling.LANCZOS)


def banner(width: int, height: int) -> Image.Image:
    image = Image.new("RGBA", (width, height), CANVAS)
    size = min(width, height) // 2
    image.alpha_composite(mark(size), ((width - size) // 2, (height - size) // 2))
    return image


def encode(relative: str, original: bytes) -> bytes:
    suffix = PurePosixPath(relative).suffix.lower()
    if suffix == ".svg":
        return SVG.encode("utf-8")
    source = Image.open(io.BytesIO(original))
    width, height = source.size
    output = io.BytesIO()
    if suffix == ".ico":
        sizes = sorted(source.info.get("sizes") or {(width, height)})
        largest = max(size for size, _ in sizes)
        mark(largest).save(
            output,
            format="ICO",
            sizes=sizes,
            append_images=[mark(size) for size, _ in sizes if size != largest],
        )
    elif suffix == ".icns":
        mark(1024, inset=INSET).save(output, format="ICNS")
    elif width != height:
        banner(width, height).save(output, format="PNG", optimize=True)
    else:
        name = PurePosixPath(relative).name
        inset = INSET if name == "dock.png" else 0.0
        mark(width, inset=inset).save(output, format="PNG", optimize=True)
    return output.getvalue()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=ROOT / ".markov/opencode-source")
    args = parser.parse_args()
    pin = __import__("json").loads((ROOT / "desktop/upstream.json").read_text(encoding="utf-8"))
    names = subprocess.check_output(
        ["git", "-C", str(args.source), "ls-tree", "-r", "--name-only", pin["commit"]],
        encoding="utf-8",
    ).splitlines()
    selected = [
        name
        for name in names
        if PurePosixPath(name).suffix.lower() in IMAGES
        and (name.startswith(TREES) or str(PurePosixPath(name).parent) in FOLDERS)
    ]
    for relative in selected:
        original = subprocess.check_output(
            ["git", "-C", str(args.source), "show", f"{pin['commit']}:{relative}"]
        )
        target = ROOT / "desktop/upstream" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(encode(relative, original))
    print(f"Generated {len(selected)} brand assets.")


if __name__ == "__main__":
    main()
