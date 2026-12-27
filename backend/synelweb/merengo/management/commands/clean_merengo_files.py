from django.core.management.base import BaseCommand

from merengo.cleanup import clean
from merengo.expiry import warn


class Command(BaseCommand):
    help = "Warns of Merengő memories that expire, and deletes what is not needed (runs daily by itself)."

    def handle(self, *args, **options):
        self.stdout.write(f"Expiry letters: {warn()}")
        self.stdout.write(f"Cleaned orders: {clean()}")
