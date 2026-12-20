"""LinkedIn OAuth 2.0 and manual-token connections for projects (personal profiles and company pages).

Reuses poster.services.linkedin_client (authorization URL, code exchange, userinfo, introspection)
and the existing Fernet encryption. Each connection carries its own LinkedIn app credentials,
entered in the frontend; LINKEDIN_CLIENT_ID/SECRET in .env are only an optional server default.
"""
import logging, re, secrets, time, uuid
import requests
from datetime import timedelta
from urllib.parse import quote, urlencode
from django.conf import settings
from django.http import HttpResponseRedirect
from django.utils import timezone
from rest_framework.decorators import api_view
from rest_framework.response import Response
from poster.services import linkedin_client as lc
from poster.services.encryption import encrypt_value, decrypt_value
from .models import Project, PageConnection
from .services import conn_for
from .serializers import ProjectSerializer
from .services import visible_projects, can_manage_connection, now
from . import connections as conn

logger = logging.getLogger('backend')
STATE_TTL = 600          # seconds between "Connect" and the LinkedIn callback
SELECTION_TTL = 900      # seconds to pick a company page after the callback
POSTING_ROLES = ('ADMINISTRATOR', 'CONTENT_ADMINISTRATOR')
CLIENT_ID_RE = re.compile(r'^[A-Za-z0-9_-]{6,100}$')
KNOWN_SCOPES = {'openid', 'profile', 'email', 'w_member_social', 'r_organization_admin', 'rw_organization_admin', 'w_organization_social', 'r_organization_social'}


class BadInput(Exception):
    pass


def read_app_credentials(data):
    """(client_id, client_secret) typed in the frontend, None when both are empty."""
    cid, secret = str(data.get('client_id', '')).strip(), str(data.get('client_secret', '')).strip()
    if not cid and not secret:
        return None
    if not CLIENT_ID_RE.fullmatch(cid) or not secret or len(secret) > 300:
        raise BadInput('Enter a valid LinkedIn Client ID and Client Secret (LinkedIn Developer Portal > your app > Auth).')
    return cid, secret


def requested_scopes(kind, data):
    if kind == 'personal':
        return settings.LINKEDIN_PERSONAL_SCOPES
    raw = list(dict.fromkeys(str(data.get('scopes', '')).replace(',', ' ').split()))
    if not raw:
        return settings.LINKEDIN_COMPANY_SCOPES
    if not set(raw) <= KNOWN_SCOPES or 'w_organization_social' not in raw or not {'r_organization_admin', 'rw_organization_admin'} & set(raw):
        raise BadInput('Company scopes must include w_organization_social and r_organization_admin or rw_organization_admin.')
    return ' '.join(raw)


def resolve_app(project, creds, user=None):
    """Credentials to use: typed ones, else the project's stored ones, else the optional server default."""
    if creds:
        return creds
    existing = conn_for(project, user) if project else None
    return conn.app_credentials(existing) if existing else conn.app_credentials()
DEFAULT_PROMPT = {
    'personal': 'Write useful, evidence-based LinkedIn content in my own first-person professional voice. Avoid invented claims.',
    'company': 'Write useful, evidence-based LinkedIn content. Avoid invented claims.',
}


def scopes_for(account_type):
    return settings.LINKEDIN_PERSONAL_SCOPES if account_type == 'personal' else settings.LINKEDIN_COMPANY_SCOPES


def done(result, project=None):
    q = {'linkedin': result}
    if project is not None:
        q['project'] = str(project.pk)
    return HttpResponseRedirect('/?' + urlencode(q))


def normalize_scopes(raw):
    return ' '.join(sorted(set(str(raw or '').replace(',', ' ').split())))[:500]


def new_project(user, account_type, name, description=''):
    s = ProjectSerializer(data={'name': (name or 'LinkedIn account')[:100], 'description': description, 'context': description,
                                'prompt': DEFAULT_PROMPT[account_type], 'account_type': account_type})
    s.is_valid(raise_exception=True)
    data = dict(s.validated_data); data.pop('account_type')
    pid = str(uuid.uuid4())
    return Project.objects.create(pk=pid, owner=user, account_type=account_type, payload=dict(data, id=pid, created=now()))


def target_project(user, project_id, account_type):
    """An existing project the user may (re)connect, or None. Raises ValueError when not allowed."""
    if not project_id:
        return None
    p = visible_projects(user).filter(pk=project_id).first()
    if not p or p.account_type != account_type or not can_manage_connection(user, p):
        raise ValueError('project')
    return p


@api_view(['GET'])
def config(request):
    cid, _ = conn.app_credentials()
    # 'configured' is kept for older clients: sign-in is always available with per-project credentials.
    return Response({'configured': True, 'default_app': bool(cid), 'redirect_uri': settings.LINKEDIN_REDIRECT_URI,
                     'personal_scopes': scopes_for('personal').split(), 'company_scopes': scopes_for('company').split()})


@api_view(['POST'])
def start(request):
    account_type = request.data.get('account_type')
    if account_type not in ('personal', 'company'):
        return Response({'detail': 'Choose personal or company.'}, status=400)
    project_id = str(request.data.get('project_id') or '')
    try:
        project = target_project(request.user, project_id, account_type)
    except Exception:
        return Response({'detail': 'You cannot connect a LinkedIn account to that project.'}, status=403)
    try:
        creds = read_app_credentials(request.data)
        scopes = requested_scopes(account_type, request.data)
    except BadInput as e:
        return Response({'detail': str(e)}, status=400)
    cid, secret = resolve_app(project, creds, request.user)
    if not cid:
        return Response({'detail': 'Enter your LinkedIn app Client ID and Client Secret.'}, status=400)
    existing = conn_for(project, request.user) if project else None
    if creds and project and (not existing or not existing.token):
        # Remember the app for retries (e.g. while Community Management approval is pending). No token yet.
        PageConnection.objects.update_or_create(project=project, user=request.user, defaults=dict(
            account_type=project.account_type, client_id=cid, client_secret=encrypt_value(secret),
            name=existing.name if existing else project.payload.get('name', '')[:150], token='',
            revision=existing.revision if existing else str(uuid.uuid4())))
    state = secrets.token_urlsafe(32)
    request.session['linkedin_oauth'] = {'state': state, 'type': account_type, 'project': project_id, 'user': request.user.pk, 'created': time.time(),
                                         'client_id': cid, 'client_secret': encrypt_value(secret)}
    return Response({'url': lc.build_authorization_url(state, cid, scopes)})


def callback(request):
    """Plain Django view: LinkedIn redirects the browser here (through the Vite proxy in development)."""
    if not request.user.is_authenticated:
        return done('signin_required')
    pending = request.session.pop('linkedin_oauth', None)
    state = request.GET.get('state', '')
    if not pending or pending.get('user') != request.user.pk or not state or not secrets.compare_digest(state, pending['state']) or time.time() - pending['created'] > STATE_TTL:
        return done('invalid_state')
    kind = pending['type']
    error = request.GET.get('error', '')
    if error:
        if error in ('user_cancelled_login', 'user_cancelled_authorize'):
            return done('denied')
        if error == 'unauthorized_scope_error':
            return done('company_permissions_pending' if kind == 'company' else 'permissions_unavailable')
        return done('failed')
    if not request.GET.get('code'):
        return done('failed')
    cid, secret = pending.get('client_id'), decrypt_value(pending.get('client_secret', ''))
    try:
        project = target_project(request.user, pending.get('project'), kind)
        token = lc.exchange_code_for_token(request.GET['code'], cid, secret)
        access = token['access_token']
    except Exception as e:
        logger.warning('LinkedIn OAuth exchange failed: %s', type(e).__name__)
        return done('failed')
    grant = {'token': encrypt_value(access), 'refresh': encrypt_value(token.get('refresh_token', '')),
             'expires_in': int(token.get('expires_in') or 0), 'scopes': normalize_scopes(token.get('scope')),
             'client_id': cid, 'client_secret': pending.get('client_secret', '')}
    if kind == 'personal':
        return personal_connected(request, project, access, grant)
    return company_authorized(request, project, access, grant)


def save_connection(project, grant, auth_method='oauth', verified=True, user=None, **fields):
    old = conn_for(project, user)
    same = old and old.token and old.account_type == fields['account_type'] and old.member_id == fields.get('member_id', '') and old.organization_id == fields.get('organization_id', '')
    app = {'client_id': grant['client_id'], 'client_secret': grant['client_secret']} if grant.get('client_id') else {}
    defaults = dict(fields, **app, token=grant['token'], refresh_token=grant['refresh'], scopes=grant['scopes'], auth_method=auth_method, verified=verified,
                    token_expires_at=timezone.now() + timedelta(seconds=grant['expires_in']) if grant['expires_in'] else None,
                    connected_at=timezone.now(), last_verified_at=timezone.now() if verified else None,
                    # Same destination keeps approvals valid; a new destination requires reapproval.
                    revision=old.revision if same else str(uuid.uuid4()))
    defaults.setdefault('organization_id', ''); defaults.setdefault('member_id', ''); defaults.setdefault('picture_url', '')
    c, _ = PageConnection.objects.update_or_create(project=project, user=user, defaults=defaults)
    return c


def personal_connected(request, project, access, grant):
    info = lc.LinkedInClient(access).get_userinfo()
    if not info or not info.get('sub'):
        return done('failed')
    project = save_personal(request.user, project, grant, info, 'oauth')
    return done('connected', project)


def save_personal(user, project, grant, info, method):
    member, name = str(info['sub'])[:100], str(info.get('name') or 'LinkedIn profile')[:150]
    picture = str(info.get('picture') or '')
    if project is None:  # reconnect the user's existing project for this member instead of duplicating it
        project = Project.objects.filter(owner=user, account_type='personal', pageconnection__member_id=member).first()
    if project is None:
        project = new_project(user, 'personal', name, f'Personal LinkedIn profile of {name}.')
    save_connection(project, grant, auth_method=method, user=user, account_type='personal', member_id=member, name=name,
                    picture_url=picture if picture.startswith('https://') and len(picture) <= 1000 else '', url='')
    return project


def company_authorized(request, project, access, grant):
    try:
        orgs = discover_organizations(access)
    except PermissionError:
        return done('company_permissions_pending')
    except Exception as e:
        logger.warning('LinkedIn organization discovery failed: %s', type(e).__name__)
        return done('failed')
    if not orgs:
        return done('no_organizations')
    request.session['linkedin_org_selection'] = dict(grant, orgs=orgs, project=str(project.pk) if project else '', user=request.user.pk, created=time.time())
    return done('select_organization', project)


def discover_organizations(token):
    """Organizations the member can post for (official organizationAcls API)."""
    from .pages import call, PageError
    try:
        r = call('GET', 'organizationAcls?q=roleAssignee&state=APPROVED&count=100', token).json()
    except PageError as e:
        if e.definitive:
            raise PermissionError(str(e))
        raise
    found = {}
    for el in r.get('elements', []):
        urn = el.get('organization') or el.get('organizationTarget') or ''
        oid = urn.rsplit(':', 1)[-1]
        if el.get('state', 'APPROVED') != 'APPROVED' or el.get('role') not in POSTING_ROLES or not oid.isdigit():
            continue
        found.setdefault(oid, {'id': oid, 'role': el['role'], 'name': f'Organization {oid}', 'vanity': '', 'url': ''})
    for oid, o in list(found.items())[:25]:
        try:  # best effort: name and page URL
            info = call('GET', 'organizations/' + oid, token).json()
            o['name'] = str(info.get('localizedName') or o['name'])[:150]
            o['vanity'] = str(info.get('vanityName') or '')[:100]
            o['url'] = f"https://www.linkedin.com/company/{quote(o['vanity'])}/" if o['vanity'] else ''
        except Exception:
            pass
    return list(found.values())


def pending_selection(request):
    p = request.session.get('linkedin_org_selection')
    if not p or p.get('user') != request.user.pk or time.time() - p['created'] > SELECTION_TTL:
        request.session.pop('linkedin_org_selection', None)
        return None
    return p


@api_view(['GET', 'POST', 'DELETE'])
def organizations(request):
    p = pending_selection(request)
    if request.method == 'DELETE':
        request.session.pop('linkedin_org_selection', None)
        return Response({})
    if not p:
        return Response({'detail': 'No pending company page selection. Connect again.'}, status=404)
    if request.method == 'GET':
        projects = [{'id': str(x.pk), 'name': x.payload.get('name', '')} for x in visible_projects(request.user).filter(account_type='company').order_by('-created') if can_manage_connection(request.user, x)]
        return Response({'organizations': p['orgs'], 'project_id': p['project'], 'projects': projects, 'scopes': p['scopes'].split()})
    org = next((o for o in p['orgs'] if o['id'] == str(request.data.get('organization_id', ''))), None)
    if not org:
        return Response({'detail': 'Choose one of the listed company pages.'}, status=400)
    try:
        project = target_project(request.user, str(request.data.get('project_id') or p['project'] or ''), 'company')
    except ValueError:
        return Response({'detail': 'You cannot connect a company page to that project.'}, status=403)
    if project is None:
        project = new_project(request.user, 'company', org['name'], f"LinkedIn company page {org['name']}.")
    save_connection(project, p, user=request.user, account_type='company', organization_id=org['id'], name=org['name'], url=org['url'])
    request.session.pop('linkedin_org_selection', None)
    return Response({'project_id': str(project.pk)})


@api_view(['POST'])
def manual(request):
    """Connect with an access token pasted in the frontend (personal profile or company page).

    The token is checked against LinkedIn before it is stored: introspection (when app credentials
    are known) for status, scopes and expiry; userinfo for personal identity; organization lookup for pages.
    """
    from .pages import call, PageError
    d = request.data
    kind = d.get('account_type')
    if kind not in ('personal', 'company'):
        return Response({'detail': 'Choose personal or company.'}, status=400)
    try:
        project = target_project(request.user, str(d.get('project_id') or ''), kind)
    except Exception:
        return Response({'detail': 'You cannot connect a LinkedIn account to that project.'}, status=403)
    token = str(d.get('access_token', '')).strip()
    if not token or len(token) > 4000 or any(ch.isspace() for ch in token):
        return Response({'detail': 'Paste a valid LinkedIn access token.'}, status=400)
    try:
        creds = read_app_credentials(d)
    except BadInput as e:
        return Response({'detail': str(e)}, status=400)
    org = str(d.get('organization_id', '')).strip().removeprefix('urn:li:organization:')
    if kind == 'company' and not re.fullmatch(r'[1-9][0-9]{0,19}', org):
        return Response({'detail': 'Enter the numeric organization ID (or urn:li:organization:ID) of the company page.'}, status=400)
    cid, secret = resolve_app(project, creds, request.user)
    grant = {'token': encrypt_value(token), 'refresh': '', 'expires_in': 0, 'scopes': '',
             'client_id': cid or '', 'client_secret': encrypt_value(secret) if cid else ''}
    if cid:
        try:
            info = lc.introspect_token(token, cid, secret)
        except requests.HTTPError:
            return Response({'detail': 'LinkedIn rejected the Client ID / Client Secret.'}, status=400)
        except Exception:
            return Response({'detail': 'Could not reach LinkedIn to check the token. Try again.'}, status=502)
        if not info.get('active'):
            return Response({'detail': 'This access token is not active for that LinkedIn app (expired, revoked or issued by another app).'}, status=400)
        grant['scopes'] = normalize_scopes(info.get('scope'))
        if info.get('expires_at'):
            grant['expires_in'] = max(1, int(info['expires_at'] - time.time()))
    if kind == 'personal':
        info = lc.LinkedInClient(token).get_userinfo()
        if not info or not info.get('sub'):
            return Response({'detail': 'LinkedIn did not accept this token for profile access. Personal tokens need openid, profile and w_member_social.'}, status=400)
        project = save_personal(request.user, project, grant, info, 'manual')
    else:
        name, url, verified = str(d.get('name', '')).strip()[:150], '', False
        try:  # identity check; read access alone does not prove posting permission
            res = call('GET', 'organizations/' + org, token).json()
            name, verified = str(res.get('localizedName') or name)[:150], True
            if res.get('vanityName'):
                url = f"https://www.linkedin.com/company/{quote(str(res['vanityName']))}/"
        except PageError:
            pass  # saved but unverified: API publishing stays blocked
        except Exception:
            return Response({'detail': 'Could not reach LinkedIn to check the page. Try again.'}, status=502)
        name = name or f'Organization {org}'
        if project is None:
            project = new_project(request.user, 'company', name, f'LinkedIn company page {name}.')
        save_connection(project, grant, auth_method='manual', verified=verified, user=request.user, account_type='company', organization_id=org, name=name, url=url)
    c = conn_for(project, request.user)
    return Response({'project_id': str(project.pk), 'connection': conn.public(c, project)})
