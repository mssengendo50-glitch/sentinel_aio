import hashlib
import os

from django.db import migrations


def backfill(apps, schema_editor):
    DeviceDiagnostic = apps.get_model('sentinel_aio_server', 'DeviceDiagnostic')
    DeviceImage = apps.get_model('sentinel_aio_server', 'DeviceImage')

    for d in DeviceDiagnostic.objects.all().iterator():
        stm = (d.raw_payload or {}).get('STM') or {} if isinstance(d.raw_payload, dict) else {}
        changed = []
        for field, key, n in (('fw_version', 'fw', 32), ('reset_cause', 'reset_cause', 32),
                              ('connectivity', 'connectivity', 20)):
            if getattr(d, field) is None and stm.get(key) is not None:
                setattr(d, field, str(stm.get(key))[:n])
                changed.append(field)
        if changed:
            d.save(update_fields=changed)

    for img in DeviceImage.objects.all().iterator():
        changed = []
        if not img.original_filename and img.image_file:
            img.original_filename = os.path.basename(img.image_file.name)
            changed.append('original_filename')
        try:
            path = img.image_file.path
        except Exception:
            path = None
        if path and os.path.exists(path):
            if img.file_size is None:
                img.file_size = os.path.getsize(path)
                changed.append('file_size')
            if not img.sha256:
                h = hashlib.sha256()
                with open(path, 'rb') as f:
                    for chunk in iter(lambda: f.read(65536), b''):
                        h.update(chunk)
                img.sha256 = h.hexdigest()
                changed.append('sha256')
        if changed:
            img.save(update_fields=changed)


class Migration(migrations.Migration):

    dependencies = [
        ('sentinel_aio_server', '0015_storage_dupes_events'),
    ]

    operations = [
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
