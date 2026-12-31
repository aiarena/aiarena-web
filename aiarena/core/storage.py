import os
from collections.abc import Iterable, Iterator
from itertools import batched

from django.core.files.storage import FileSystemStorage, Storage

from private_storage.storage.files import PrivateFileSystemStorage
from storages.backends.s3boto3 import S3Boto3Storage
from storages.utils import clean_name


S3_MAX_KEYS_PER_DELETE = 1000  # the DeleteObjects API limit


class BulkDeleteError(Exception):
    """Storage refused to delete some of the files in a bulk delete."""


def bulk_delete(storage: Storage, names: Iterable[str]) -> Iterator[int]:
    """Delete files by name, yielding the running total after each batch.

    Lazy: nothing is deleted unless the result is iterated. Files that don't exist are not an error, so an
    interrupted delete can be repeated. Raises BulkDeleteError if any file could not be deleted.
    """
    deleted = 0
    for batch in batched(names, S3_MAX_KEYS_PER_DELETE):
        if isinstance(storage, S3Boto3Storage):
            _delete_s3_objects(storage, batch)
        else:
            for name in batch:
                storage.delete(name)
        deleted += len(batch)
        yield deleted


def _delete_s3_objects(storage: S3Boto3Storage, names: Iterable[str]) -> None:
    # Build keys the same way the backend's own delete() does, so its location prefix is applied.
    keys = [{"Key": storage._normalize_name(clean_name(name))} for name in names]
    response = storage.bucket.delete_objects(Delete={"Objects": keys, "Quiet": True})
    # The request succeeds even when individual keys fail, so these have to be checked for.
    if errors := response.get("Errors"):
        first = errors[0]
        raise BulkDeleteError(
            f"Failed to delete {len(errors)} of {len(keys)} files. "
            f"First failure: {first.get('Key')}: {first.get('Code')} {first.get('Message')}"
        )


def overwrite_file(storage, name):
    # If the filename already exists, remove it as if it was a true file system
    if storage.exists(name):
        # move the existing file to a backup, replacing any backup already present
        from_name = os.path.join(storage.location, name)
        to_name = os.path.join(storage.location, name + "_backup")
        os.replace(from_name, to_name)


# https://stackoverflow.com/questions/9522759/imagefield-overwrite-image-file-with-same-name
class OverwriteStorage(FileSystemStorage):
    """
    This file storage solves overwrite on upload problem for storage files.
    """

    def get_available_name(self, name, max_length=None):
        overwrite_file(self, name)
        return name


class OverwritePrivateStorage(PrivateFileSystemStorage):
    """
    This file storage solves overwrite on upload problem for private storage files.
    """

    def __init__(self, location=None, base_url=None, **kwargs):
        super().__init__(location=location, base_url=base_url, **kwargs)

    def get_available_name(self, name, max_length=None):
        overwrite_file(self, name)
        return name
