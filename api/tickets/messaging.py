"""Internal message persistence used by the SSO gateway."""
from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.decorators import api_view
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from .models import Ticket, TicketMessage


class MessageInput(serializers.Serializer):
    request_id = serializers.UUIDField()
    body = serializers.CharField(max_length=2000)


class MessageOutput(serializers.ModelSerializer):
    id = serializers.CharField()
    ticket_id = serializers.CharField()

    class Meta:
        model = TicketMessage
        fields = ("id", "ticket_id", "author", "body", "created_at")


def actor(request):
    subject = request.headers.get("X-Portal-Subject", "")
    author = request.headers.get("X-Portal-Name", "")
    role = request.headers.get("X-Portal-Role", "")
    if not subject or not author or max(len(subject), len(author)) > 255 or role not in ("agent", "supervisor"):
        raise PermissionDenied("A portal identity is required.")
    return subject, author, role


def authorize(ticket, subject, author, role):
    if role == "supervisor" or subject == ticket.created_by or author == ticket.assignee:
        return
    raise PermissionDenied("You do not have access to this ticket thread.")


@transaction.atomic
def store(pk, subject, author, role, payload):
    # Serialize each thread's inserts so its increasing cursor cannot skip a later commit.
    ticket = get_object_or_404(Ticket.objects.select_for_update(), pk=pk)
    authorize(ticket, subject, author, role)
    message, created = TicketMessage.objects.get_or_create(
        ticket=ticket, author_id=subject, request_id=payload["request_id"],
        defaults={"author": author, "body": payload["body"]},
    )
    if not created and message.body != payload["body"]:
        return Response({"error": "The message request ID belongs to different content."}, status=409)
    return Response(MessageOutput(message).data, status=201 if created else 200)


@api_view(["GET", "POST"])
def messages(request, pk):
    subject, author, role = actor(request)
    if request.method == "POST":
        payload = MessageInput(data=request.data)
        payload.is_valid(raise_exception=True)
        return store(pk, subject, author, role, payload.validated_data)
    after = serializers.IntegerField(min_value=0, max_value=2**63 - 1).run_validation(
        request.query_params.get("after", "0")
    )
    limit = serializers.IntegerField(min_value=1, max_value=100).run_validation(
        request.query_params.get("limit", "50")
    )
    ticket = get_object_or_404(Ticket, pk=pk)
    authorize(ticket, subject, author, role)
    rows = TicketMessage.objects.filter(ticket=ticket, pk__gt=after).order_by("pk")[:limit]
    return Response(MessageOutput(rows, many=True).data)