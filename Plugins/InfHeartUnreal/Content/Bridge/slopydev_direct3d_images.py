"""Reference picture preparation for the Direct3D worker: transparency, clay refiner, 4-view sheets."""

from __future__ import annotations

import pathlib
from typing import Any, List, Tuple

try:
    from PIL import Image, ImageChops, ImageEnhance, ImageOps
except Exception:
    Image = None
    ImageChops = None
    ImageOps = None
    ImageEnhance = None

import slopydev_direct3d_graph as d3dgraph
from slopydev_direct3d_jobs import JobError, sanitize_name


PLAIN_BACKGROUND = (229, 229, 229)


def has_transparency(im: Any) -> bool:
    return im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info


def flatten(im: Any) -> Any:
    """RGB copy. Transparent areas become plain grey instead of whatever colour is stored under them."""
    if not has_transparency(im):
        return im.convert("RGB")
    rgba = im.convert("RGBA")
    base = Image.new("RGBA", rgba.size, (*PLAIN_BACKGROUND, 255))
    return Image.alpha_composite(base, rgba).convert("RGB")


def without_transparency(path: pathlib.Path, out_dir: pathlib.Path) -> pathlib.Path:
    """The same file, or a flattened copy if it has transparent areas (ComfyUI would show what is under them)."""
    if Image is None:
        return path
    with Image.open(path) as im:
        if not has_transparency(im):
            return path
        copy = out_dir / f"{sanitize_name(path.stem, 'img')}_flat.png"
        flatten(im).save(copy, format="PNG")
        return copy


def create_grayscale_refiner_image(source_path: pathlib.Path, out_path: pathlib.Path) -> pathlib.Path:
    """Produces a contrast-normalized neutral grayscale refiner image when a Qwen/NanoBanana clay pass isn't provided."""
    if Image is None:
        return source_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(source_path) as im:
        rgb = flatten(im)
        gray = ImageOps.grayscale(rgb)
        gray = ImageOps.autocontrast(gray, cutoff=1)
        gray = ImageEnhance.Contrast(gray).enhance(1.12)
        clay_rgb = Image.merge("RGB", (gray, gray, gray))
        clay_rgb.save(out_path, format="PNG")
    return out_path


def stitch_four_view_sheet(
    front_path: pathlib.Path,
    left_path: pathlib.Path,
    right_path: pathlib.Path,
    back_path: pathlib.Path,
    out_path: pathlib.Path,
) -> Tuple[bool, str, str]:
    """Stitches 4 individual views into PixelArtistry Workflow 02's exact order: Front | Left | Back | Right."""
    if Image is None:
        return False, "", "Pillow (PIL) is required to stitch 4 separate images. Pass a pre-stitched --sheet instead or install Pillow."
    ordered = [
        ("front", front_path),
        ("left", left_path),
        ("back", back_path),
        ("right", right_path),
    ]
    for label, p in ordered:
        if not p.is_file():
            return False, "", f"Missing {label} view image: {p}"

    loaded = []
    try:
        for _lbl, p in ordered:
            loaded.append(flatten(Image.open(p)))
        target_h = max(min(im.height, 1024) for im in loaded)
        target_w = target_h
        sheet = Image.new("RGB", (target_w * 4, target_h), PLAIN_BACKGROUND)
        for idx, im in enumerate(loaded):
            fitted = ImageOps.contain(im, (target_w, target_h))
            ox = idx * target_w + (target_w - fitted.width) // 2
            oy = (target_h - fitted.height) // 2
            sheet.paste(fitted, (ox, oy))
        out_path.parent.mkdir(parents=True, exist_ok=True)
        sheet.save(out_path, format="PNG")
        return True, str(out_path), ""
    except Exception as exc:
        return False, "", f"Failed stitching 4-view sheet: {exc}"
    finally:
        for im in loaded:
            try:
                im.close()
            except Exception:
                pass


def detect_sheet_boxes(sheet_path: pathlib.Path) -> Tuple[List[d3dgraph.Box], str]:
    """Finds the four views on a sheet by the background gaps between them."""
    if Image is None:
        raise JobError("Pillow is needed to read a 4-view sheet. Install it with: python -m pip install pillow")
    with Image.open(sheet_path) as opened:
        width, height = opened.size
        small = flatten(opened).resize((min(1024, width), 256))
    border = small.crop((0, 0, small.width, 4)).resize((1, 1), Image.BOX).getpixel((0, 0))
    red, green, blue = ImageChops.difference(small, Image.new("RGB", small.size, border)).split()
    differs = ImageChops.lighter(ImageChops.lighter(red, green), blue).point(lambda v: 255 if v > 30 else 0)
    columns = list(differs.resize((small.width, 1), Image.BOX).getdata())
    return d3dgraph.split_sheet([value > 5 for value in columns], width, height)
