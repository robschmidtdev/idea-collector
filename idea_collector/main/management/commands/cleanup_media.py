from django.core.management.base import BaseCommand

from main.media_cleanup import cleanup_orphaned_media


class Command(BaseCommand):
    help = (
        "Delete media files that are no longer referenced by any item "
        "(e.g. images removed from CKEditor texts)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--grace-hours",
            type=float,
            default=24.0,
            help="Keep files newer than this many hours (default: 24).",
        )

    def handle(self, *args, **options):
        deleted, kept, freed_bytes = cleanup_orphaned_media(
            grace_seconds=int(options["grace_hours"] * 3600)
        )
        for relative in deleted:
            self.stdout.write(f"deleted: {relative}")
        self.stdout.write(self.style.SUCCESS(
            f"Removed {len(deleted)} unreferenced file(s), "
            f"kept {kept}, freed {freed_bytes / 1024:.1f} KB."
        ))
