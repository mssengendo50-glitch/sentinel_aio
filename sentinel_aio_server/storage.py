"""
Storage accounting + server event logging.

PythonAnywhere free accounts have ONE quota (512 MB) shared by code, the
virtualenv, the SQLite database and uploaded media. If images fill it, the
database can no longer be written and diagnostics start failing too.

So media (images + raw frames) gets its own budget, MEDIA_STORAGE_LIMIT_MB.
When the budget is reached, new images are either rejected (default) or the
oldest images are pruned - diagnostics always keep being accepted.
"""
import os
from datetime import timedelta

from django.conf import settings
from django.db.models import Sum
from django.utils import timezone

MB = 1024 * 1024


def media_limit_bytes():
    return int(getattr(settings, "MEDIA_STORAGE_LIMIT_MB", 250)) * MB


def overflow_policy():
    return getattr(settings, "MEDIA_OVERFLOW_POLICY", "reject")  # or "prune_oldest"


def dir_size(path):
    total, count = 0, 0
    if not os.path.isdir(path):
        return 0, 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
                count += 1
            except OSError:
                pass
    return total, count


def db_size():
    name = settings.DATABASES["default"].get("NAME")
    total = 0
    for suffix in ("", "-wal", "-journal", "-shm"):
        try:
            total += os.path.getsize(f"{name}{suffix}")
        except (OSError, TypeError):
            pass
    return total


def media_used_bytes_fast():
    """Fast estimate from the DB (used on every upload)."""
    from .models import DeviceImage, RawFrameUpload
    imgs = DeviceImage.objects.aggregate(s=Sum("file_size"))["s"] or 0
    # raw frames have no size column; they are rare/small - walk their folder
    raw, _ = dir_size(os.path.join(settings.MEDIA_ROOT, "raw_frames"))
    return imgs + raw


def storage_summary():
    """Accurate numbers for the Storage page (walks the media folder)."""
    from .models import DeviceDiagnostic, DeviceImage, RawFrameUpload, UploadLog, ServerEvent
    media_root = settings.MEDIA_ROOT
    img_bytes, img_files = dir_size(os.path.join(media_root, "images"))
    raw_bytes, raw_files = dir_size(os.path.join(media_root, "raw_frames"))
    all_media, _ = dir_size(media_root)
    other_media = max(0, all_media - img_bytes - raw_bytes)
    limit = media_limit_bytes()
    media_used = img_bytes + raw_bytes
    database = db_size()
    quota = int(getattr(settings, "ACCOUNT_QUOTA_MB", 512)) * MB
    return {
        "images_bytes": img_bytes,
        "images_files": img_files,
        "images_records": DeviceImage.objects.count(),
        "raw_bytes": raw_bytes,
        "raw_files": raw_files,
        "raw_records": RawFrameUpload.objects.count(),
        "other_media_bytes": other_media,
        "media_used": media_used,
        "media_limit": limit,
        "media_pct": min(100, round(100 * media_used / limit, 1)) if limit else 0,
        "db_bytes": database,
        "diag_records": DeviceDiagnostic.objects.count(),
        "uploadlog_records": UploadLog.objects.count(),
        "event_records": ServerEvent.objects.count(),
        "quota_bytes": quota,
        "app_total": media_used + other_media + database,
        "policy": overflow_policy(),
        "duplicate_images": DeviceImage.objects.filter(is_duplicate=True).count(),
        "retransmitted_images": DeviceImage.objects.filter(retransmit_count__gt=0).count(),
    }


def delete_image(img):
    if img.image_file:
        try:
            img.image_file.delete(save=False)
        except Exception:
            pass
    img.delete()


def ensure_media_room(incoming_bytes, device_id=None):
    """
    Returns (ok, used_bytes, limit_bytes). Applies the overflow policy.
    """
    from .models import DeviceImage
    limit = media_limit_bytes()
    used = media_used_bytes_fast()
    if used + incoming_bytes <= limit:
        return True, used, limit

    if overflow_policy() == "prune_oldest":
        pruned, freed = 0, 0
        for img in DeviceImage.objects.order_by("uploaded_at").iterator():
            if used - freed + incoming_bytes <= limit:
                break
            freed += img.file_size or 0
            delete_image(img)
            pruned += 1
        if pruned:
            log_event("WARNING", "STORAGE",
                      f"Media budget full - pruned {pruned} oldest image(s) ({freed // 1024} KB)",
                      device_id=device_id, dedupe_hours=0)
        used = media_used_bytes_fast()
        return used + incoming_bytes <= limit, used, limit

    return False, used, limit


def log_event(level, category, message, device_id=None, details=None,
              diagnostic=None, image=None, dedupe_hours=6):
    """
    Create a ServerEvent. Identical messages for the same device within
    `dedupe_hours` are folded into the existing event (count + last_seen)
    so a recurring condition doesn't flood the log.
    Never raises - logging must not break ingestion.
    """
    from .models import ServerEvent
    try:
        if dedupe_hours:
            since = timezone.now() - timedelta(hours=dedupe_hours)
            existing = ServerEvent.objects.filter(
                device_id=device_id, level=level, category=category,
                message=message, timestamp__gte=since,
            ).first()
            if existing:
                d = existing.details if isinstance(existing.details, dict) else {}
                d["count"] = int(d.get("count", 1)) + 1
                d["last_seen"] = timezone.now().isoformat()
                if diagnostic is not None:
                    d["last_diagnostic_id"] = diagnostic.id
                existing.details = d
                existing.save(update_fields=["details"])
                return existing
        return ServerEvent.objects.create(
            level=level, category=category, message=message[:500],
            device_id=device_id, details=details, diagnostic=diagnostic, image=image,
        )
    except Exception:
        return None
