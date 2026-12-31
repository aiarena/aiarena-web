from datetime import timedelta

from django.core.management import BaseCommand
from django.template.defaultfilters import filesizeformat
from django.utils import timezone

from storages.backends.s3boto3 import S3Boto3Storage

from aiarena.core.models import MatchParticipation, Result


PROGRESS_INTERVAL = 100_000  # how many files to check between progress messages


class Command(BaseCommand):
    help = (
        "Report replays, arena client logs and match logs in storage that no database row refers to. "
        "Read-only: nothing is deleted."
    )

    _DEFAULT_MIN_AGE_MINUTES = 60

    # label, model, field, and the directory the field uploads to
    _FILE_KINDS = (
        ("Replay files", Result, "replay_file", "replays"),
        ("Arena client logs", Result, "arenaclient_log", "arenaclient-logs"),
        ("Match logs", MatchParticipation, "match_log", "match-logs"),
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--min-age-minutes",
            type=int,
            default=self._DEFAULT_MIN_AGE_MINUTES,
            help="Skip files newer than this, so an in-flight upload whose DB update hasn't committed yet isn't "
            f"reported. Default is {self._DEFAULT_MIN_AGE_MINUTES}.",
        )
        parser.add_argument("--verbose", action="store_true", help="Output the name of each orphaned file.")

    def handle(self, *args, **options):
        cutoff = timezone.now() - timedelta(minutes=options["min_age_minutes"])
        total_count = total_size = 0
        for label, model, field_name, directory in self._FILE_KINDS:
            count, size = self._report(label, model, field_name, directory, cutoff, options["verbose"])
            total_count += count
            total_size += size
        self.stdout.write(f"Total orphaned: {total_count} files, {filesizeformat(total_size)}")

    def _report(self, label, model, field_name, directory, cutoff, verbose):
        self.stdout.write(f"Checking {label.lower()}...")
        self.stdout.flush()

        # Names are read before listing storage. A file uploaded in between is newer than the cutoff, so it's skipped.
        names = model.objects.exclude(**{field_name: ""}).exclude(**{f"{field_name}__isnull": True})
        referenced = set(names.values_list(field_name, flat=True).iterator())

        storage = model._meta.get_field(field_name).storage
        file_count = file_size = orphan_count = orphan_size = 0
        for name, size, modified in self._list_files(storage, directory):
            file_count += 1
            file_size += size
            if name not in referenced and modified <= cutoff:
                orphan_count += 1
                orphan_size += size
                if verbose:
                    self.stdout.write(f"Orphaned: {name}")
            if file_count % PROGRESS_INTERVAL == 0:
                self.stdout.write(f"  Checked {file_count} files...")
                self.stdout.flush()

        self.stdout.write(f"  In storage:              {file_count} files, {filesizeformat(file_size)}")
        self.stdout.write(f"  Referenced by database:  {len(referenced)}")
        self.stdout.write(f"  Orphaned:                {orphan_count} files, {filesizeformat(orphan_size)}")
        return orphan_count, orphan_size

    def _list_files(self, storage, directory):
        """Yields the name (as stored in the database), size and modified time of each file in a directory."""
        if isinstance(storage, S3Boto3Storage):
            # A listing already includes size and modified time. Asking the storage for them would be a request per file.
            location = f"{storage.location.strip('/')}/" if storage.location.strip("/") else ""
            for obj in storage.bucket.objects.filter(Prefix=f"{location}{directory}/"):
                if not obj.key.endswith("/"):  # folder placeholders, as created by the AWS console
                    yield obj.key.removeprefix(location), obj.size, obj.last_modified
            return

        try:
            _, filenames = storage.listdir(directory)
        except FileNotFoundError:  # filesystem storage that has never had a file of this kind
            return
        for filename in filenames:
            name = f"{directory}/{filename}"
            yield name, storage.size(name), storage.get_modified_time(name)
