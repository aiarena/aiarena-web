from unittest import mock

from django.core.files.base import ContentFile

import pytest

from aiarena.core.models import MatchParticipation, Result
from aiarena.core.storage import BulkDeleteError, bulk_delete


@pytest.mark.parametrize("model, field_name", [(Result, "replay_file"), (MatchParticipation, "match_log")])
def test_bulk_delete_removes_only_the_named_files(model, field_name):
    storage = model._meta.get_field(field_name).storage
    for name in ("bulk/a", "bulk/b", "bulk/keep"):
        storage.save(name, ContentFile(b"x"))

    assert list(bulk_delete(storage, ["bulk/a", "bulk/b", "bulk/missing"])) == [3]

    assert not storage.exists("bulk/a")
    assert not storage.exists("bulk/b")
    assert storage.exists("bulk/keep")


def test_bulk_delete_batches_to_the_s3_limit():
    storage = Result._meta.get_field("replay_file").storage
    with mock.patch.object(storage.bucket, "delete_objects", return_value={}) as delete_objects:
        assert list(bulk_delete(storage, (f"f{i}" for i in range(2001)))) == [1000, 2000, 2001]
    assert [len(c.kwargs["Delete"]["Objects"]) for c in delete_objects.call_args_list] == [1000, 1000, 1]


def test_bulk_delete_raises_when_s3_reports_a_failed_key():
    storage = Result._meta.get_field("replay_file").storage
    response = {"Errors": [{"Key": "media/a", "Code": "AccessDenied", "Message": "Access Denied"}]}
    with mock.patch.object(storage.bucket, "delete_objects", return_value=response):
        with pytest.raises(BulkDeleteError, match="1 of 2 files.*media/a: AccessDenied"):
            list(bulk_delete(storage, ["a", "b"]))
