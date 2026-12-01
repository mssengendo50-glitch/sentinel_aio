"""
Image helpers - Pillow only (no OpenCV / numpy).

Draws the AI bounding boxes reported in a diagnostic payload
(STM.boundingBoxes = [{"bx","by","bw","bh","%conf"}, ...]) onto a JPEG.
"""
import os

from PIL import Image, ImageDraw, ImageFont

BOX_COLOR = (0, 255, 0)
TEXT_COLOR = (0, 0, 0)


def _load_font(img_height):
    """Scale the label with the image so it stays readable on 5MP frames."""
    size = max(14, img_height // 40)
    for name in ("DejaVuSans-Bold.ttf", "DejaVuSans.ttf", "arial.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)  # Pillow >= 10.1
    except TypeError:
        return ImageFont.load_default()


def box_name(box):
    """Class label of a detection (firmware uses "name"; accept a few aliases)."""
    for k in ("name", "label", "class", "cls"):
        v = box.get(k)
        if v not in (None, ""):
            return str(v)
    return ""


def box_conf(box):
    return box.get("%conf", box.get("conf", box.get("confidence", "?")))


def get_boxes(payload):
    """Return the list of bounding boxes from a raw diagnostic payload (or [])."""
    if not isinstance(payload, dict):
        return []
    boxes = (payload.get("STM") or {}).get("boundingBoxes") or []
    return [b for b in boxes if isinstance(b, dict)]


def draw_boxes_on_file(image_path, boxes, output_path=None):
    """
    Draw boxes onto image_path (in place unless output_path is given).
    Returns the number of boxes drawn.
    """
    if not boxes or not os.path.exists(image_path):
        return 0

    with Image.open(image_path) as src:
        fmt = src.format or "JPEG"
        img = src.convert("RGB")

    draw = ImageDraw.Draw(img)
    img_w, img_h = img.size
    line_w = max(2, img_h // 400)
    font = _load_font(img_h)
    drawn = 0

    for box in boxes:
        try:
            x0 = int(box.get("bx", 0))
            y0 = int(box.get("by", 0))
            x1 = x0 + int(box.get("bw", 0))
            y1 = y0 + int(box.get("bh", 0))
        except (TypeError, ValueError):
            continue
        conf = box_conf(box)
        name = box_name(box)

        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(img_w - 1, x1), min(img_h - 1, y1)
        if x1 <= x0 or y1 <= y0:
            continue

        draw.rectangle([x0, y0, x1, y1], outline=BOX_COLOR, width=line_w)

        label = f"{name} {conf}%" if name else f"{conf}%"
        left, top, right, bottom = draw.textbbox((0, 0), label, font=font)
        tw, th = right - left, bottom - top
        pad = 3
        ly1 = y0
        ly0 = y0 - th - 2 * pad
        if ly0 < 0:  # no room above the box -> put label inside it
            ly0, ly1 = y0, y0 + th + 2 * pad
        draw.rectangle([x0, ly0, x0 + tw + 2 * pad, ly1], fill=BOX_COLOR)
        draw.text((x0 + pad, ly0 + pad - top), label, fill=TEXT_COLOR, font=font)
        drawn += 1

    if drawn:
        save_kwargs = {"quality": 92} if fmt.upper() in ("JPEG", "JPG") else {}
        img.save(output_path or image_path, format=fmt, **save_kwargs)
    return drawn
