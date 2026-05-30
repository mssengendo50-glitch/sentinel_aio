from django.core.management.base import BaseCommand
from django.utils import timezone
from datetime import timedelta
from sentinel_aio_server.models import DeviceImage, RawFrameUpload, UploadLog

class Command(BaseCommand):
    help = 'Safely mass deletes uploaded images and raw frames, including their physical files on disk.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--days',
            type=int,
            help='Delete records older than this many days. If not provided, deletes ALL records.',
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Only count the records that would be deleted, without actually deleting anything.',
        )
        parser.add_argument(
            '--no-input',
            action='store_true',
            help='Do not prompt for confirmation before deleting.',
        )

    def handle(self, *args, **options):
        days = options['days']
        dry_run = options['dry_run']
        no_input = options['no_input']

        # Determine cutoff
        if days is not None:
            cutoff = timezone.now() - timedelta(days=days)
            images_qs = DeviceImage.objects.filter(uploaded_at__lt=cutoff)
            frames_qs = RawFrameUpload.objects.filter(uploaded_at__lt=cutoff)
            logs_qs = UploadLog.objects.filter(timestamp__lt=cutoff)
            time_desc = f"older than {days} days (before {cutoff.isoformat()})"
        else:
            images_qs = DeviceImage.objects.all()
            frames_qs = RawFrameUpload.objects.all()
            logs_qs = UploadLog.objects.all()
            time_desc = "ALL"

        image_count = images_qs.count()
        frame_count = frames_qs.count()
        log_count = logs_qs.count()

        if image_count == 0 and frame_count == 0 and log_count == 0:
            self.stdout.write(self.style.SUCCESS("No images, raw frames, or upload logs to delete."))
            return

        self.stdout.write(self.style.WARNING(f"Found the following records {time_desc} to delete:"))
        self.stdout.write(f"  - DeviceImage: {image_count} records")
        self.stdout.write(f"  - RawFrameUpload: {frame_count} records")
        self.stdout.write(f"  - UploadLog: {log_count} records")

        if dry_run:
            self.stdout.write(self.style.SUCCESS("Dry run complete. No records or files were deleted."))
            return

        # Prompt for confirmation if not --no-input
        if not no_input:
            confirm = input("Are you absolutely sure you want to delete these records and their files? (y/N): ")
            if confirm.lower() != 'y':
                self.stdout.write(self.style.ERROR("Operation cancelled."))
                return

        # Start deleting DeviceImages and their files
        self.stdout.write("Deleting DeviceImage files and records...")
        deleted_images = 0
        for img in images_qs:
            if img.image_file:
                try:
                    img.image_file.delete(save=False)
                except Exception as e:
                    self.stdout.write(self.style.ERROR(f"Failed to delete file on disk for image ID {img.id}: {e}"))
            img.delete()
            deleted_images += 1

        # Start deleting RawFrameUploads and their files
        self.stdout.write("Deleting RawFrameUpload files and records...")
        deleted_frames = 0
        for frame in frames_qs:
            if frame.raw_file:
                try:
                    frame.raw_file.delete(save=False)
                except Exception as e:
                    self.stdout.write(self.style.ERROR(f"Failed to delete file on disk for frame ID {frame.id}: {e}"))
            frame.delete()
            deleted_frames += 1

        # Start deleting UploadLogs
        self.stdout.write("Deleting UploadLog records...")
        deleted_logs = logs_qs.delete()[0]

        self.stdout.write(self.style.SUCCESS(
            f"Successfully deleted {deleted_images} images, {deleted_frames} raw frames, and {deleted_logs} upload logs (both DB records and files on disk)."
        ))
