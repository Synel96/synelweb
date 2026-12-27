import django.db.models.deletion
from django.db import migrations, models


def delete_orphans(apps, schema_editor):
    # Their orders are gone, and so far there was nothing in them.
    apps.get_model("merengo", "Gift").objects.filter(order=None).delete()


class Migration(migrations.Migration):
    dependencies = [("merengo", "0015_extended_until")]

    operations = [
        migrations.AddField(
            model_name="gift",
            name="sent_at",
            field=models.DateTimeField(blank=True, null=True, verbose_name="Átadó levél elküldve"),
        ),
        migrations.AddField(
            model_name="gift",
            name="slug",
            field=models.SlugField(editable=False, max_length=40, null=True, unique=True, verbose_name="Cím"),
        ),
        migrations.AddField(
            model_name="gift",
            name="key",
            field=models.CharField(blank=True, default="", editable=False, max_length=43),
            preserve_default=False,
        ),
        migrations.RunPython(delete_orphans, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="gift",
            name="order",
            field=models.OneToOneField(
                on_delete=django.db.models.deletion.CASCADE, related_name="gift", to="merengo.order"
            ),
        ),
        migrations.RemoveField(model_name="gift", name="public_id"),
    ]
