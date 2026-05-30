import cv2
import json
import os

# --- Configuration ---
INPUT_IMAGE_PATH = 'image.jpeg'
DATA_FILE_PATH = 'diag.txt'
OUTPUT_IMAGE_PATH = 'image_with_boxes.png'

def draw_bounding_boxes(image_path, data_path, output_path):
    if not os.path.exists(image_path) or not os.path.exists(data_path):
        print("Error: Missing input image or data file.")
        return

    image = cv2.imread(image_path)
    if image is None:
        print("Error: Failed to load image.")
        return

    img_height, img_width = image.shape[:2]
    print(f"Image loaded: {img_width}x{img_height}")

    with open(data_path, 'r') as f:
        data = json.load(f)

    if "STM" not in data or "boundingBoxes" not in data["STM"]:
        print("Error: Invalid JSON structure.")
        return

    boxes = data["STM"]["boundingBoxes"]
    print(f"Found {len(boxes)} bounding box(es)")

    box_color  = (0, 255, 0)
    font       = cv2.FONT_HERSHEY_SIMPLEX
    font_scale = 0.35
    thickness  = 1

    for box in boxes:
        x_start = int(box["bx"])
        y_start = int(box["by"])
        width   = int(box["bw"])
        height  = int(box["bh"])
        conf    = box["%conf"]

        x_end = x_start + width
        y_end = y_start + height

        print(f"  Box -> x={x_start} y={y_start} w={width} h={height} conf={conf}%")

        # Clamp to image boundaries
        x_start = max(0, x_start)
        y_start = max(0, y_start)
        x_end   = min(img_width,  x_end)
        y_end   = min(img_height, y_end)

        # Draw the bounding box
        cv2.rectangle(image, (x_start, y_start), (x_end, y_end), box_color, 2)

        # Confidence label above the box
        conf_text = f"{conf}%"
        (text_w, text_h), _ = cv2.getTextSize(conf_text, font, font_scale, thickness)

        # Small solid green background strip for the text
        label_x1 = x_start
        label_y1 = max(0, y_start - text_h - 6)
        label_x2 = x_start + text_w + 6
        label_y2 = y_start

        cv2.rectangle(image, (label_x1, label_y1), (label_x2, label_y2), box_color, -1)
        cv2.putText(image, conf_text,
                    (label_x1 + 3, label_y2 - 3),
                    font, font_scale, (0, 0, 0), thickness)  # Black text on green strip

    cv2.imwrite(output_path, image)
    print(f"Done! Saved to: '{output_path}'")

if __name__ == "__main__":
    draw_bounding_boxes(INPUT_IMAGE_PATH, DATA_FILE_PATH, OUTPUT_IMAGE_PATH)