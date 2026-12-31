import logging
import os
import threading
from django.contrib.auth.signals import user_logged_in, user_login_failed, user_logged_out
from django.conf import settings
from django.dispatch import receiver
from django.utils import timezone
from .models import AuditLog
from .notify import _post

logger = logging.getLogger(__name__)

# Only these are e-mailed, to stay inside the free daily limit. Everything stays in the audit log.
EMAILED = ('giriş', 'delete', 'export', 'backup')


def _deliver(subject, body, key, sender, recipients):
    try:
        _post('https://api.brevo.com/v3/smtp/email',
              {'sender': {'email': sender, 'name': 'AFFA Coach'}, 'to': [{'email': x} for x in recipients],
               'subject': subject, 'textContent': body}, {'api-key': key})
    except Exception:
        logger.warning('Security e-mail was not sent', exc_info=True)


def send_security_email(subject, body):
    """Sends through Brevo in the background, so a slow service never delays a page."""
    recipients = getattr(settings, 'SECURITY_ALERT_RECIPIENTS', [])
    key, sender = os.getenv('BREVO_API_KEY', '').strip(), os.getenv('EMAIL_FROM', '').strip()
    if not (recipients and key and sender) or not any(word in subject for word in EMAILED):
        return False
    threading.Thread(target=_deliver, args=(subject, body, key, sender, recipients), daemon=True).start()
    return True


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
