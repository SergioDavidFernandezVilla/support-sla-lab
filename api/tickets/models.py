from django.db import models


class Status(models.TextChoices):
    OPEN = "open", "Open"
    IN_PROGRESS = "in_progress", "In progress"
    RESOLVED = "resolved", "Resolved"


class Ticket(models.Model):
    idempotency_key = models.UUIDField(unique=True)
    title = models.CharField(max_length=160)
    sla_seconds = models.PositiveIntegerField()
    status = models.CharField(max_length=16, choices=Status, default=Status.OPEN)
    assignee = models.CharField(max_length=80, blank=True)
    version = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField()
    due_at = models.DateTimeField()
    breached_at = models.DateTimeField(null=True)

    class Meta:
        indexes = [models.Index(fields=["breached_at", "due_at", "id"], name="ticket_sla_scan_idx")]


class Event(models.Model):
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE)
    version = models.PositiveIntegerField()
    kind = models.CharField(max_length=16)
    occurred_at = models.DateTimeField()
    status = models.CharField(max_length=16, choices=Status)
    assignee = models.CharField(max_length=80, blank=True)
    breached_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["ticket", "version"], name="one_event_per_version")]