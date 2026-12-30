from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('registry', '0004_alter_license_options')]
    operations = [migrations.CreateModel(name='LicenseCategory', fields=[('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')), ('name', models.CharField(max_length=40, unique=True)), ('created_at', models.DateTimeField(auto_now_add=True))])]
