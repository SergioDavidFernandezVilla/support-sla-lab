from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from .models import Event, Status, Ticket


class Conflict(Exception):
    def __init__(self, reason, ticket):
        super().__init__(reason)
        self.ticket = ticket


def record(ticket, kind, now):
    Event.objects.create(
        ticket=ticket, version=ticket.version, kind=kind, occurred_at=now,
        status=ticket.status, assignee=ticket.assignee, breached_at=ticket.breached_at,
    )


@transaction.atomic
def create(key, title, sla_seconds, created_by=""):
    now = timezone.now()
    ticket, inserted = Ticket.objects.get_or_create(
        idempotency_key=key,
        defaults=dict(title=title, sla_seconds=sla_seconds, created_at=now, created_by=created_by,
                      due_at=now + timedelta(seconds=sla_seconds)),
    )
    if inserted:
        record(ticket, "created", now)
    elif ((ticket.title, ticket.sla_seconds) != (title, sla_seconds)
          or (ticket.created_by and ticket.created_by != created_by)):
        raise Conflict("This idempotency key belongs to a different request.", ticket)
    return ticket, inserted


@transaction.atomic
def update(pk, version, status, assignee):
    ticket = Ticket.objects.select_for_update().get(pk=pk)
    if ticket.version != version:
        raise Conflict("Another update changed this ticket. Review the latest version.", ticket)
    if ticket.status == Status.RESOLVED and status != Status.RESOLVED:
        raise Conflict("Resolved tickets cannot be reopened.", ticket)
    if (status, assignee) == (ticket.status, ticket.assignee):
        return ticket
    now = timezone.now()
    if ticket.status != Status.RESOLVED and not ticket.breached_at and now >= ticket.due_at:
        ticket.breached_at = now
    ticket.status = status
    ticket.assignee = assignee
    ticket.version += 1
    ticket.save(update_fields=["status", "assignee", "version", "breached_at"])
    record(ticket, "updated", now)
    return ticket


@transaction.atomic
def mark_overdue(batch_size=100):
    now = timezone.now()
    due = list(Ticket.objects.filter(breached_at__isnull=True, due_at__lte=now)
               .exclude(status=Status.RESOLVED)
               .order_by("due_at", "pk").select_for_update(skip_locked=True)[:batch_size])
    for ticket in due:
        ticket.breached_at = now
        ticket.version += 1
    Ticket.objects.bulk_update(due, ["breached_at", "version"])
    Event.objects.bulk_create([
        Event(ticket=ticket, version=ticket.version, kind="sla_breached",
              occurred_at=now, status=ticket.status, assignee=ticket.assignee,
              breached_at=now)
        for ticket in due
    ])
    return len(due)