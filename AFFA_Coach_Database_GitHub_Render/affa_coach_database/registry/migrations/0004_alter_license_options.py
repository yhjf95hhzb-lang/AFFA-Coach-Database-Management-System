from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [('registry', '0003_photo_employment_training')]
    operations = [migrations.AlterModelOptions(name='license', options={'ordering': ['-issue_date', '-id']})]
