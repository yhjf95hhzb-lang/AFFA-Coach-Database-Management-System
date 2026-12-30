import json
import os
import urllib.request
import urllib.error
from django.contrib.auth.signals import user_logged_in, user_login_failed, user_logged_out
from django.core.mail import send_mail
from django.conf import settings
from django.dispatch import receiver
from django.utils import timezone
from .models import AuditLog

def send_security_email(subject, body):
    """Send through Resend when configured; fall back to SMTP if available."""
    recipients = getattr(settings, 'SECURITY_ALERT_RECIPIENTS', [])
    if not recipients:
        return False
    resend_key = os.getenv('RESEND_API_KEY', '').strip()
    sender = os.getenv('EMAIL_FROM', '').strip()
    if resend_key and sender:
        payload = json.dumps({
            'from': sender,
            'to': recipients,
            'subject': subject,
            'text': body,
        }).encode('utf-8')
        request = urllib.request.Request(
            'https://api.resend.com/emails',
            data=payload,
            headers={'Authorization': 'Bearer ' + resend_key, 'Content-Type': 'application/json'},
            method='POST',
        )
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                return 200 <= response.status < 300
        except Exception:
            return False
    if settings.EMAIL_HOST_USER and settings.EMAIL_HOST_PASSWORD:
        try:
            return send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, recipients, fail_silently=True) > 0
        except Exception:
            return False
    return False


def request_ip(request):
    if not request:
        return None
    # Trust only REMOTE_ADDR by default; do not trust client-supplied X-Forwarded-For.
    return request.META.get('REMOTE_ADDR')

def notify(event, username, request=None, extra=None):
    ip = request_ip(request)
    now = timezone.localtime(timezone.now()).strftime('%d.%m.%Y %H:%M:%S')
    path = request.path if request else 'Məlum deyil'
    agent = request.META.get('HTTP_USER_AGENT', 'Məlum deyil')[:350] if request else 'Məlum deyil'
    details = {'event': event, 'username': username, 'ip': ip, 'path': path, 'user_agent': agent, 'time_baku': now}
    if extra:
        details.update(extra)
    AuditLog.objects.create(actor=None, action=event, object_type='Authentication', object_id=username[:80] or 'unknown', details=details, ip_address=ip)
    body = (
        'CoachBase AZ — Təhlükəsizlik bildirişi\n\n'
        f'Hadisə: {event}\nHesab: {username or "Naməlum"}\n'
        f'IP ünvanı: {ip or "Məlum deyil"}\nTarix və saat (Bakı): {now}\n'
        f'Səhifə: {path}\nBrauzer: {agent}\n'
        'Qeyd: IP əsasında məkan yalnız təxmini müəyyən edilə bilər.'
    )
    send_security_email('[CoachBase AZ] ' + event, body)

@receiver(user_logged_in)
def login_success(sender, request, user, **kwargs):
    notify('Uğurlu giriş', user.get_username(), request)

@receiver(user_login_failed)
def login_failed(sender, credentials, request, **kwargs):
    username = str(credentials.get('username', ''))[:150]
    notify('Uğursuz giriş cəhdi', username, request)

@receiver(user_logged_out)
def logout_event(sender, request, user, **kwargs):
    notify('Hesabdan çıxış', user.get_username() if user else 'Naməlum', request)
