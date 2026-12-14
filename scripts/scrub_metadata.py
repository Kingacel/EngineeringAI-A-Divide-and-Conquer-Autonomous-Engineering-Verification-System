"""Remove embedded metadata (author, local paths, timestamps, software notes) from PNG/JPEG files.

HOW IT WORKS: reopens each image, copies the PIXELS into a fresh image and saves it without any text chunks /
EXIF. Pixel data is verified identical before the file is replaced. Run `python scripts/scrub_metadata.py [--check]`;
--check only reports (exit 1 if anything would be changed) so it can run in CI.
"""
import sys
from pathlib import Path

from PIL import Image, ImageChops

ROOT = Path(__file__).resolve().parents[1]
KEEP = {"dpi", "transparency", "gamma"}


def scrub(path: Path, apply: bool) -> bool:
    im = Image.open(path)
    extra = {k: v for k, v in im.info.items() if k not in KEEP and k != "icc_profile"}
    exif = bool(getattr(im, "getexif", lambda: {})())
    if not extra and not exif:
        return False
    if apply:
        im.load()
        clean = Image.new(im.mode, im.size); clean.putdata(list(im.getdata()))
        if im.mode == "P":
            clean.putpalette(im.getpalette())
        if ImageChops.difference(im.convert("RGBA"), clean.convert("RGBA")).getbbox():
            raise RuntimeError(f"pixel mismatch for {path}; not replaced")
        clean.save(path, optimize=True)
    return True


def main():
    apply = "--check" not in sys.argv
    dirty = [p for p in ROOT.rglob("*") if p.suffix.lower() in (".png", ".jpg", ".jpeg") and ".git" not in p.parts and scrub(p, apply)]
    for p in dirty:
        print(("scrubbed " if apply else "has metadata: ") + str(p.relative_to(ROOT)))
    return 0 if apply or not dirty else 1


if __name__ == "__main__":
    sys.exit(main())
