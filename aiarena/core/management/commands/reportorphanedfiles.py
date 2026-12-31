import json
import re
import time
from collections import Counter

from django.apps import apps
from django.core.management import BaseCommand, CommandError
from django.db import connection
from django.db.models import FileField
from django.template.defaultfilters import filesizeformat

from avatar.models import Avatar
from sorl.thumbnail import default as sorl
from sorl.thumbnail.models import KVStore
from storages.backends.s3boto3 import S3Boto3Storage
from storages.utils import clean_name


PROGRESS_INTERVAL = 100_000  # how many files to list between progress messages
AVATAR_THUMBNAIL = re.compile(r"(?P<directory>.+)/resized/.+/(?P<stem>[^/]+)\.[^./]+")


def get_open_work():
    """Identifies every transaction and advisory lock that other connections to our database have open."""
    with connection.cursor() as cursor:
        cursor.execute(
            """
            select l.pid, l.locktype, l.virtualxid, l.classid, l.objid
            from pg_locks l
            join pg_stat_activity a on a.pid = l.pid
            where l.locktype in ('virtualxid', 'advisory')
              and l.granted
              and l.pid <> pg_backend_pid()
              and a.datname = current_database()
              and a.usesysid is not null  -- excludes autovacuum
            """
        )
        return set(cursor.fetchall())


class Command(BaseCommand):
    help = (
        "Report files in the media bucket that nothing in the database refers to. Covers the whole bucket, and every "
        "file field of every installed app. Read-only: nothing is deleted."
    )

    def add_arguments(self, parser):
        parser.add_argument("--verbose", action="store_true", help="Output the key of each orphaned file.")

    def handle(self, *args, **options):
        fields = self._file_fields()

        # The order matters. A file is uploaded before the row that refers to it is committed, so an upload in progress
        # looks like an orphan. Any file in the listing was uploaded by work that had finished or was still open when the
        # listing ended. Once that work has finished too, reading the references shows every file it kept.
        unreferenced = self._list_files({storage.bucket.name: storage.bucket for _, _, storage in fields})
        totals = self._totals(unreferenced)
        self._wait_for_open_work()
        self._discard_referenced(unreferenced, fields)

        self._report(totals, self._totals(unreferenced))
        if options["verbose"]:
            for bucket_name, key in sorted(unreferenced):
                self.stdout.write(f"Orphaned: {bucket_name}/{key}")

    def _file_fields(self):
        fields = [
            (model, field.attname, field.storage)
            for model in apps.get_models()
            if model._meta.managed  # unmanaged models are views of the others
            for field in model._meta.local_fields
            if isinstance(field, FileField)
        ]
        for model, field_name, storage in [*fields, (KVStore, "value", sorl.storage)]:
            if not isinstance(storage, S3Boto3Storage):
                raise CommandError(f"This only supports S3, but {model._meta.label}.{field_name} is stored elsewhere.")
        return fields

    def _list_files(self, buckets):
        files = {}  # (bucket name, key) -> size
        for bucket_name, bucket in buckets.items():
            self.stdout.write(f"Listing {bucket_name}...")
            for obj in bucket.objects.all():
                if obj.key.endswith("/"):  # folder placeholders, as created by the AWS console
                    continue
                files[bucket_name, obj.key] = obj.size
                if len(files) % PROGRESS_INTERVAL == 0:
                    self.stdout.write(f"  Listed {len(files)} files...")
                    self.stdout.flush()
        return files

    def _wait_for_open_work(self):
        # Stats generation uploads graphs outside of a transaction, but does hold an advisory lock.
        open_work = get_open_work()
        waited = 0
        while open_work:
            if waited % 30 == 0:
                pids = ", ".join(str(pid) for pid in sorted({work[0] for work in open_work}))
                self.stdout.write(f"Waiting for open transactions and locks to finish (database pids: {pids})...")
                self.stdout.flush()
            time.sleep(1)
            waited += 1
            open_work &= get_open_work()

    def _discard_referenced(self, unreferenced, fields):
        self.stdout.write("Reading references from the database...")
        self.stdout.flush()
        avatars = set()
        for model, field_name, storage in fields:
            names = model._default_manager.values_list(field_name, flat=True)
            for name in names.iterator():
                if name:
                    location = self._location(storage, name)
                    unreferenced.pop(location, None)
                    if model is Avatar:
                        avatars.add((location[0], location[1].rpartition(".")[0]))

        # sorl keeps a row for each thumbnail it has generated, holding its details as JSON
        for value in KVStore.objects.filter(key__contains="||image||").values_list("value", flat=True).iterator():
            unreferenced.pop(self._location(sorl.storage, json.loads(value)["name"]), None)

        # Avatar thumbnails have no row of their own. They're named after the avatar, in a subdirectory next to it.
        for bucket_name, key in list(unreferenced):
            if (match := AVATAR_THUMBNAIL.fullmatch(key)) and (
                bucket_name,
                f"{match['directory']}/{match['stem']}",
            ) in avatars:
                del unreferenced[bucket_name, key]

    def _location(self, storage, name):
        # Build the key the same way the storage backend does, so its location prefix is applied.
        return storage.bucket.name, storage._normalize_name(clean_name(name))

    def _totals(self, files):
        """The number and total size of files in each directory, going two levels deep, e.g. media/replays."""
        counts, sizes = Counter(), Counter()
        for (bucket_name, key), size in files.items():
            directory = "/".join([bucket_name, *key.split("/")[:-1][:2]])
            counts[directory] += 1
            sizes[directory] += size
        return counts, sizes

    def _report(self, totals, orphaned):
        counts, sizes = totals
        orphaned_counts, orphaned_sizes = orphaned
        for directory in sorted(counts):
            self.stdout.write(
                f"{directory}: {orphaned_counts[directory]} of {counts[directory]} files orphaned "
                f"({filesizeformat(orphaned_sizes[directory])} of {filesizeformat(sizes[directory])})"
            )
        self.stdout.write(
            f"Total: {orphaned_counts.total()} of {counts.total()} files orphaned "
            f"({filesizeformat(orphaned_sizes.total())} of {filesizeformat(sizes.total())})"
        )
