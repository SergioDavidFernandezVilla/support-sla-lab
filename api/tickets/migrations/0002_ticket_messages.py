from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("tickets", "0001_initial")]
    operations = [
        migrations.AddField(
            model_name="ticket", name="created_by",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.CreateModel(
            name="TicketMessage",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("request_id", models.UUIDField()),
                ("author_id", models.CharField(max_length=255)),
                ("author", models.CharField(max_length=255)),
                ("body", models.TextField()),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("ticket", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to="tickets.ticket")),
            ],
            options={
                "constraints": [models.UniqueConstraint(
                    fields=("ticket", "author_id", "request_id"), name="once_per_message_request",
                )],
                "indexes": [models.Index(fields=["ticket", "id"], name="message_cursor_idx")],
            },
        ),
    ]