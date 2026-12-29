from decimal import Decimal
import django.core.validators
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('registry', '0002_storedfile')]
    operations = [
        migrations.AddField(model_name='coach', name='photo', field=models.FileField(blank=True, upload_to='coach-photos/%Y/')),
        migrations.CreateModel(name='Employment', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('club', models.CharField(max_length=180)),
            ('position', models.CharField(blank=True, max_length=100)),
            ('start_date', models.DateField(blank=True, null=True)),
            ('end_date', models.DateField(blank=True, null=True)),
            ('coach', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='jobs', to='registry.coach')),
        ], options={'ordering': ['-start_date', '-id']}),
        migrations.CreateModel(name='Training', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('title', models.CharField(max_length=180)),
            ('date', models.DateField()),
            ('hours', models.DecimalField(decimal_places=1, max_digits=5, validators=[django.core.validators.MinValueValidator(Decimal('0.5')), django.core.validators.MaxValueValidator(Decimal('500'))])),
            ('coach', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='trainings', to='registry.coach')),
        ], options={'ordering': ['-date', '-id']}),
    ]
