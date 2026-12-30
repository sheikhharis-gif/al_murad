from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("operations", "0027_trip_rate_category")]
    operations = [
        migrations.AddField(
            model_name="trip",
            name="stopover_bilty_numbers",
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
