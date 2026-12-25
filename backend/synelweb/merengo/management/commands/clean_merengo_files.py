from django.core.management.base import BaseCommand

from merengo.cleanup import clean


class Command(BaseCommand):
    help = "Deletes the files of finished and abandoned Merengő orders (runs daily by itself)."

    def handle(self, *args, **options):
        self.stdout.write(f"Cleaned orders: {clean()}")
