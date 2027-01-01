from django.db import models


class Email(models.Model):
    """Log of all emails queued, and subsequently sent by the CeleryEmailBackend."""

    subject = models.CharField(max_length=998)  # RFC 5322's line length limit
    sent_to = models.CharField(max_length=254, db_index=True)  # looked up by user email
    requested_at = models.DateTimeField(auto_now_add=True, db_index=True)
    sent_at = models.DateTimeField(null=True, blank=True, db_index=True)

    class Meta:
        ordering = ["-requested_at"]

    def __str__(self):
        return f"Email({self.id}, {self.subject!r} to {self.sent_to})"
