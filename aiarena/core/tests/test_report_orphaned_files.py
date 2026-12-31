import json
from io import BytesIO, StringIO
from unittest import mock

from django.apps import apps
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.db import connection
from django.db.models import FileField

import pytest
from avatar.models import Avatar
from PIL import Image
from sorl.thumbnail.models import KVStore

from aiarena.core.management.commands import reportorphanedfiles
from aiarena.core.models import Bot, Map, TemporaryUpload


BUCKET = "test-media-bucket"


def orphans():
    out = StringIO()
    call_command("reportorphanedfiles", "--verbose", stdout=out)
    prefix = f"Orphaned: {BUCKET}/"
    return {line.removeprefix(prefix) for line in out.getvalue().splitlines() if line.startswith(prefix)}


@pytest.fixture
def private_storage():
    return Bot._meta.get_field("bot_zip").storage


def test_covers_every_file_field(db):
    fields = {(model, name) for model, name, _ in reportorphanedfiles.Command()._file_fields()}
    expected = {
        (model, field.name)
        for model in apps.get_models()
        if model._meta.managed
        for field in model._meta.get_fields()
        if isinstance(field, FileField)
    }
    assert fields == expected
    assert len(fields) >= 14


def test_reports_unreferenced_files_anywhere_in_the_bucket(db, private_storage):
    default_storage.save("replays/1_orphan.SC2Replay", ContentFile(b"x"))
    private_storage.save("bots/999/bot_zip", ContentFile(b"x"))
    default_storage.bucket.put_object(Key="somewhere/else.txt", Body=b"x")
    default_storage.bucket.put_object(Key="media/folder/", Body=b"")

    assert orphans() == {
        "media/replays/1_orphan.SC2Replay",
        "private-media/bots/999/bot_zip",
        "somewhere/else.txt",
    }
    # it only reports
    assert default_storage.exists("replays/1_orphan.SC2Replay")


def test_ignores_referenced_files(db, user, private_storage):
    upload = TemporaryUpload.create_for_upload(user)
    private_storage.save(upload.file.name, ContentFile(b"x"))
    # the same name in the other storage is a different file
    default_storage.save(upload.file.name, ContentFile(b"x"))

    assert orphans() == {f"media/{upload.file.name}"}


def test_avatar_thumbnails_belong_to_their_avatar(db, user):
    image = BytesIO()
    Image.new("RGB", (300, 300)).save(image, "PNG")
    avatar = Avatar(user=user, primary=True)
    avatar.avatar.save("me.png", ContentFile(image.getvalue()))
    avatar.save()
    thumbnail = avatar.avatar_name(150)
    assert default_storage.exists(thumbnail)
    stale = thumbnail.replace("me.", "previous.")
    default_storage.save(stale, ContentFile(b"x"))

    assert orphans() == {f"media/{stale}"}


def test_ignores_thumbnails_tracked_by_sorl(db):
    default_storage.save("cache/aa/tracked.jpg", ContentFile(b"x"))
    default_storage.save("cache/aa/untracked.jpg", ContentFile(b"x"))
    KVStore.objects.create(
        key="sorl-thumbnail||image||abc", value=json.dumps({"name": "cache/aa/tracked.jpg", "size": [1, 1]})
    )

    assert orphans() == {"media/cache/aa/untracked.jpg"}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("finish, expected", [("commit", set()), ("rollback", {"media/maps/new.SC2Map"})])
def test_waits_for_uploads_in_progress(user, finish, expected):
    """A file whose row isn't committed yet is only judged once its transaction has finished."""
    game_map = Map.objects.first() or _create_map()
    default_storage.save("maps/new.SC2Map", ContentFile(b"x"))
    other = connection.copy()
    other.set_autocommit(False)
    try:
        with other.cursor() as cursor:
            cursor.execute("update core_map set file = 'maps/new.SC2Map' where id = %s", [game_map.id])

        with mock.patch.object(
            reportorphanedfiles.time, "sleep", side_effect=lambda _: getattr(other, finish)()
        ) as sleep:
            assert orphans() == expected
        assert sleep.call_count == 1
    finally:
        other.close()


def _create_map():
    from aiarena.core.models import Game, GameMode

    game = Game.objects.create(name="Game", map_file_extension=".SC2Map")
    game_mode = GameMode.objects.create(name="Mode", game=game)
    return Map.objects.create(name="map", game_mode=game_mode)
