"""Licence expiry notices to Telegram and e-mail (both over HTTPS)."""
import json
import os
import urllib.request

from django.utils import timezone

from .models import AuditLog


def _post(url, body, headers=None):
    request = urllib.request.Request(url, json.dumps(body).encode(),
                                     {'Content-Type': 'application/json', **(headers or {})})
    with urllib.request.urlopen(request, timeout=20):
        pass


def send_telegram(text):
    _post(f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/sendMessage",
          {'chat_id': os.environ['TELEGRAM_CHAT_ID'], 'text': text})


def send_email(text):
    to = [{'email': x.strip()} for x in os.environ['NOTIFY_EMAILS'].split(',') if x.strip()]
    _post('https://api.brevo.com/v3/smtp/email',
          {'sender': {'email': os.environ['EMAIL_FROM'], 'name': 'AFFA Coach'}, 'to': to,
           'subject': 'AFFA: lisenziyaların vaxtı bitir', 'textContent': text},
          {'api-key': os.environ['BREVO_API_KEY']})


CHANNELS = {
    'telegram': (send_telegram, ('TELEGRAM_BOT_TOKEN', 'TELEGRAM_CHAT_ID')),
    'email': (send_email, ('BREVO_API_KEY', 'EMAIL_FROM', 'NOTIFY_EMAILS')),
}


def run(licenses):
    """Sends each licence once per stage (90 and 30 days) on every configured channel."""
    today = timezone.localdate()
    result = {}
    for channel, (send, needed) in CHANNELS.items():
        if not all(os.getenv(key) for key in needed):
            result[channel] = 'not configured'
            continue
        due = []
        for item in licenses:
            days = (item.expiry_date - today).days
            if not 0 <= days <= 90:
                continue
            action = f"notice_{30 if days <= 30 else 90}_{channel}"
            if not AuditLog.objects.filter(action=action, object_id=str(item.pk),
                                           details__expiry=str(item.expiry_date)).exists():
                due.append((days, item, action))
        due.sort(key=lambda row: row[0])
        sent = 0
        try:
            # small parts: Telegram limits one message to 4096 characters
            for start in range(0, len(due), 20):
                part = due[start:start + 20]
                send('Lisenziyaların vaxtı bitir:\n\n' + '\n'.join(
                    f"• {x.coach.full_name} ({x.coach.affa_id}), {x.category}: "
                    f"{x.expiry_date:%d.%m.%Y}, {days} gün qalıb" for days, x, _ in part))
                for _, x, action in part:
                    AuditLog.objects.create(action=action, object_type='License', object_id=str(x.pk),
                                            details={'expiry': str(x.expiry_date)})
                sent += len(part)
            result[channel] = sent
        except Exception as error:  # one channel failing must not stop the other
            result[channel] = f'error: {type(error).__name__}'
    return result
