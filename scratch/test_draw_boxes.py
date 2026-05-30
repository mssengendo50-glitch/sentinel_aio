import os
import sys
import django
from django.utils import timezone
from PIL import Image, ImageDraw

# Set up Django environment
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'sentinel_aio.settings')
django.setup()

from sentinel_aio_server.models import DeviceDiagnostic, DeviceImage
from sentinel_aio_server.views import link_to_diagnostic

def test_visualization():
    print("--- Diagnostic Bounding Box Drawing Test ---")
    
    device_id = "TEST-DEVICE-001"
    timestamp = timezone.now()
    
    # 1. Create a dummy image file in media/test_images/
    media_dir = os.path.join(os.path.dirname(__file__), "..", "media")
    test_dir = os.path.join(media_dir, "test_images")
    os.makedirs(test_dir, exist_ok=True)
    
    img_filename = f"test_image_{int(timestamp.timestamp())}.jpg"
    img_path = os.path.join(test_dir, img_filename)
    
    # Create solid blue 800x480 dummy image
    print(f"Creating a dummy 800x480 image at: {img_path}")
    img = Image.new("RGB", (800, 480), color=(50, 50, 200))
    img.save(img_path)
    
    # 2. Create the mock DeviceDiagnostic with bounding boxes
    print("Creating mock DeviceDiagnostic...")
    diag = DeviceDiagnostic.objects.create(
        device_id=device_id,
        device_timestamp=timestamp,
        raw_payload={
            "device_id": device_id,
            "Date": timestamp.strftime("%Y%m%d%H%M%S"),
            "STM": {
                "boundingBoxeCount": 2,
                "boundingBoxes": [
                    {"%conf": 92, "bx": 100, "by": 100, "bw": 150, "bh": 200},
                    {"%conf": 87, "bx": 400, "by": 150, "bw": 120, "bh": 180}
                ]
            }
        }
    )
    print(f"  Created diagnostic ID: {diag.id}")
    
    # 3. Create the DeviceImage instance
    print("Creating mock DeviceImage...")
    # We save it under the correct upload_to folder structure or relative to MEDIA_ROOT
    relative_img_path = os.path.relpath(img_path, media_dir).replace("\\", "/")
    
    device_image = DeviceImage.objects.create(
        device_id=device_id,
        device_timestamp=timestamp,
        image_file=relative_img_path
    )
    print(f"  Created image ID: {device_image.id}")
    print(f"  Image file field value: {device_image.image_file.name}")
    print(f"  Image absolute path: {device_image.image_file.path}")
    
    # 4. Trigger linking logic
    print("Triggering link_to_diagnostic...")
    link_to_diagnostic(device_image)
    
    # Refresh from database
    device_image.refresh_from_db()
    
    print("\n--- Results ---")
    print(f"Linked Diagnostic ID: {device_image.linked_diagnostic_id}")
    print(f"Boxes Drawn flag: {device_image.boxes_drawn}")
    
    # 5. Verify the drawn output
    if device_image.linked_diagnostic_id == diag.id and device_image.boxes_drawn:
        print("\nSUCCESS: The image was successfully linked and bounding boxes were drawn.")
        
        # Verify the file is actually modified or exists
        if os.path.exists(img_path):
            print(f"Verified that the output file exists. Size: {os.path.getsize(img_path)} bytes.")
            
            # Draw a visual indicator to show where it was written
            try:
                out_img = Image.open(img_path)
                print(f"Verified image can be opened. Format: {out_img.format}, Size: {out_img.size}")
            except Exception as e:
                print(f"Error opening modified image: {e}")
        else:
            print("ERROR: Output file does not exist on disk.")
    else:
        print("\nFAILURE: Bounding boxes were not drawn or linking failed.")
        
    # Clean up test database records (keep image file for manual inspection if needed)
    print("\nCleaning up test records from database...")
    device_image.delete()
    diag.delete()
    print("Cleanup done.")

if __name__ == "__main__":
    test_visualization()
