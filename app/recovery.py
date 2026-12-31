"""One-time password reset links, sent by email and to the account's own Telegram chat.

Off until PUBLIC_URL is set and at least one way to send exists: links are never built from the request's Host header.
"""
from email.message import EmailMessage
from email.utils import formataddr
import hashlib
import os
import secrets
import smtplib
import ssl
import time
from urllib.parse import urlsplit

from . import db, service

LINK_SECONDS = 1800
MAX_LINKS_PER_HOUR = 5
KEYS = ('reset_hash', 'reset_expires')

def env(name, default=''):
    return os.environ.get(name, '').strip() or default

def public_url():
    url = env('PUBLIC_URL').rstrip('/')
    return url if urlsplit(url).scheme == 'https' else ''

def smtp_ready():
    return bool(env('SMTP_USERNAME') and env('SMTP_PASSWORD'))

def valid_email(value):
    name, _, host = value.rpartition('@')
    return bool(name and '.' in host) and len(value) <= 254 and not any(c.isspace() or c in ',;<>"' for c in value)

def email_for(conn, user):
    """The address saved in Settings; for the admin, else the one configured on the server."""
    saved = db.user_settings(conn, user['id']).get('recovery_email', '')
    if saved or user['role'] != 'admin':
        return saved
    fallback = env('ADMIN_EMAIL', env('SMTP_USERNAME'))
    return fallback if valid_email(fallback) else ''

def channels(conn, user):
    token, chat = service.telegram_credentials(conn, user['id'])
    return (email_for(conn, user) if smtp_ready() else ''), ((token, chat) if token and chat else None)

def enabled():
    if not public_url():
        return False
    with db.connect() as conn:
        return any(any(channels(conn, user)) for user in conn.execute('SELECT * FROM users WHERE active=1').fetchall())

def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()

def send_email(recipient, text):
    message = EmailMessage()
    message['Subject'] = 'Reset your Deals Watcher password'
    message['From'] = formataddr(('Deals Watcher', env('MAIL_FROM', env('SMTP_USERNAME'))))
    message['To'] = recipient
    message.set_content(text)
    host, port, context = env('SMTP_HOST', 'smtp.gmail.com'), int(env('SMTP_PORT', '587')), ssl.create_default_context()
    client = smtplib.SMTP_SSL(host, port, timeout=20, context=context) if port == 465 else smtplib.SMTP(host, port, timeout=20)
    with client:
        if port != 465:
            client.starttls(context=context)
        client.login(env('SMTP_USERNAME'), env('SMTP_PASSWORD'))
        client.send_message(message, to_addrs=[recipient])

def request_link(identifier, now=None):
    """Runs after the response, which is the same whether or not an account matches."""
    now = time.time() if now is None else now
    identifier = identifier.strip().casefold()
    if not identifier or not public_url():
        return
    jobs = []
    with db.connect() as conn:
        for user in conn.execute('SELECT * FROM users WHERE active=1').fetchall():
            if identifier not in (user['username'].casefold(), email_for(conn, user).casefold()):
                continue
            email, telegram = channels(conn, user)
            sent = [float(t) for t in db.user_settings(conn, user['id']).get('reset_sent', '').split(',') if t and float(t) > now - 3600]
            if not (email or telegram) or len(sent) >= MAX_LINKS_PER_HOUR:
                continue
            token = secrets.token_urlsafe(32)
            for key, value in (('reset_hash', digest(token)), ('reset_expires', now + LINK_SECONDS), ('reset_sent', ','.join(map(str, [*sent, now])))):
                db.user_setting(conn, user['id'], key, value)
            # The token sits after "#", so it never reaches server or proxy logs.
            text = (f"Someone asked to reset the password of your Deals Watcher account.\n\nUsername: {user['username']}\n"
                    f"Choose a new password: {public_url()}/reset-password#{token}\n\n"
                    f"This link works once and expires in {LINK_SECONDS // 60} minutes.\n"
                    "If this was not you, ignore this message: your password stays the same.")
            jobs.append((user['id'], email, telegram, text))
    for user_id, email, telegram, text in jobs:
        if email:
            try:
                send_email(email, text)
                print(f'Password reset email sent for account {user_id}.', flush=True)
            except Exception as exc:
                # Only the type: SMTP errors can quote addresses.
                print(f'Password reset email failed for account {user_id}: {type(exc).__name__}', flush=True)
        if telegram:
            ok, _, _ = service.send_telegram(*telegram, text)
            print(f"Password reset Telegram message {'sent' if ok else 'failed'} for account {user_id}.", flush=True)

def reset(token, password, now=None):
    now = time.time() if now is None else now
    if not token:
        return False
    with db.connect() as conn:
        # Take the write lock first, so one link cannot be used twice at the same moment.
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute("SELECT h.user_id FROM user_settings h JOIN user_settings e ON e.user_id=h.user_id AND e.key='reset_expires' JOIN users u ON u.id=h.user_id WHERE h.key='reset_hash' AND h.value=? AND CAST(e.value AS REAL)>? AND u.active=1", (digest(token), now)).fetchone()
        if not row:
            return False
        forget_links(conn, row['user_id'])
        conn.execute('UPDATE users SET password_hash=?,must_change_password=0,session_version=session_version+1 WHERE id=?', (db.hash_password(password), row['user_id']))
        db.setting(conn, 'login_failures', 0)
        db.setting(conn, 'login_retry_at', 0)
    return True

def forget_links(conn, user_id):
    conn.execute('DELETE FROM user_settings WHERE user_id=? AND key IN (?,?)', (user_id, *KEYS))
