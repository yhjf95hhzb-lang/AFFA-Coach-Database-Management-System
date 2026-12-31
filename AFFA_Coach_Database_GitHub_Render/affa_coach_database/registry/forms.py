from datetime import timedelta
from django.contrib.admin.forms import AdminAuthenticationForm
from django.contrib.auth.forms import AuthenticationForm
from django.core.exceptions import ValidationError
from django.utils import timezone
from .models import AuditLog

MAX_ATTEMPTS = 5
WINDOW = timedelta(minutes=15)


class LimitedLoginForm(AuthenticationForm):
    """Blocks a username for a while after repeated wrong passwords."""

    def clean(self):
        name = (self.cleaned_data.get('username') or '').lower()[:80]
        failed = AuditLog.objects.filter(action='login_failed', object_id=name,
                                         created_at__gte=timezone.now() - WINDOW)
        if failed.count() >= MAX_ATTEMPTS:
            raise ValidationError('Çox sayda səhv cəhd. 15 dəqiqə sonra yenidən yoxlayın.')
        try:
            data = super().clean()
        except ValidationError:
            AuditLog.objects.create(action='login_failed', object_type='Login', object_id=name)
            raise
        failed.delete()
        return data


class LimitedAdminLoginForm(LimitedLoginForm, AdminAuthenticationForm):
    """The same limit for the /admin/ login page."""
