import pickle
from unittest import mock

from django.core import mail
from django.core.mail import EmailMultiAlternatives

import pytest

from aiarena.core.email import CeleryEmailBackend
from aiarena.core.models import Email
from aiarena.core.tasks import send_email


pytestmark = pytest.mark.django_db


def _message():
    message = EmailMultiAlternatives(
        "Subject", "text body", "from@example.com", ["to@example.com"], bcc=["bcc@example.com"]
    )
    message.attach_alternative("<p>html body</p>", "text/html")
    return message


def test_backend_queues_each_message_instead_of_sending(django_capture_on_commit_callbacks):
    messages = [_message(), _message()]
    with mock.patch("aiarena.core.tasks.send_email.delay") as delay:
        with django_capture_on_commit_callbacks(execute=True):
            sent = CeleryEmailBackend().send_messages(messages)

    assert sent == 2
    assert [call.args[0] for call in delay.call_args_list] == messages
    assert mail.outbox == []  # nothing was sent from the request


def test_backend_records_each_recipient_as_an_unsent_email():
    with mock.patch("aiarena.core.tasks.send_email.delay"):
        CeleryEmailBackend().send_messages([_message()])

    emails = Email.objects.order_by("id")
    assert [email.sent_to for email in emails] == ["to@example.com", "bcc@example.com"]
    for email in emails:
        assert email.subject == "Subject"
        assert email.requested_at is not None
        assert email.sent_at is None


def test_backend_queues_only_once_the_email_record_is_committed(django_capture_on_commit_callbacks):
    """The worker marks the Email row sent, so it must not get the task before
    that row is visible to it."""
    with mock.patch("aiarena.core.tasks.send_email.delay") as delay:
        with django_capture_on_commit_callbacks(execute=False) as callbacks:
            CeleryEmailBackend().send_messages([_message()])
        assert delay.call_count == 0

        callbacks[0]()
        assert delay.call_count == 1


def test_queued_message_survives_the_pickle_round_trip_to_the_worker(settings, django_capture_on_commit_callbacks):
    """The task queue pickles messages (CELERY_TASK_SERIALIZER), so a message
    queued by the backend must still pickle once the backend has let go of it."""
    settings.CELERY_EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    message = _message()
    message.connection = CeleryEmailBackend()
    with mock.patch("aiarena.core.tasks.send_email.delay") as delay:
        with django_capture_on_commit_callbacks(execute=True):
            CeleryEmailBackend().send_messages([message])

    send_email(pickle.loads(pickle.dumps(delay.call_args.args[0])))

    assert len(mail.outbox) == 1
    assert mail.outbox[0].subject == "Subject"
    assert mail.outbox[0].alternatives == [("<p>html body</p>", "text/html")]
    assert all(email.sent_at is not None for email in Email.objects.all())


def test_task_sends_through_the_configured_real_backend(settings):
    settings.CELERY_EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"

    send_email(_message())

    assert [m.to for m in mail.outbox] == [["to@example.com"]]


def test_task_leaves_the_email_unsent_when_sending_fails(settings, django_capture_on_commit_callbacks):
    with mock.patch("aiarena.core.tasks.send_email.delay") as delay:
        with django_capture_on_commit_callbacks(execute=True):
            CeleryEmailBackend().send_messages([_message()])

    with mock.patch("django.core.mail.backends.locmem.EmailBackend.send_messages", side_effect=OSError):
        settings.CELERY_EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
        with pytest.raises(OSError):
            send_email(delay.call_args.args[0])

    assert all(email.sent_at is None for email in Email.objects.all())
