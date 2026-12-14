from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('exam_service', '0002_attempt_graded_at_attempt_grading_status_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='attempt',
            name='student_email',
            field=models.EmailField(blank=True, default='', max_length=254),
        ),
    ]