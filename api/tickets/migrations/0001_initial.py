from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    initial = True
    dependencies = []
    operations = [
        migrations.CreateModel(
            name="Ticket",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("idempotency_key", models.UUIDField(unique=True)),
                ("title", models.CharField(max_length=160)),
                ("sla_seconds", models.PositiveIntegerField()),
                ("status", models.CharField(choices=[("open", "Open"), ("in_progress", "In progress"), ("resolved", "Resolved")], default="open", max_length=16)),
                ("assignee", models.CharField(blank=True, max_length=80)),
                ("version", models.PositiveIntegerField(default=1)),
                ("created_at", models.DateTimeField()),
                ("due_at", models.DateTimeField()),
                ("breached_at", models.DateTimeField(null=True)),
            ],
            options={"indexes": [models.Index(fields=["breached_at", "due_at", "id"], name="ticket_sla_scan_idx")]},
        ),
        migrations.CreateModel(
            name="Event",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("version", models.PositiveIntegerField()),
                ("kind", models.CharField(max_length=16)),
                ("occurred_at", models.DateTimeField()),
                ("status", models.CharField(choices=[("open", "Open"), ("in_progress", "In progress"), ("resolved", "Resolved")], max_length=16)),
                ("assignee", models.CharField(blank=True, max_length=80)),
                ("breached_at", models.DateTimeField(null=True)),
                ("ticket", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to="tickets.ticket")),
            ],
            options={"constraints": [models.UniqueConstraint(fields=("ticket", "version"), name="one_event_per_version")]},
        ),
    ]