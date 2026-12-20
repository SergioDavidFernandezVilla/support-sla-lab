import logging
import time

from django.core.management.base import BaseCommand
from django.db import OperationalError, close_old_connections, connection

from tickets.service import mark_overdue


class Command(BaseCommand):
    help = "Persist passed SLA deadlines for unresolved tickets."

    def handle(self, *args, **options):
        while True:
            close_old_connections()
            try:
                changed = mark_overdue()
            except OperationalError:
                connection.close()
                logging.exception("SLA scan failed; retrying")
                changed = 0
            if changed < 100:
                time.sleep(0.25)