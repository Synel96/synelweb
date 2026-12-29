"""The letters in the languages of merengo.eu.

The Hungarian text is the key, as on the site itself (src/locales there); the
others are in locales/en.json and de.json. The CRM and the letters to us stay
Hungarian. tests.py checks that nothing is missing.
"""

import json
from functools import lru_cache
from pathlib import Path

from django.db import models


class Language(models.TextChoices):
    HU = "hu", "Magyar"
    EN = "en", "Angol"
    DE = "de", "Német"


@lru_cache
def texts(language):
    return json.loads((Path(__file__).parent / "locales" / f"{language}.json").read_text("utf-8"))


def translate(language, text):
    return text if language == Language.HU else texts(language)[text]
