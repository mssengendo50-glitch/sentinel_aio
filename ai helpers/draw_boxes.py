"""
Stand-alone helper: draw the AI bounding boxes from a diagnostic JSON onto an image.

Uses Pillow only (pip install pillow) - no OpenCV / numpy needed.

Usage:
    python draw_boxes.py [image.jpeg] [diag.json] [output.png]
"""
import json
import os
import sys

from PIL import Image, ImageDraw, ImageFont

INPUT_IMAGE_PATH = 'image.jpeg'
DATA_FILE_PATH = 'diag.txt'
OUTPUT_IMAGE_PATH = 'image_with_boxes.png'

BOX_COLOR = (0, 255, 0)


def _font(img_h):
    size = max(12, img_h // 60)
    for name in ("DejaVuSans-Bold.ttf", "arial.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            pass
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def draw_bounding_boxes(image_path, data_path, output_path):
    if not os.path.exists(image_path) or not os.path.exists(data_path):
        print("Error: Missing input image or data file.")
        return

    img = Image.open(image_path).convert("RGB")
    img_w, img_h = img.size
    print(f"Image loaded: {img_w}x{img_h}")

    with open(data_path, 'r') as f:
        data = json.load(f)

    boxes = (data.get("STM") or {}).get("boundingBoxes")
    if boxes is None:
        print("Error: Invalid JSON structure (STM.boundingBoxes missing).")
        return
    print(f"Found {len(boxes)} bounding box(es)")

    draw = ImageDraw.Draw(img)
    font = _font(img_h)
    line_w = max(2, img_h // 400)

    for box in boxes:
        x0, y0 = int(box["bx"]), int(box["by"])
        x1, y1 = x0 + int(box["bw"]), y0 + int(box["bh"])
        conf = box["%conf"]
        print(f"  Box -> x={x0} y={y0} w={box['bw']} h={box['bh']} conf={conf}%")

        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(img_w - 1, x1), min(img_h - 1, y1)
        draw.rectangle([x0, y0, x1, y1], outline=BOX_COLOR, width=line_w)

        label = f"{conf}%"
        l, t, r, b = draw.textbbox((0, 0), label, font=font)
        tw, th, pad = r - l, b - t, 3
        ly0 = max(0, y0 - th - 2 * pad)
        draw.rectangle([x0, ly0, x0 + tw + 2 * pad, ly0 + th + 2 * pad], fill=BOX_COLOR)
        draw.text((x0 + pad, ly0 + pad - t), label, fill=(0, 0, 0), font=font)

    img.save(output_path)
    print(f"Done! Saved to: '{output_path}'")


if __name__ == "__main__":
    args = sys.argv[1:] + [None, None, None]
    draw_bounding_boxes(args[0] or INPUT_IMAGE_PATH,
                        args[1] or DATA_FILE_PATH,
                        args[2] or OUTPUT_IMAGE_PATH)
