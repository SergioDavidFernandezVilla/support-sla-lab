from django.db import connection
from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.decorators import api_view
from rest_framework.response import Response

from . import service
from .models import Event, Status, Ticket


class TicketOutput(serializers.ModelSerializer):
    class Meta:
        model = Ticket
        fields = ("id", "title", "sla_seconds", "status", "assignee", "version",
                  "created_at", "due_at", "breached_at")


class EventOutput(serializers.ModelSerializer):
    class Meta:
        model = Event
        fields = ("version", "kind", "occurred_at", "status", "assignee", "breached_at")


class TicketInput(serializers.Serializer):
    title = serializers.CharField(max_length=160)
    sla_seconds = serializers.IntegerField(min_value=1, max_value=86400)


class TicketEdit(serializers.Serializer):
    version = serializers.IntegerField(min_value=1)
    status = serializers.ChoiceField(choices=Status.choices)
    assignee = serializers.CharField(max_length=80, allow_blank=True)


def conflict(exc):
    return Response({"error": str(exc), "current": TicketOutput(exc.ticket).data}, status=409)


@api_view(["GET"])
def health(_request):
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM tickets_ticket LIMIT 1")
    return Response({"status": "ready"})


@api_view(["GET", "POST"])
def tickets(request):
    if request.method == "GET":
        result = Ticket.objects.order_by("-pk")
        status = request.query_params.get("status")
        if status is not None:
            if status not in Status.values:
                return Response({"error": "Invalid ticket status."}, status=400)
            result = result.filter(status=status)
        before = request.query_params.get("before")
        if before is not None:
            before_value = serializers.IntegerField(min_value=1, max_value=2**63-1)
            result = result.filter(pk__lt=before_value.run_validation(before))
        rows = list(result[:51])
        return Response({"items": TicketOutput(rows[:50], many=True).data,
                         "next_before": rows[49].pk if len(rows) == 51 else None})
    key = serializers.UUIDField().run_validation(request.headers.get("Idempotency-Key"))
    payload = TicketInput(data=request.data)
    payload.is_valid(raise_exception=True)
    try:
        created, inserted = service.create(key=key, created_by=request.headers.get("X-Portal-Subject", "")[:255], **payload.validated_data)
    except service.Conflict as exc:
        return conflict(exc)
    return Response(TicketOutput(created).data, status=201 if inserted else 200)


@api_view(["GET", "PATCH"])
def ticket(request, pk):
    if request.method == "GET":
        return Response(TicketOutput(get_object_or_404(Ticket, pk=pk)).data)
    payload = TicketEdit(data=request.data)
    payload.is_valid(raise_exception=True)
    try:
        changed = service.update(pk, **payload.validated_data)
    except Ticket.DoesNotExist:
        return Response({"error": "Ticket not found."}, status=404)
    except service.Conflict as exc:
        return conflict(exc)
    return Response(TicketOutput(changed).data)


@api_view(["GET"])
def history(_request, pk):
    get_object_or_404(Ticket, pk=pk)
    events = Event.objects.filter(ticket_id=pk).order_by("-version")[:50]
    return Response(EventOutput(events, many=True).data)