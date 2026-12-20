"""Save an email as a draft in the company mailbox (IMAP, for example Hostinger). Nothing is ever sent from here."""
import base64
import hashlib
import imaplib
import os
import re
import ssl
import time
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import formataddr, formatdate

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings as dj
from django.utils import timezone

from .models import LeadSettings, MailboxAccount


class MailboxError(Exception):
    pass


def _fernet():
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(('leads-mailbox:' + dj.SECRET_KEY).encode()).digest()))


def _port():
    try:
        return int(os.getenv('LEADS_IMAP_PORT', '993') or 993)
    except ValueError:
        return 993


def config(user):
    """The mailbox THIS user connected. Nobody else's mailbox is ever used or shown."""
    host = os.getenv('LEADS_IMAP_HOST', '').strip() or 'imap.hostinger.com'
    acc = MailboxAccount.objects.filter(user=user).first()
    empty = dict(address='', password='', host=host, port=_port())
    if not acc:
        return empty
    if acc.address and acc.password_enc:
        try:
            return dict(address=acc.address, password=_fernet().decrypt(acc.password_enc.encode()).decode(), host=acc.host or host, port=_port())
        except InvalidToken:
            pass   # the secret key changed: the saved password cannot be read, connect again
    return empty


def _connect(c):
    try:
        m = imaplib.IMAP4_SSL(c['host'], c['port'], ssl_context=ssl.create_default_context(), timeout=20)
    except Exception:
        raise MailboxError('Could not reach the mail server. Check your internet connection and try again.')
    try:
        m.login(c['address'], c['password'])
    except imaplib.IMAP4.error:
        raise MailboxError('Mailbox login failed. Check the email address and password.')
    return m


def connect(user, address, password):
    """Test the login, then save the mailbox (password encrypted)."""
    address = (address or '').strip()
    if not re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', address) or not password:
        raise MailboxError('Enter the mailbox email address and its password.')
    host = os.getenv('LEADS_IMAP_HOST', '').strip() or 'imap.hostinger.com'
    c = dict(address=address, password=password, host=host, port=_port())
    m = _connect(c)
    try:
        m.logout()
    except Exception:
        pass
    acc = MailboxAccount.get(user)
    acc.address, acc.host, acc.connected_at = address.lower(), host, timezone.now()
    acc.password_enc = _fernet().encrypt(password.encode()).decode()
    acc.save()


def disconnect(user):
    MailboxAccount.objects.filter(user=user).update(address='', password_enc='', host='', connected_at=None)


def status(user):
    c = config(user)
    return dict(connected=bool(c['address'] and c['password']), address=c['address'])


def drafts_folder(m):
    """The server's Drafts folder: the one flagged \\Drafts, else a folder called Drafts."""
    typ, rows = m.list()
    names = []
    for r in rows or []:
        line = r.decode('utf-8', 'ignore') if isinstance(r, bytes) else str(r)
        mt = re.match(r'\((?P<flags>[^)]*)\)\s+(?:"[^"]*"|NIL)\s+(?P<name>.+)$', line)
        if not mt:
            continue
        name = mt.group('name').strip().strip('"')
        names.append(name)
        if '\\drafts' in mt.group('flags').lower():
            return name
    for n in names:
        if n.lower().rstrip('/.').split('.')[-1].split('/')[-1] == 'drafts':
            return n
    return 'Drafts'


def build_message(email_obj, c):
    s = LeadSettings.get()
    msg = EmailMessage(policy=SMTP)
    msg['From'] = formataddr((s.sender_name, c['address']))
    if email_obj.to_email:
        msg['To'] = formataddr((email_obj.to_name, email_obj.to_email))
    msg['Subject'] = email_obj.subject
    msg['Date'] = formatdate(localtime=True)
    msg.set_content(email_obj.body)
    return msg.as_bytes()


def save_draft(email_obj, user):
    """Append the email to the Drafts folder of the mailbox. Returns the folder name."""
    c = config(user)
    if not (c['address'] and c['password']):
        raise MailboxError('The mailbox is not connected. Press "Connect to Hostinger" on the Outreach page.')
    m = _connect(c)
    try:
        folder = drafts_folder(m)
        typ, _ = m.append('"%s"' % folder.replace('"', ''), '\\Draft', imaplib.Time2Internaldate(time.time()), build_message(email_obj, c))
        if typ != 'OK':
            raise MailboxError('The mail server did not accept the draft.')
        return folder
    except imaplib.IMAP4.error:
        raise MailboxError('The mail server did not accept the draft.')
    finally:
        try:
            m.logout()
        except Exception:
            pass


def check(user):
    """Login test. Returns the Drafts folder name."""
    c = config(user)
    if not (c['address'] and c['password']):
        raise MailboxError('The mailbox is not connected. Press "Connect to Hostinger" on the Outreach page.')
    m = _connect(c)
    try:
        return drafts_folder(m)
    finally:
        try:
            m.logout()
        except Exception:
            pass
