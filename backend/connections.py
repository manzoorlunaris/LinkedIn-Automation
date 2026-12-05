"""Connection state for a project's LinkedIn destination (personal profile or company page).

Status values:
  not_connected        nothing saved
  saved                credentials saved but identity not verified yet (manual company setup)
  connected            verified identity, token valid, publish scope granted (or unknown for manual tokens)
  expired              access token expired and no refresh token available
  missing_permissions  token granted, but without the publishing scope
  mismatch             connection type differs from project type (never publishes)
"""
import logging
from datetime import timedelta
from django.conf import settings
from django.utils import timezone
from poster.services import linkedin_client as lc
from poster.services.encryption import encrypt_value, decrypt_value

logger = logging.getLogger('backend')

PUBLISH_SCOPE = {'personal': 'w_member_social', 'company': 'w_organization_social'}
STATUS_TEXT = {
    'not_connected': 'Not connected',
    'saved': 'Credentials saved, verification pending',
    'connected': 'Connected',
    'expired': 'Token expired, reconnect required',
    'missing_permissions': 'Connected without publishing permission',
    'mismatch': 'Connection type does not match project',
}


class ConnectionError_(Exception):
    pass


def scope_set(c):
    return set(c.scopes.replace(',', ' ').split())


def is_expired(c):
    return bool(c.token_expires_at and c.token_expires_at <= timezone.now())


def status(c, project_type):
    if not c or not c.token:
        return 'not_connected'
    if c.account_type != project_type:
        return 'mismatch'
    if is_expired(c) and not c.refresh_token:
        return 'expired'
    scopes = scope_set(c)
    if scopes and PUBLISH_SCOPE[project_type] not in scopes:
        return 'missing_permissions'
    if not c.verified:
        return 'saved'
    return 'connected'


def public(c, project):
    """API-safe view of a connection. Never includes tokens."""
    st = status(c, project.account_type)
    out = {'account_type': project.account_type, 'status': st, 'status_text': STATUS_TEXT[st], 'can_publish': st == 'connected',
           'required_scope': PUBLISH_SCOPE[project.account_type]}
    if not c:
        return out
    iso = lambda d: d.isoformat() if d else None
    out.update(name=c.name, organization_id=c.organization_id, url=c.url, configured=bool(c.token), verified=c.verified,
               revision=c.revision, auth_method=c.auth_method, member_id=c.member_id, author_urn=c.author_urn,
               picture_url=c.picture_url if c.picture_url.startswith('https://') else '', scopes=sorted(scope_set(c)),
               token_expires_at=iso(c.token_expires_at), connected_at=iso(c.connected_at), last_verified_at=iso(c.last_verified_at),
               last_publish_status=c.last_publish_status, last_publish_at=iso(c.last_publish_at), refreshable=bool(c.refresh_token),
               client_id=c.client_id, has_client_secret=bool(c.client_secret))
    return out


def app_credentials(c=None):
    """The LinkedIn app of this connection (entered in the frontend); the optional server default app otherwise."""
    if c is not None and c.client_id and c.client_secret:
        return c.client_id, decrypt_value(c.client_secret)
    cid, secret = getattr(settings, 'LINKEDIN_CLIENT_ID', ''), getattr(settings, 'LINKEDIN_CLIENT_SECRET', '')
    return (cid, secret) if cid and secret else (None, None)


def access_token(c):
    """Decrypted, usable access token. Refreshes it when expired and a refresh token exists."""
    if not is_expired(c):
        return decrypt_value(c.token)
    cid, secret = app_credentials(c)
    if not c.refresh_token or not cid:
        raise ConnectionError_('LinkedIn token expired. Reconnect the account.')
    try:
        data = lc.refresh_access_token(decrypt_value(c.refresh_token), cid, secret)
        c.token = encrypt_value(data['access_token'])
        if data.get('refresh_token'):
            c.refresh_token = encrypt_value(data['refresh_token'])
        c.token_expires_at = timezone.now() + timedelta(seconds=int(data.get('expires_in', 3600)))
        if data.get('scope'):
            c.scopes = ' '.join(sorted(set(str(data['scope']).replace(',', ' ').split())))[:500]
        c.save(update_fields=['token', 'refresh_token', 'token_expires_at', 'scopes'])
        return data['access_token']
    except Exception as e:
        logger.warning('LinkedIn token refresh failed for project %s: %s', c.project_id, type(e).__name__)
        # Drop the unusable refresh token so the scheduler does not retry it on every tick.
        c.refresh_token = ''
        c.save(update_fields=['refresh_token'])
        raise ConnectionError_('LinkedIn token expired and refresh failed. Reconnect the account.')
