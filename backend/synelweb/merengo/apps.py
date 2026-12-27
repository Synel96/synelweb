from django.apps import AppConfig


class MerengoConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "merengo"
    verbose_name = "Merengő"

    def ready(self):
        from . import card, cors  # noqa: F401
