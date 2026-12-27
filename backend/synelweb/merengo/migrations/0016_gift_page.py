import django.db.models.deletion
from django.db import migrations, models

import merengo.passwords


def give_addresses(apps, schema_editor):
    Gift = apps.get_model("merengo", "Gift")
    # Their orders are gone, and so far there was nothing in them.
    Gift.objects.filter(order=None).delete()
    for gift in Gift.objects.all():
        gift.slug = merengo.passwords.address()
        gift.save(update_fields=["slug"])


class Migration(migrations.Migration):
    dependencies = [("merengo", "0015_extended_until")]

    operations = [
        migrations.AddField(
            model_name="gift",
            name="content",
            field=models.JSONField(blank=True, default=dict, verbose_name="Tartalom"),
        ),
        migrations.AddField(
            model_name="gift",
            name="sent_at",
            field=models.DateTimeField(blank=True, null=True, verbose_name="Átadó levél elküldve"),
        ),
        migrations.AddField(
            model_name="gift",
            name="slug",
            field=models.CharField(max_length=40, null=True),
        ),
        migrations.RunPython(give_addresses, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="gift",
            name="slug",
            field=models.SlugField(
                default=merengo.passwords.address,
                editable=False,
                max_length=40,
                unique=True,
                verbose_name="Cím",
            ),
        ),
        migrations.AlterField(
            model_name="gift",
            name="order",
            field=models.OneToOneField(
                on_delete=django.db.models.deletion.CASCADE, related_name="gift", to="merengo.order"
            ),
        ),
        migrations.RemoveField(model_name="gift", name="public_id"),
    ]
