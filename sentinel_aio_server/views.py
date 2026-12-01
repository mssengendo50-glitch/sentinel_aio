from django.shortcuts import render
from django.http import HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.shortcuts import render, get_object_or_404
from django.core.paginator import Paginator
from django.contrib import messages
from django.shortcuts import redirect
from django.urls import reverse
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.parsers import MultiPartParser, FormParser, FileUploadParser
import os

from .models import RawFrameUpload, DeviceDiagnostic, DeviceImage, DeviceCommand, UploadLog, Device, ServerEvent
from .imaging import get_boxes, draw_boxes_on_file
from .storage import ensure_media_room, log_event, storage_summary, delete_image
from . import diag_utils
from django.utils import timezone
from datetime import datetime, timedelta, date
from django.db.models.functions import TruncDate
from django.db.models import Count, Q, Sum
from django.http import FileResponse, Http404
from django.views.decorators.http import require_POST
from django.contrib.admin.views.decorators import staff_member_required
import hashlib
import tempfile
import json
import pytz
import csv
import io
import zipfile



# -------------------------------------------------
# Helpers
# -------------------------------------------------

from rest_framework.parsers import BaseParser

class OctetStreamParser(BaseParser):
    media_type = 'application/octet-stream'

    def parse(self, stream, media_type=None, parser_context=None):
        return stream.read()

def parse_device_timestamp(filename):
    """
    Parses timestamps from filename. Supports:
    - YYYYMMDDHHMM (12 digits)
    - YYYYMMDDHHMMSS (14 digits)
    - Separators like - or _ (e.g., 2026-01-13_13-30-05)
    Returns a timezone-aware datetime object or None if parsing fails.
    """
    if not filename:
        return None
        
    import re
    # Try 14 digits first (with seconds)
    match_14 = re.search(r'(\d{4})[-_]?(\d{2})[-_]?(\d{2})[-_]?(\d{2})[-_]?(\d{2})[-_]?(\d{2})', filename)
    if match_14:
        try:
            ts_str = "".join(match_14.groups())
            naive_dt = datetime.strptime(ts_str, "%Y%m%d%H%M%S")
            return timezone.make_aware(naive_dt, pytz.UTC)
        except (ValueError, TypeError):
            pass

    # Try 12 digits (no seconds)
    match_12 = re.search(r'(\d{4})[-_]?(\d{2})[-_]?(\d{2})[-_]?(\d{2})[-_]?(\d{2})', filename)
    if match_12:
        try:
            ts_str = "".join(match_12.groups())
            naive_dt = datetime.strptime(ts_str, "%Y%m%d%H%M")
            return timezone.make_aware(naive_dt, pytz.UTC)
        except (ValueError, TypeError):
            pass

    return None

def decode_wifi_filename(filename):
    """
    Decodes WiFi module filename encoding.
    The module cannot send dots in URL params, so extensions
    are encoded as __ext__ and need to be converted back to .ext
    
    Examples:
        202604221645__jpg__   -> 202604221645.jpg
        image1__png__         -> image1.png
        frame__bin__          -> frame.bin
    """
    import re
    return re.sub(r'__(\w+)__$', r'.\1', filename)

def register_device_activity(device_id):
    """Registers or updates the last_seen timestamp for a device."""
    if not device_id or device_id == "UNKNOWN_DEVICE":
        return
    device, created = Device.objects.get_or_create(device_id=device_id)
    if not created:
        device.last_seen = timezone.now()
        device.save(update_fields=['last_seen'])

def csq_to_dbm(rssi):
    """
    Converts standard 3GPP AT+CSQ RSSI index (0-31, 99) to dBm.
    Formula: dBm = -113 + (2 * rssi)
    Index 99 means unknown.
    """
    if rssi is None:
        return None
    
    try:
        rssi_int = int(rssi)
        if rssi_int == 99:
            return None
        if 0 <= rssi_int <= 31:
            return -113 + (2 * rssi_int)
    except (ValueError, TypeError):
        pass
    return rssi

# -------------------------------------------------
# Utility: Time API
# -------------------------------------------------

class TimeAPIView(APIView):
    """
    Returns current server time for device synchronization.
    """
    permission_classes = [AllowAny]

    def get(self, request, format=None):
        now = timezone.now()
        # Constructing a manual string with carriage returns for LTE module sync
        import json
        data = {
            "year": now.year,
            "month": now.month,
            "day": now.day,
            "hour": now.hour,
            "minute": now.minute,
            "second": now.second,
            "timezone": "UTC"
        }
        raw_content = f"\r\n{json.dumps(data)}\r\n"
        return HttpResponse(raw_content, content_type="text/plain")


# -------------------------------------------------
# Landing page
# -------------------------------------------------

def landing_page_view(request):
    return render(request, 'landing.html', {})


# -------------------------------------------------
# DEBUG: view raw body exactly as received
# -------------------------------------------------

@csrf_exempt
def view_raw_body(request):
    if request.method != "POST":
        return HttpResponse(
            "POST to this endpoint to see the raw body.",
            content_type="text/plain"
        )

    raw_bytes = request.body or b""
    raw_text = raw_bytes.decode("utf-8", errors="replace")

    return HttpResponse(raw_text, content_type="text/plain")


# -------------------------------------------------
# PRODUCTION: multipart upload endpoint
# -------------------------------------------------

class SimpleUploadView(APIView):
    permission_classes = [AllowAny]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request, format=None):
        """
        Expected multipart fields:
        - file        (required)
        - device_id   (optional)
        """
        uploaded_file = request.FILES.get("file")
        device_id = (
            request.POST.get("device_id")
            or request.headers.get("X-Device-ID")
            or request.headers.get("User-Agent")
            or "UNKNOWN_DEVICE"
        )

        try:
            if not uploaded_file:
                error_msg = "Missing multipart field 'file'."
                UploadLog.objects.create(
                    device_id=device_id,
                    upload_type='RAW_FRAME',
                    success=False,
                    error_message=error_msg,
                    status_code=400
                )
                return Response(
                    {
                        "error": error_msg,
                        "received_files": list(request.FILES.keys())
                    },
                    status=status.HTTP_400_BAD_REQUEST
                )

            device_timestamp = parse_device_timestamp(uploaded_file.name)

            upload = RawFrameUpload.objects.create(
                raw_file=uploaded_file,
                device_id=device_id,
                device_timestamp=device_timestamp
            )

            # NEW: auto-linking logic
            link_to_diagnostic(upload)
            register_device_activity(device_id)

            UploadLog.objects.create(
                device_id=device_id,
                upload_type='RAW_FRAME',
                success=True,
                status_code=201,
                filename=uploaded_file.name
            )

            return Response(
                {
                    "message": "Raw frame received successfully",
                    "upload_id": upload.id,
                    "device_id": device_id,
                    "filename": uploaded_file.name,
                    "size_bytes": uploaded_file.size,
                },
                status=status.HTTP_201_CREATED
            )
        except Exception as e:
            UploadLog.objects.create(
                device_id=device_id,
                upload_type='RAW_FRAME',
                success=False,
                error_message=str(e),
                status_code=500,
                filename=uploaded_file.name if uploaded_file else None
            )
            log_event("ERROR", "UPLOAD", f"Raw frame upload failed: {e}", device_id=device_id)
            return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


# -------------------------------------------------
# Phase 2: Structured Telemetry & Image Endpoints
# -------------------------------------------------

class DiagnosticUploadView(APIView):
    permission_classes = [AllowAny]

    def post(self, request, format=None):
        """
        Expected nested JSON payload:
        - MSP0: battery/charger telemetry + config
        - STM: connectivity/system info
        - device_id: unit identity
        - Date: YYYYMMDDHHMM
        """
        data = request.data
        device_id = data.get("device_id") or request.headers.get("X-Device-ID") or "UNKNOWN_DEVICE"
        
        try:
            # Split payload components
            mspm0 = data.get("MSPM0", {})
            stm = data.get("STM", {})
            
            # Parse Device Date
            date_str = data.get("Date")
            device_dt = parse_device_timestamp(date_str)

            # 1. Check for command confirmation
            confirmed_id = mspm0.get("confirmed_command_id") or data.get("confirmed_command_id")
            if confirmed_id:
                DeviceCommand.objects.filter(id=confirmed_id, device_id=device_id, status='SENT').update(status='COMPLETED')
            
            # Any remaining SENT commands for this device are considered FAILED 
            # because the device woke up but didn't confirm them.
            DeviceCommand.objects.filter(device_id=device_id, status='SENT').update(status='FAILED')

            # 2. Create diagnostic record
            diagnostic = DeviceDiagnostic.objects.create(
                device_id=device_id,
                device_timestamp=device_dt,
                raw_payload=data,
                # MSPM0 Telemetry
                soc=mspm0.get("soc"),
                soh=mspm0.get("soh"),
                cycles=mspm0.get("cycles"),
                lowbattery=bool(mspm0.get("lowbattery", False)),
                vbat=mspm0.get("vbat"),
                ibat=mspm0.get("ibat"),
                vchg=mspm0.get("vchg"),
                vsys=mspm0.get("vsys"),
                ichg=mspm0.get("ichg"),
                avgi=mspm0.get("avgi"),
                avgpwr=mspm0.get("avgpwr"),
                gtmp=mspm0.get("gtmp"),
                ctmp=mspm0.get("ctmp"),
                btmp=mspm0.get("btmp"),
                state=mspm0.get("state"),
                wake=mspm0.get("wake") or mspm0.get("trigger"),
                adapter=bool(mspm0.get("adapter", False)),
                safety=mspm0.get("safety"),
                battstat=mspm0.get("battstat"),
                chgflags=mspm0.get("chgflags"),
                faultflags=mspm0.get("faultflags"),
                chgstat=mspm0.get("chgstat"),
                # MSPM0 Config Snapshot & Wake Mode
                cfg_wake_interval=mspm0.get("wake_interval"),
                cfg_wake_mode=mspm0.get("wake_mode"),
                cfg_vreg=mspm0.get("vreg"),
                cfg_ichg=mspm0.get("cfg_ichg"),
                cfg_iindpm=mspm0.get("iindpm"),
                cfg_vindpm=mspm0.get("vindpm"),
                cfg_vsysmin=mspm0.get("vsysmin"),
                cfg_iprechg=mspm0.get("iprechg"),
                cfg_iterm=mspm0.get("iterm"),
                # Wake trigger & Sensors
                wake_trigger=mspm0.get("trigger") or mspm0.get("wake"),
                lux=mspm0.get("lux"),
                accel_x=mspm0.get("accel_x"),
                accel_y=mspm0.get("accel_y"),
                accel_z=mspm0.get("accel_z"),
                # Newer firmware fields (filterable columns)
                fw_version=(str(stm.get("fw"))[:32] if stm.get("fw") is not None else None),
                reset_cause=(str(stm.get("reset_cause"))[:32] if stm.get("reset_cause") is not None else None),
                connectivity=(str(stm.get("connectivity"))[:20] if stm.get("connectivity") is not None else None),
                # STM Connectivity
                lte_stat=stm.get("lte_stat"),
                lte_sig=csq_to_dbm(stm.get("lte_sig")),
                sim_pres=bool(stm.get("sim_pres", False)),
                sim_num=stm.get("sim_num"),
                net=stm.get("net"),
                wifi_stat=stm.get("wifi_stat"),
                last_comm_epoch=stm.get("last_comm"),
                sd_pres=bool(stm.get("sd_pres", False)),
                sd_used=stm.get("sd_used") or stm.get("sd_free"),
                lte_sent=stm.get("lte_sent"),
                cam_res=stm.get("cam_res"),
            )

            perform_retroactive_linking(diagnostic)
            register_device_activity(device_id)
            record_health_events(diagnostic)

            # 3. Check for pending commands
            response_data = {
                "message": "Diagnostic received",
                "id": diagnostic.id,
                "device_id": device_id,
                "timestamp_linked": bool(device_dt)
            }

            pending_command = DeviceCommand.objects.filter(device_id=device_id, status='PENDING').order_by('-created_at').first()
            if pending_command:
                now = timezone.now()
                payload = pending_command.payload
                
                response_data["configuration"] = {
                    "command_id": pending_command.id,
                    "rtc": {
                        "year": now.year,
                        "month": now.month,
                        "day": now.day,
                        "hour": now.hour,
                        "minute": now.minute,
                        "second": now.second,
                        "wake_interval_minutes": payload.get("wake_interval_minutes", 10)
                    },
                    "charger": {
                        "vreg_mV": payload.get("vreg_mV", 4200),
                        "ichg_mA": payload.get("ichg_mA", 500),
                        "iindpm_mA": payload.get("iindpm_mA", 1500),
                        "vindpm_mV": payload.get("vindpm_mV", 4500),
                        "vsysmin_mV": payload.get("vsysmin_mV", 3500),
                        "iprechg_mA": payload.get("iprechg_mA", 50),
                        "iterm_mA": payload.get("iterm_mA", 50)
                    }
                }
                pending_command.status = 'SENT'
                pending_command.save()

            UploadLog.objects.create(
                device_id=device_id,
                upload_type='DIAGNOSTIC',
                success=True,
                status_code=201
            )
            return Response(response_data, status=status.HTTP_201_CREATED)
        except Exception as e:
            UploadLog.objects.create(
                device_id=device_id,
                upload_type='DIAGNOSTIC',
                success=False,
                error_message=str(e),
                status_code=500
            )
            log_event("ERROR", "UPLOAD", f"Diagnostic upload failed: {e}", device_id=device_id)
            return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class DeviceImageUploadView(APIView):
    permission_classes = [AllowAny]
    parser_classes = [OctetStreamParser, MultiPartParser, FormParser]

    def post(self, request, format=None):
        uploaded_file = None
        device_id = (
            request.POST.get("device_id")            # LTE multipart form field
            or request.query_params.get("deviceId")  # WiFi URL param
            or request.headers.get("X-Device-ID")    # Either via header
            or "UNKNOWN_DEVICE"
        )

        try:
            if isinstance(request.data, bytes) and request.data:
                from django.core.files.uploadedfile import InMemoryUploadedFile

                # Use filename from query params if available, else a default
                fname = request.query_params.get("filename", "upload.bin")

                uploaded_file = InMemoryUploadedFile(
                    file=io.BytesIO(request.data),
                    field_name="file",
                    name=fname,
                    content_type="application/octet-stream",
                    size=len(request.data),
                    charset=None
                )

            if not uploaded_file:
                uploaded_file = request.FILES.get("file")

            if not uploaded_file:
                error_msg = "No file content detected."
                UploadLog.objects.create(
                    device_id=device_id,
                    upload_type='IMAGE',
                    success=False,
                    error_message=error_msg,
                    status_code=400
                )
                log_event("WARNING", "UPLOAD", "Image upload with no file content", device_id=device_id)
                return Response({
                    "error": error_msg,
                    "debug_data_type": str(type(request.data)),
                }, status=status.HTTP_400_BAD_REQUEST)

            if not hasattr(uploaded_file, 'name') or not uploaded_file.name:
                url_filename = request.query_params.get("filename")
                if url_filename:
                    uploaded_file.name = decode_wifi_filename(url_filename)
                else:
                    uploaded_file.name = f"upload_{timezone.now().strftime('%Y%m%d%H%M%S')}.bin"
            else:
                # Also decode existing name if it came from octet-stream block
                uploaded_file.name = decode_wifi_filename(uploaded_file.name)

            original_name = os.path.basename(uploaded_file.name)
            device_timestamp = parse_device_timestamp(original_name)

            # --- Fingerprint the upload (detect retransmissions) ---
            hasher = hashlib.sha256()
            for chunk in uploaded_file.chunks():
                hasher.update(chunk)
            digest = hasher.hexdigest()
            size = uploaded_file.size or 0
            uploaded_file.seek(0)

            identical = DeviceImage.objects.filter(device_id=device_id, sha256=digest).order_by('id').first()
            if identical:
                # Byte-identical retransmission: don't store it twice.
                identical.retransmit_count += 1
                identical.last_retransmit_at = timezone.now()
                identical.save(update_fields=['retransmit_count', 'last_retransmit_at'])
                register_device_activity(device_id)
                UploadLog.objects.create(
                    device_id=device_id, upload_type='IMAGE', success=True, status_code=201,
                    filename=original_name, error_message=f"Retransmission of image #{identical.id} (not stored again)",
                )
                log_event("INFO", "DUPLICATE",
                          f"Image '{original_name}' retransmitted (identical to #{identical.id}, x{identical.retransmit_count})",
                          device_id=device_id, image=identical, dedupe_hours=0)
                # 201 so firmware treats it as delivered and stops retrying.
                return Response({
                    "message": "Image already received (retransmission ignored)",
                    "id": identical.id,
                    "device_id": device_id,
                    "filename": original_name,
                    "duplicate": True,
                }, status=status.HTTP_201_CREATED)

            # --- Media budget: images must never starve the diagnostics DB ---
            ok, used, limit = ensure_media_room(size, device_id=device_id)
            if not ok:
                msg = (f"Media storage budget full ({used // (1024 * 1024)} / {limit // (1024 * 1024)} MB) - "
                       f"image rejected. Diagnostics are still accepted.")
                UploadLog.objects.create(device_id=device_id, upload_type='IMAGE', success=False,
                                         error_message=msg, status_code=507, filename=original_name)
                log_event("ERROR", "STORAGE", "Media storage budget full - images are being rejected",
                          device_id=None, details={"used": used, "limit": limit})
                return Response({"error": msg}, status=507)

            # Same filename as an earlier image but different bytes -> flag it
            same_name = None
            if device_timestamp:  # skip generic names like upload.bin
                same_name = DeviceImage.objects.filter(
                    device_id=device_id, original_filename=original_name
                ).order_by('id').first()

            image = DeviceImage.objects.create(
                image_file=uploaded_file,
                device_id=device_id,
                device_timestamp=device_timestamp,
                original_filename=original_name,
                file_size=size,
                sha256=digest,
                is_duplicate=bool(same_name),
                duplicate_of=same_name,
            )

            if same_name:
                log_event("WARNING", "DUPLICATE",
                          f"Image name '{original_name}' already on server as #{same_name.id} but content differs (stored as #{image.id})",
                          device_id=device_id, image=image, dedupe_hours=0)

            link_to_diagnostic(image)
            register_device_activity(device_id)

            UploadLog.objects.create(
                device_id=device_id,
                upload_type='IMAGE',
                success=True,
                status_code=201,
                filename=original_name
            )

            return Response({
                "message": "Image received successfully",
                "id": image.id,
                "device_id": device_id,
                "filename": original_name,
                "duplicate_name": bool(same_name),
                "parser_used": request.content_type
            }, status=status.HTTP_201_CREATED)
        except Exception as e:
            UploadLog.objects.create(
                device_id=device_id,
                upload_type='IMAGE',
                success=False,
                error_message=str(e),
                status_code=500,
                filename=uploaded_file.name if uploaded_file else None
            )
            log_event("ERROR", "UPLOAD", f"Image upload failed: {e}", device_id=device_id)
            return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


def record_health_events(diagnostic):
    """Store WARNING/ERROR findings of an incoming diagnostic as ServerEvents."""
    try:
        for issue in diag_utils.health_checks(diagnostic.raw_payload, diagnostic.received_at,
                                              diagnostic.device_timestamp):
            if issue["level"] in ("WARNING", "ERROR"):
                log_event(issue["level"], issue["category"], issue["message"],
                          device_id=diagnostic.device_id, diagnostic=diagnostic)
    except Exception:
        pass


# -------------------------------------------------
# Internal Linking Logic
# -------------------------------------------------

def draw_boxes_on_device_image(device_image, diagnostic):
    """
    Draws bounding boxes from the diagnostic onto the device image (Pillow only).
    """
    if device_image.boxes_drawn:
        return False
    if not device_image.image_file or not diagnostic.raw_payload:
        return False
    boxes = get_boxes(diagnostic.raw_payload)
    if not boxes:
        return False
    try:
        drawn = draw_boxes_on_file(device_image.image_file.path, boxes)
    except Exception as e:
        log_event("WARNING", "UPLOAD", f"Could not draw bounding boxes on image #{device_image.id}: {e}",
                  device_id=device_image.device_id, image=device_image)
        return False
    if not drawn:
        return False
    device_image.boxes_drawn = True
    fields = ['boxes_drawn']
    try:
        device_image.file_size = os.path.getsize(device_image.image_file.path)
        fields.append('file_size')
    except OSError:
        pass
    device_image.save(update_fields=fields)
    return True


# Device timestamps: diagnostics carry seconds (YYYYMMDDHHMMSS) but image
# filenames are often minute precision (YYYYMMDDHHMM) - so match within a window.
DEVICE_TS_WINDOW = timedelta(minutes=3)
# Last resort: match by server arrival time, but only if the device clocks don't disagree badly.
ARRIVAL_WINDOW = timedelta(seconds=60)
ARRIVAL_MAX_DEVICE_DRIFT = timedelta(minutes=10)


def _link(instance, diagnostic):
    instance.linked_diagnostic = diagnostic
    instance.save(update_fields=['linked_diagnostic'])
    if isinstance(instance, DeviceImage):
        draw_boxes_on_device_image(instance, diagnostic)


def _nearest_by_device_ts(qs, ts):
    candidates = qs.filter(device_timestamp__range=(ts - DEVICE_TS_WINDOW, ts + DEVICE_TS_WINDOW))
    return min(candidates, key=lambda d: abs((d.device_timestamp - ts).total_seconds()), default=None)


def _compatible(ts_a, ts_b):
    return ts_a is None or ts_b is None or abs(ts_a - ts_b) <= ARRIVAL_MAX_DEVICE_DRIFT


def link_to_diagnostic(instance):
    """
    Find the DeviceDiagnostic for an image / raw frame from the same device:
      1. exact device timestamp
      2. nearest device timestamp within +-3 min (minute-precision filenames)
      3. server arrival within +-60 s, if device timestamps don't contradict it
    If nothing matches yet, the diagnostic will pick it up when it arrives
    (perform_retroactive_linking).
    """
    same_device = DeviceDiagnostic.objects.filter(device_id=instance.device_id)
    ts = instance.device_timestamp
    if ts:
        diagnostic = same_device.filter(device_timestamp=ts).first() or _nearest_by_device_ts(same_device, ts)
        if diagnostic:
            _link(instance, diagnostic)
            return

    anchor_time = instance.uploaded_at or timezone.now()
    for diagnostic in same_device.filter(
        received_at__range=(anchor_time - ARRIVAL_WINDOW, anchor_time + ARRIVAL_WINDOW)
    ).order_by('received_at'):
        if _compatible(ts, diagnostic.device_timestamp):
            _link(instance, diagnostic)
            return


def perform_retroactive_linking(diagnostic):
    """
    When a diagnostic arrives, adopt orphaned media that belongs to it
    (same tiers as link_to_diagnostic, seen from the other side).
    """
    ts = diagnostic.device_timestamp
    for model in (RawFrameUpload, DeviceImage):
        orphans = model.objects.filter(device_id=diagnostic.device_id, linked_diagnostic__isnull=True)
        if ts:
            for item in orphans.filter(device_timestamp__range=(ts - DEVICE_TS_WINDOW, ts + DEVICE_TS_WINDOW)):
                # only adopt it if no other diagnostic is a closer match
                best = _nearest_by_device_ts(
                    DeviceDiagnostic.objects.filter(device_id=diagnostic.device_id), item.device_timestamp)
                if best is None or best.id == diagnostic.id:
                    _link(item, diagnostic)
        start, end = diagnostic.received_at - ARRIVAL_WINDOW, diagnostic.received_at + ARRIVAL_WINDOW
        for item in orphans.filter(linked_diagnostic__isnull=True, uploaded_at__range=(start, end)):
            if _compatible(item.device_timestamp, ts):
                _link(item, diagnostic)


# -------------------------------------------------
# Filtering / pagination helpers (shared by all list pages)
# -------------------------------------------------

PAGE_SIZES = (24, 50, 100, 200)


def _parse_date(value):
    try:
        return date.fromisoformat((value or '').strip())
    except ValueError:
        return None


def known_devices():
    ids = set(Device.objects.values_list('device_id', flat=True))
    ids |= set(DeviceDiagnostic.objects.values_list('device_id', flat=True).distinct())
    ids |= set(DeviceImage.objects.exclude(device_id__isnull=True).values_list('device_id', flat=True).distinct())
    return sorted(i for i in ids if i)


def apply_common_filters(qs, params, date_field, device_field='device_id'):
    """device (exact), q (contains), from/to (inclusive dates)."""
    f = {
        'device': (params.get('device') or '').strip(),
        'q': (params.get('q') or '').strip(),
        'from': (params.get('from') or '').strip(),
        'to': (params.get('to') or '').strip(),
    }
    if f['device']:
        qs = qs.filter(**{device_field: f['device']})
    if f['q']:
        qs = qs.filter(**{f'{device_field}__icontains': f['q']})
    d_from, d_to = _parse_date(f['from']), _parse_date(f['to'])
    if d_from:
        qs = qs.filter(**{f'{date_field}__date__gte': d_from})
    if d_to:
        qs = qs.filter(**{f'{date_field}__date__lte': d_to})
    return qs, f


def image_filters(qs, params):
    qs, f = apply_common_filters(qs, params, 'uploaded_at')
    f['linked'] = params.get('linked', '')
    f['dup'] = params.get('dup', '')
    f['boxes'] = params.get('boxes', '')
    if f['linked'] == 'yes':
        qs = qs.filter(linked_diagnostic__isnull=False)
    elif f['linked'] == 'no':
        qs = qs.filter(linked_diagnostic__isnull=True)
    if f['dup'] == 'name':
        qs = qs.filter(is_duplicate=True)
    elif f['dup'] == 'retx':
        qs = qs.filter(retransmit_count__gt=0)
    elif f['dup'] == 'any':
        qs = qs.filter(Q(is_duplicate=True) | Q(retransmit_count__gt=0))
    if f['boxes'] == '1':
        qs = qs.filter(boxes_drawn=True)
    return qs, f


def diagnostic_filters(qs, params):
    qs, f = apply_common_filters(qs, params, 'received_at')
    f['trigger'] = (params.get('trigger') or '').strip()
    f['reset'] = (params.get('reset') or '').strip()
    f['fw'] = (params.get('fw') or '').strip()
    if f['trigger']:
        qs = qs.filter(wake_trigger=f['trigger'])
    if f['reset']:
        qs = qs.filter(reset_cause=f['reset'])
    if f['fw']:
        qs = qs.filter(fw_version=f['fw'])
    return qs, f


def event_filters(qs, params):
    qs, f = apply_common_filters(qs, params, 'timestamp')
    f['level'] = params.get('level', '')
    f['category'] = params.get('category', '')
    if f['level'] == 'problems':
        qs = qs.filter(level__in=['WARNING', 'ERROR'])
    elif f['level']:
        qs = qs.filter(level=f['level'])
    if f['category']:
        qs = qs.filter(category=f['category'])
    return qs, f


def uploadlog_filters(qs, params):
    qs, f = apply_common_filters(qs, params, 'timestamp')
    f['type'] = params.get('type', '')
    f['result'] = params.get('result', '')
    if f['type']:
        qs = qs.filter(upload_type=f['type'])
    if f['result'] == 'ok':
        qs = qs.filter(success=True)
    elif f['result'] == 'fail':
        qs = qs.filter(success=False)
    return qs, f


def paginate(request, qs, default_size):
    try:
        size = int(request.GET.get('per_page', default_size))
    except ValueError:
        size = default_size
    if size not in PAGE_SIZES:
        size = default_size
    paginator = Paginator(qs, size)
    return paginator.get_page(request.GET.get('page')), size


# -------------------------------------------------
# View all uploads
# -------------------------------------------------

def view_uploads(request):
    """List all uploaded raw frames with pagination"""
    uploads, filters = apply_common_filters(RawFrameUpload.objects.all(), request.GET, 'uploaded_at')
    uploads = uploads.order_by('-uploaded_at')
    page_obj, per_page = paginate(request, uploads, 24)
    return render(request, 'view_uploads.html', {
        'page_obj': page_obj,
        'total_count': page_obj.paginator.count,
        'filters': filters,
        'devices': known_devices(),
        'per_page': per_page,
    })


# -------------------------------------------------
# Dashboard Views
# -------------------------------------------------

def dashboard_view(request):
    """Main dashboard with summary analytics"""
    recent_diagnostics = DeviceDiagnostic.objects.all().order_by('-received_at')[:10]
    recent_images = DeviceImage.objects.all().order_by('-uploaded_at')[:8]

    # Last 7 days chart data
    seven_days_ago = timezone.now() - timedelta(days=7)
    daily_intake = DeviceDiagnostic.objects.filter(received_at__gte=seven_days_ago) \
        .annotate(date=TruncDate('received_at')) \
        .values('date') \
        .annotate(count=Count('id')) \
        .order_by('date')
    daily_images = dict(
        DeviceImage.objects.filter(uploaded_at__gte=seven_days_ago)
        .annotate(date=TruncDate('uploaded_at')).values('date')
        .annotate(count=Count('id')).values_list('date', 'count')
    )

    chart_labels, chart_data, chart_images = [], [], []
    for entry in daily_intake:
        if entry['date']:
            chart_labels.append(entry['date'].strftime('%b %d'))
            chart_data.append(entry['count'])
            chart_images.append(daily_images.get(entry['date'], 0))

    day_ago = timezone.now() - timedelta(hours=24)
    context = {
        'device_count': Device.objects.count(),
        'diagnostic_count': DeviceDiagnostic.objects.count(),
        'image_count': DeviceImage.objects.count(),
        'raw_frame_count': RawFrameUpload.objects.count(),
        'recent_diagnostics': recent_diagnostics,
        'recent_images': recent_images,
        'recent_issues': ServerEvent.objects.filter(level__in=['WARNING', 'ERROR'])[:8],
        'issues_24h': ServerEvent.objects.filter(level__in=['WARNING', 'ERROR'], timestamp__gte=day_ago).count(),
        'failed_uploads_24h': UploadLog.objects.filter(success=False, timestamp__gte=day_ago).count(),
        'storage': storage_summary(),
        'activity_labels': json.dumps(chart_labels),
        'activity_data': json.dumps(chart_data),
        'activity_images': json.dumps(chart_images),
    }
    return render(request, 'dashboard.html', context)


def _expected_interval_minutes(diag):
    try:
        v = int(diag.cfg_wake_interval or 0)
    except (TypeError, ValueError):
        v = 0
    return v if v > 0 else None


def device_list_view(request):
    """List of unique devices and their last status"""
    from django.db.models import OuterRef, Subquery

    query = request.GET.get('q', '')

    # Subquery to get the latest diagnostic for each device
    latest_diag_ids = DeviceDiagnostic.objects.filter(
        device_id=OuterRef('device_id')
    ).order_by('-received_at').values('id')[:1]

    device_stats = DeviceDiagnostic.objects.filter(id__in=Subquery(latest_diag_ids))
    if query:
        device_stats = device_stats.filter(device_id__icontains=query)
    device_stats = list(device_stats.order_by('-received_at'))

    week_ago = timezone.now() - timedelta(days=7)
    issue_counts = dict(
        ServerEvent.objects.filter(level__in=['WARNING', 'ERROR'], timestamp__gte=week_ago)
        .values('device_id').annotate(n=Count('id')).values_list('device_id', 'n')
    )
    image_counts = dict(DeviceImage.objects.values('device_id').annotate(n=Count('id')).values_list('device_id', 'n'))

    now = timezone.now()
    for device in device_stats:
        interval = _expected_interval_minutes(device)
        # Online = seen within 3 wake intervals (min 30 min)
        window = max(30, 3 * interval) if interval else 30
        age_min = (now - device.received_at).total_seconds() / 60 if device.received_at else None
        device.is_online = age_min is not None and age_min <= window
        device.is_overdue = age_min is not None and interval and age_min > 3 * interval
        device.age_minutes = int(age_min) if age_min is not None else None
        device.issue_count = issue_counts.get(device.device_id, 0)
        device.image_count = image_counts.get(device.device_id, 0)

    return render(request, 'device_list.html', {'devices': device_stats, 'query': query})


def device_detail_view(request, device_id):
    """Detailed view for a specific device (charts + images)"""
    diagnostics = DeviceDiagnostic.objects.filter(device_id=device_id).order_by('-received_at')
    images = DeviceImage.objects.filter(device_id=device_id).order_by('-uploaded_at')[:20]
    latest = diagnostics.first()

    # Dynamic chart: every numeric field found in the payloads becomes selectable
    try:
        n_points = max(10, min(500, int(request.GET.get('points', 100))))
    except ValueError:
        n_points = 100
    recent = list(diagnostics.only('id', 'received_at', 'device_timestamp', 'raw_payload')[:n_points])[::-1]
    times, series, ids = [], {}, []
    for i, d in enumerate(recent):
        t = d.device_timestamp or d.received_at
        times.append(t.isoformat() if t else None)
        ids.append(d.id)
        for path, val in diag_utils.numeric_series_point(d.raw_payload).items():
            series.setdefault(path, [None] * len(recent))[i] = val
    metric_labels = {p: diag_utils.metric_label(p) for p in series}
    chart = {
        'times': times, 'ids': ids, 'series': series,
        'labels': dict(sorted(metric_labels.items(), key=lambda kv: kv[1].lower())),
        'default': [p for p in ('MSPM0.soc', 'MSPM0.vbat', 'MSPM0.btmp') if p in series],
    }

    latest_sections = diag_utils.build_sections(latest.raw_payload) if latest else []
    latest_issues = diag_utils.health_checks(latest.raw_payload, latest.received_at, latest.device_timestamp) if latest else []
    interval = _expected_interval_minutes(latest) if latest else None
    age_min = (timezone.now() - latest.received_at).total_seconds() / 60 if latest else None

    return render(request, 'device_detail.html', {
        'device_id': device_id,
        'diagnostics': diagnostics[:50],
        'diagnostic_total': diagnostics.count(),
        'image_total': DeviceImage.objects.filter(device_id=device_id).count(),
        'images': images,
        'chart_json': chart,
        'n_points': n_points,
        'latest': latest,
        'latest_sections': latest_sections,
        'latest_issues': latest_issues,
        'events': ServerEvent.objects.filter(device_id=device_id)[:15],
        'is_overdue': bool(interval and age_min and age_min > 3 * interval),
        'age_minutes': int(age_min) if age_min is not None else None,
    })


def diagnostic_list_view(request):
    """Paginated list of all diagnostics with filters"""
    diags, filters = diagnostic_filters(DeviceDiagnostic.objects.all(), request.GET)
    diags = diags.annotate(image_count=Count('images')).order_by('-received_at')
    page_obj, per_page = paginate(request, diags, 50)
    base = DeviceDiagnostic.objects
    return render(request, 'diagnostic_list.html', {
        'page_obj': page_obj,
        'query': filters['q'],
        'filters': filters,
        'per_page': per_page,
        'devices': known_devices(),
        'triggers': sorted(t for t in base.values_list('wake_trigger', flat=True).distinct() if t),
        'resets': sorted(t for t in base.values_list('reset_cause', flat=True).distinct() if t),
        'fws': sorted(t for t in base.values_list('fw_version', flat=True).distinct() if t),
    })


SENSITIVE_PATHS_NOTE = "Passwords are hidden by default"


def diagnostic_detail_view(request, diag_id):
    """Full breakdown of a single diagnostic record - rendered dynamically from the payload"""
    diag = get_object_or_404(DeviceDiagnostic, id=diag_id)
    same_dev = DeviceDiagnostic.objects.filter(device_id=diag.device_id)
    prev_diag = same_dev.filter(received_at__lt=diag.received_at).order_by('-received_at').first()
    next_diag = same_dev.filter(received_at__gt=diag.received_at).order_by('received_at').first()
    payload = diag.raw_payload or {}
    raw_json = json.dumps(_mask_secrets(payload), indent=2)
    return render(request, 'diagnostic_detail.html', {
        'diag': diag,
        'sections': diag_utils.build_sections(payload),
        'issues': diag_utils.health_checks(payload, diag.received_at, diag.device_timestamp),
        'boxes': [dict(b, conf=b.get('%conf', b.get('conf'))) for b in get_boxes(payload)],
        'raw_json': raw_json,
        'prev_diag': prev_diag,
        'next_diag': next_diag,
        'events': diag.events.all()[:20],
    })


def _mask_secrets(obj):
    if isinstance(obj, dict):
        return {k: ('********' if diag_utils.is_secret(k) and v not in (None, '') else _mask_secrets(v))
                for k, v in obj.items()}
    if isinstance(obj, list):
        return [_mask_secrets(i) for i in obj]
    return obj


def image_gallery_view(request):
    """Full gallery of all uploaded images with filters"""
    images, filters = image_filters(DeviceImage.objects.select_related('linked_diagnostic'), request.GET)
    images = images.order_by('-uploaded_at')
    page_obj, per_page = paginate(request, images, 24)
    return render(request, 'image_gallery.html', {
        'page_obj': page_obj,
        'filters': filters,
        'per_page': per_page,
        'devices': known_devices(),
    })


# -------------------------------------------------
# Server logs (events + upload log)
# -------------------------------------------------

def server_logs_view(request):
    tab = request.GET.get('tab', 'events')
    if tab == 'uploads':
        qs, filters = uploadlog_filters(UploadLog.objects.all(), request.GET)
    else:
        tab = 'events'
        qs, filters = event_filters(ServerEvent.objects.all(), request.GET)
    page_obj, per_page = paginate(request, qs, 50)
    day_ago = timezone.now() - timedelta(hours=24)
    return render(request, 'server_logs.html', {
        'tab': tab,
        'page_obj': page_obj,
        'filters': filters,
        'per_page': per_page,
        'devices': known_devices(),
        'levels': ServerEvent.LEVELS,
        'categories': ServerEvent.CATEGORIES,
        'upload_types': UploadLog.UPLOAD_TYPES,
        'errors_24h': ServerEvent.objects.filter(level='ERROR', timestamp__gte=day_ago).count(),
        'warnings_24h': ServerEvent.objects.filter(level='WARNING', timestamp__gte=day_ago).count(),
        'failed_uploads_24h': UploadLog.objects.filter(success=False, timestamp__gte=day_ago).count(),
    })


def _stamp():
    return timezone.now().strftime('%Y%m%d_%H%M')


def server_logs_download(request):
    """CSV of the currently filtered log range (events or uploads)."""
    tab = request.GET.get('tab', 'events')
    response = HttpResponse(content_type='text/csv')
    writer = csv.writer(response)
    if tab == 'uploads':
        qs, _ = uploadlog_filters(UploadLog.objects.all(), request.GET)
        response['Content-Disposition'] = f'attachment; filename="upload_log_{_stamp()}.csv"'
        writer.writerow(['id', 'timestamp_utc', 'device_id', 'type', 'success', 'status_code', 'filename', 'error'])
        for r in qs.iterator():
            writer.writerow([r.id, r.timestamp.isoformat(), r.device_id, r.upload_type, r.success,
                             r.status_code, r.filename, r.error_message])
    else:
        qs, _ = event_filters(ServerEvent.objects.all(), request.GET)
        response['Content-Disposition'] = f'attachment; filename="server_events_{_stamp()}.csv"'
        writer.writerow(['id', 'timestamp_utc', 'level', 'category', 'device_id', 'message',
                         'repeat_count', 'diagnostic_id', 'image_id', 'details'])
        for e in qs.iterator():
            d = e.details if isinstance(e.details, dict) else {}
            writer.writerow([e.id, e.timestamp.isoformat(), e.level, e.category, e.device_id, e.message,
                             d.get('count', 1), e.diagnostic_id, e.image_id, json.dumps(e.details) if e.details else ''])
    return response


# -------------------------------------------------
# Storage & data management (exports + clearing)
# -------------------------------------------------

CLEAR_TARGETS = {
    'images': ('Images', 'uploaded_at'),
    'diagnostics': ('Diagnostics', 'received_at'),
    'raw_frames': ('Raw frames', 'uploaded_at'),
    'upload_logs': ('Upload log', 'timestamp'),
    'events': ('Server events', 'timestamp'),
}


def _clear_queryset(target, params):
    if target == 'images':
        return image_filters(DeviceImage.objects.all(), params)[0]
    if target == 'diagnostics':
        return diagnostic_filters(DeviceDiagnostic.objects.all(), params)[0]
    if target == 'raw_frames':
        return apply_common_filters(RawFrameUpload.objects.all(), params, 'uploaded_at')[0]
    if target == 'upload_logs':
        return apply_common_filters(UploadLog.objects.all(), params, 'timestamp')[0]
    if target == 'events':
        return apply_common_filters(ServerEvent.objects.all(), params, 'timestamp')[0]
    raise Http404


def data_management_view(request):
    preview = None
    form = {'target': 'images', 'device': '', 'from': '', 'to': '', 'with_media': ''}
    if request.method == 'POST':
        if not (request.user.is_authenticated and request.user.is_staff):
            messages.error(request, "Log in as a staff user (System Admin) to clear data.")
            return redirect(f"{reverse('admin:login')}?next={request.path}")
        form.update({k: request.POST.get(k, '') for k in form})
        target = form['target']
        if target not in CLEAR_TARGETS:
            raise Http404
        qs = _clear_queryset(target, request.POST)
        count = qs.count()
        if request.POST.get('action') == 'delete':
            if request.POST.get('confirm', '').strip().upper() != 'DELETE':
                messages.error(request, "Type DELETE to confirm.")
            elif request.POST.get('expected') != str(count):
                messages.error(request, "The selection changed since the preview - check the new count and confirm again.")
            else:
                deleted = _perform_clear(target, qs, with_media=bool(form['with_media']))
                log_event("WARNING", "ADMIN",
                          f"{request.user.username} cleared {deleted} {CLEAR_TARGETS[target][0].lower()} "
                          f"(device={form['device'] or 'all'}, from={form['from'] or '-'}, to={form['to'] or '-'})",
                          dedupe_hours=0)
                messages.success(request, f"Deleted {deleted} {CLEAR_TARGETS[target][0].lower()}.")
                return redirect('data_management')
        preview = {'count': count, 'label': CLEAR_TARGETS[target][0]}
        if target == 'images':
            preview['bytes'] = qs.aggregate(s=Sum('file_size'))['s'] or 0
        if target == 'diagnostics' and form['with_media']:
            preview['media'] = DeviceImage.objects.filter(linked_diagnostic__in=qs).count()

    return render(request, 'data_management.html', {
        'storage': storage_summary(),
        'devices': known_devices(),
        'targets': [(k, v[0]) for k, v in CLEAR_TARGETS.items()],
        'form': form,
        'preview': preview,
        'can_clear': request.user.is_authenticated and request.user.is_staff,
    })


def _perform_clear(target, qs, with_media=False):
    n = 0
    if target == 'images':
        for img in qs.iterator():
            delete_image(img)
            n += 1
    elif target == 'raw_frames':
        for fr in qs.iterator():
            if fr.raw_file:
                try:
                    fr.raw_file.delete(save=False)
                except Exception:
                    pass
            fr.delete()
            n += 1
    elif target == 'diagnostics':
        if with_media:
            for img in DeviceImage.objects.filter(linked_diagnostic__in=qs):
                delete_image(img)
            for fr in RawFrameUpload.objects.filter(linked_diagnostic__in=qs):
                if fr.raw_file:
                    try:
                        fr.raw_file.delete(save=False)
                    except Exception:
                        pass
                fr.delete()
        n = qs.count()
        qs.delete()
    else:
        n = qs.count()
        qs.delete()
    return n


def _zip_response(build, filename):
    """Build a zip into a temp file (not RAM) and stream it back."""
    tmp = tempfile.TemporaryFile()
    with zipfile.ZipFile(tmp, 'w', compression=zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
        build(zf)
    tmp.seek(0)
    return FileResponse(tmp, as_attachment=True, filename=filename, content_type='application/zip')


def export_images_zip(request):
    qs, f = image_filters(DeviceImage.objects.all(), request.GET)
    qs = qs.order_by('uploaded_at')

    def build(zf):
        manifest = io.StringIO()
        w = csv.writer(manifest)
        w.writerow(['id', 'device_id', 'original_filename', 'zip_path', 'captured_utc', 'received_utc',
                    'width', 'height', 'bytes', 'linked_diagnostic_id', 'boxes_drawn',
                    'duplicate_name_of', 'retransmit_count'])
        for img in qs.iterator():
            if not img.image_file:
                continue
            try:
                path = img.image_file.path
            except Exception:
                continue
            if not os.path.exists(path):
                continue
            ts = (img.device_timestamp or img.uploaded_at).strftime('%Y%m%d_%H%M%S')
            arc = f"{img.device_id or 'unknown'}/{ts}_{img.id}_{img.display_name}"
            zf.write(path, arc, compress_type=zipfile.ZIP_STORED)  # JPEGs don't compress
            w.writerow([img.id, img.device_id, img.original_filename, arc,
                        img.device_timestamp.isoformat() if img.device_timestamp else '',
                        img.uploaded_at.isoformat(), img.width, img.height, img.file_size,
                        img.linked_diagnostic_id or '', img.boxes_drawn,
                        img.duplicate_of_id or '', img.retransmit_count])
        zf.writestr('manifest.csv', manifest.getvalue())

    tag = f"_{f['device']}" if f['device'] else ''
    return _zip_response(build, f"images{tag}_{_stamp()}.zip")


def _diagnostics_csv(qs, out):
    """Write a CSV with one column per payload field (union of all fields seen)."""
    rows, columns = [], []
    seen = set()
    for d in qs.iterator():
        flat = diag_utils.flatten_payload(_mask_secrets(d.raw_payload or {}))
        rows.append((d, flat))
        for k in flat:
            if k not in seen:
                seen.add(k)
                columns.append(k)
    w = csv.writer(out)
    w.writerow(['id', 'device_id', 'received_utc', 'device_timestamp_utc', 'linked_images'] + columns)
    for d, flat in rows:
        w.writerow([d.id, d.device_id, d.received_at.isoformat(),
                    d.device_timestamp.isoformat() if d.device_timestamp else '',
                    ' '.join(str(i) for i in d.images.values_list('id', flat=True))]
                   + [flat.get(c, '') for c in columns])


def export_diagnostics_zip(request):
    qs, f = diagnostic_filters(DeviceDiagnostic.objects.all(), request.GET)
    qs = qs.order_by('received_at')

    def build(zf):
        out = io.StringIO()
        _diagnostics_csv(qs, out)
        zf.writestr('diagnostics.csv', out.getvalue())
        for d in qs.iterator():
            ts = (d.device_timestamp or d.received_at).strftime('%Y%m%d_%H%M%S')
            zf.writestr(f"{d.device_id}/{ts}_diag_{d.id}.json",
                        json.dumps(_mask_secrets(d.raw_payload or {}), indent=2))

    tag = f"_{f['device']}" if f['device'] else ''
    return _zip_response(build, f"diagnostics{tag}_{_stamp()}.zip")


def export_diagnostics_csv(request):
    qs, f = diagnostic_filters(DeviceDiagnostic.objects.all(), request.GET)
    response = HttpResponse(content_type='text/csv')
    tag = f"_{f['device']}" if f['device'] else ''
    response['Content-Disposition'] = f'attachment; filename="diagnostics{tag}_{_stamp()}.csv"'
    _diagnostics_csv(qs.order_by('received_at'), response)
    return response


def relink_image_view(request, img_id):
    """Manually retry linking an orphan image to a diagnostic (and drawing boxes)."""
    img = get_object_or_404(DeviceImage, id=img_id)
    if request.method == 'POST':
        link_to_diagnostic(img)
        img.refresh_from_db()
        if img.linked_diagnostic_id:
            messages.success(request, f"Image #{img.id} linked to diagnostic #{img.linked_diagnostic_id}.")
        else:
            messages.warning(request, f"No matching diagnostic found for image #{img.id} yet.")
    return redirect(request.POST.get('next') or 'image_gallery')


# -------------------------------------------------
# View individual upload details
# -------------------------------------------------

def view_upload_detail(request, upload_id):
    """View details and content of a specific upload"""
    upload = get_object_or_404(RawFrameUpload, id=upload_id)
    
    content = None
    error = None
    
    try:
        # Read the file content
        raw_content = upload.raw_file.read()
        
        # Try to decode as UTF-8 text
        if isinstance(raw_content, bytes):
            try:
                content = raw_content.decode('utf-8')
            except UnicodeDecodeError:
                # If not UTF-8, show as hex dump
                content = raw_content.hex()
                error = "Binary content (showing hex representation)"
    except Exception as e:
        error = f"Error reading file: {str(e)}"
    
    return render(request, 'upload_detail.html', {
        'upload': upload,
        'content': content,
        'error': error,
        'file_size': upload.raw_file.size if upload.raw_file else 0,
        'linked_diagnostic': upload.linked_diagnostic
    })



# -------------------------------------------------
# Download raw file
# -------------------------------------------------

def download_upload(request, upload_id):
    """Download the raw file"""
    upload = get_object_or_404(RawFrameUpload, id=upload_id)
    
    response = HttpResponse(
        upload.raw_file.read(),
        content_type='application/octet-stream'
    )
    # Use original filename from the file field
    original_filename = os.path.basename(upload.raw_file.name)
    response['Content-Disposition'] = f'attachment; filename="{upload.device_id}_{original_filename}"'
    
    return response


def delete_upload(request, upload_id):
    """Delete a specific upload and its file from disk"""
    upload = get_object_or_404(RawFrameUpload, id=upload_id)
    
    try:
        # Delete the file from disk using Django's storage API
        if upload.raw_file:
            upload.raw_file.delete(save=False)

        # Delete the DB record
        upload.delete()

        messages.success(request, f"Upload #{upload_id} deleted successfully.")
    except Exception as e:
        messages.error(request, f"Error deleting upload #{upload_id}: {str(e)}")

    # Redirect back to the uploads list
    return redirect('view_uploads')
def device_configure_view(request, device_id):
    """View to queue a configuration command for a device"""
    if request.method == 'POST':
        payload = {
            "wake_interval_minutes": int(request.POST.get("wake_interval_minutes", 10)),
            "vreg_mV": int(request.POST.get("vreg_mV", 4200)),
            "ichg_mA": int(request.POST.get("ichg_mA", 50)),
            "iindpm_mA": int(request.POST.get("iindpm_mA", 1500)),
            "vindpm_mV": int(request.POST.get("vindpm_mV", 4500)),
            "vsysmin_mV": int(request.POST.get("vsysmin_mV", 3500)),
            "iprechg_mA": int(request.POST.get("iprechg_mA", 50)),
            "iterm_mA": int(request.POST.get("iterm_mA", 50)),
        }
        
        DeviceCommand.objects.create(
            device_id=device_id,
            command_type='CONFIG',
            payload=payload,
            status='PENDING'
        )
        messages.success(request, f"Configuration command queued for {device_id}.")
        return redirect('device_detail', device_id=device_id)

    # Get the latest config or defaults
    latest_cmd = DeviceCommand.objects.filter(device_id=device_id, command_type='CONFIG').order_by('-created_at').first()
    latest_diag = DeviceDiagnostic.objects.filter(device_id=device_id).order_by('-received_at').first()
    
    # Pre-fill with what the device ACTUALLY reports, then the last command, then safe defaults.
    # (Never fall back to 4200 mV blindly - this hardware reports vreg 3600 mV.)
    cmd = latest_cmd.payload if latest_cmd else {}
    field_map = [
        ('wake_interval_minutes', 'cfg_wake_interval', 10),
        ('vreg_mV', 'cfg_vreg', 3600),
        ('ichg_mA', 'cfg_ichg', 500),
        ('iindpm_mA', 'cfg_iindpm', 1500),
        ('vindpm_mV', 'cfg_vindpm', 4500),
        ('vsysmin_mV', 'cfg_vsysmin', 3500),
        ('iprechg_mA', 'cfg_iprechg', 50),
        ('iterm_mA', 'cfg_iterm', 50),
    ]
    values = {}
    for key, diag_field, default in field_map:
        reported = getattr(latest_diag, diag_field, None) if latest_diag else None
        values[key] = reported if reported is not None else cmd.get(key, default)

    context = {
        'device_id': device_id,
        'config': values,
        'last_command': latest_cmd,
        'current': latest_diag
    }
    return render(request, 'device_configure.html', context)


def delete_diagnostic_cascade_view(request, diag_id):
    """Delete a diagnostic and all its related media (images/frames)"""
    diag = get_object_or_404(DeviceDiagnostic, id=diag_id)
    device_id = diag.device_id
    
    # Delete related images and their files
    for img in diag.images.all():
        if img.image_file:
            img.image_file.delete(save=False)
        img.delete()
        
    # Delete related raw frames and their files
    for frame in diag.raw_frames.all():
        if frame.raw_file:
            frame.raw_file.delete(save=False)
        frame.delete()
        
    # Delete the diagnostic itself
    diag.delete()
    
    messages.success(request, f"Diagnostic #{diag_id} and all related media deleted.")
    return redirect('diagnostic_list')


def delete_image_cascade_view(request, img_id):
    """Delete an image and its linked diagnostic (if it exists)"""
    img = get_object_or_404(DeviceImage, id=img_id)
    device_id = img.device_id
    diag = img.linked_diagnostic
    
    # Delete image file
    if img.image_file:
        img.image_file.delete(save=False)
    img.delete()
    
    # If there's a linked diagnostic, delete it too (and other media linked to it)
    if diag:
        # Re-use the cascade logic
        for other_img in diag.images.all():
            if other_img.image_file:
                other_img.image_file.delete(save=False)
            other_img.delete()
            
        for frame in diag.raw_frames.all():
            if frame.raw_file:
                frame.raw_file.delete(save=False)
            frame.delete()
            
        diag.delete()
        messages.success(request, f"Image #{img_id} and its associated diagnostic session deleted.")
    else:
        messages.success(request, f"Image #{img_id} deleted.")
        
    return redirect('device_detail', device_id=device_id)

def delete_image_view(request, img_id):
    """Simple delete for an image (no cascade) and redirect to gallery"""
    img = get_object_or_404(DeviceImage, id=img_id)
    
    # Delete image file
    if img.image_file:
        img.image_file.delete(save=False)
    img.delete()
    
    messages.success(request, f"Image #{img_id} deleted.")
    return redirect('image_gallery')


def download_image_view(request, img_id):
    """Download a single image file"""
    img = get_object_or_404(DeviceImage, id=img_id)
    
    response = HttpResponse(
        img.image_file.read(),
        content_type='image/jpeg' # Adjust if needed, but usually jpeg/png
    )
    # Use original filename from the file field
    original_filename = os.path.basename(img.image_file.name)
    response['Content-Disposition'] = f'attachment; filename="{img.device_id}_{original_filename}"'
    
    return response


def download_diagnostic_json_view(request, diag_id):
    """Download the full raw JSON payload of a diagnostic record for debugging"""
    diag = get_object_or_404(DeviceDiagnostic, id=diag_id)
    
    # Prettify the JSON for easier reading
    # Passwords (Wi-Fi / AP) are masked - the dashboard has no login.
    json_content = json.dumps(_mask_secrets(diag.raw_payload), indent=4)
    
    response = HttpResponse(
        json_content,
        content_type='application/json'
    )
    
    # Format a timestamp for the filename
    ts = diag.device_timestamp or diag.received_at
    ts_str = ts.strftime('%Y%m%d_%H%M') if ts else 'unknown_time'
    
    filename = f"{diag.device_id}_{ts_str}_diag_{diag_id}_debug.json"
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    
    return response


def download_device_diagnostics_view(request, device_id):
    """Export all diagnostics for a device as a CSV file (every payload field as a column)"""
    diagnostics = DeviceDiagnostic.objects.filter(device_id=device_id).order_by('received_at')
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = f'attachment; filename="{device_id}_diagnostics.csv"'
    _diagnostics_csv(diagnostics, response)
    return response
