"""Storage behind the CRM app (app.synelweb.hu).

The CRM talks to /crm-api/ in "collections" of records (see crm/handlers.py).
Its own data (contacts, deals, tasks, …) lives in CrmRecord as JSON. The
site's content (services, projects, blog, …) stays in the existing tables;
CrmLink only remembers which CRM record id belongs to which row, plus the
CRM-only extras the site does not use (e.g. image alt texts, SEO fields).
"""

from django.db import models


class CrmRecord(models.Model):
    collection = models.CharField(max_length=100, db_index=True)
    record_id = models.CharField(max_length=100)
    data = models.JSONField(default=dict)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["collection", "record_id"], name="uniq_crm_record"),
        ]
        verbose_name = "CRM-rekord"
        verbose_name_plural = "CRM-rekordok"

    def __str__(self):
        return f"{self.collection}/{self.record_id}"


class CrmLink(models.Model):
    collection = models.CharField(max_length=100)
    record_id = models.CharField(max_length=100)
    object_id = models.BigIntegerField()
    extra = models.JSONField(default=dict, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["collection", "record_id"], name="uniq_crm_link_record"),
            models.UniqueConstraint(fields=["collection", "object_id"], name="uniq_crm_link_object"),
        ]
        verbose_name = "CRM-kapcsolat"
        verbose_name_plural = "CRM-kapcsolatok"

    def __str__(self):
        return f"{self.collection}/{self.record_id} → {self.object_id}"
