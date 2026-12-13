from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("exam_service", "0003_attempt_student_email"),
    ]

    operations = [
        migrations.AddField(
            model_name="attempt",
            name="student_name",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
    ]
