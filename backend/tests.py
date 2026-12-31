import json
from datetime import timedelta
from unittest.mock import patch, MagicMock
from urllib.parse import urlsplit, parse_qs
from cryptography.fernet import Fernet
from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient
from poster.services.encryption import encrypt_value, decrypt_value
from .models import Project, Draft, PageConnection
from . import cadence

KEY = Fernet.generate_key().decode()
LI = dict(FERNET_KEY=KEY, LINKEDIN_CLIENT_ID='client-id', LINKEDIN_CLIENT_SECRET='client-secret', PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
AI_POSTS = {'output': [{'content': [{'type': 'output_text', 'text': '{"posts":[{"title":"Test","text":"Content #tag","image_prompt":"idea"}]}'}]}]}


def resp(status=200, body=None, headers=None):
    r = MagicMock(); r.status_code = status; r.ok = 200 <= status < 300
    r.json.return_value = body or {}; r.headers = headers or {}; r.raise_for_status = MagicMock()
    return r


@override_settings(**LI)
class Base(TestCase):
    def setUp(self):
        self.manager = User.objects.create_user('manager', password='x', is_staff=True)
        self.alice = User.objects.create_user('alice', password='x')
        self.bob = User.objects.create_user('bob', password='x')
        self.client = self.as_user(self.manager)
        self.project = Project.objects.get(payload__name='FahrQube')

    def as_user(self, user):
        c = APIClient(); c.force_login(user); return c

    def personal_project(self, owner, name='Alice Profile', member='m-alice', token='ALICE-TOKEN', scopes='openid profile w_member_social', **kw):
        p = Project.objects.create(owner=owner, account_type='personal', payload={'name': name, 'description': '', 'topics': 'Leadership', 'context': 'Alice is a CTO.', 'prompt': 'ALICE PROMPT', 'sources': '', 'web_search': False, 'brand': 'Alice personal style', 'color': '#112233', 'audience': 'CTOs', 'tone': 'Warm'})
        p.payload['id'] = str(p.pk); p.save()
        PageConnection.objects.create(project=p, account_type='personal', auth_method='oauth', name=name, member_id=member, token=encrypt_value(token), scopes=scopes, verified=True, revision='rev-p', **kw)
        return p

    def company_connection(self, project=None, token='ORG-TOKEN', scopes='r_organization_admin w_organization_social', **kw):
        return PageConnection.objects.create(project=project or self.project, account_type='company', auth_method='oauth', name='FahrQube', organization_id='555', token=encrypt_value(token), scopes=scopes, verified=True, revision='rev-c', **kw)

    def approved_draft(self, project, text='Approved text', image=False, status='Approved', revision=None):
        d = Draft(project=project)
        rev = revision if revision is not None else PageConnection.objects.get(project=project).revision
        d.payload = dict(id=str(d.id), project_id=str(project.pk), title='T', text=text, image_prompt='', image_url=f'/images/{d.id}.png' if image else '', sources=[], status=status, created=timezone.now().isoformat(), updated=timezone.now().isoformat(), scheduled_at=None, page_revision=rev)
        d.save(); return d


class ContentTests(Base):
    """Original tests, now signed in (the API requires authentication)."""
    def test_seed_and_project_creation(self):
        self.assertEqual(self.client.get('/api/projects').status_code, 200)
        r = self.client.post('/api/projects', {'name': 'Test'}, format='json')
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.json()['account_type'], 'company')

    def test_anonymous_rejected(self):
        self.assertIn(APIClient().get('/api/projects').status_code, (401, 403))

    @patch('backend.services.ai')
    def test_workflow(self, ai):
        ai.return_value = AI_POSTS
        r = self.client.post(f'/api/projects/{self.project.pk}/generate', {}, format='json')
        self.assertEqual(r.status_code, 201)
        url = '/api/drafts/' + r.json()[0]['id']
        self.assertEqual(self.client.post(url + '/transition', {'status': 'Approved'}, format='json').status_code, 409)
        for status in ['Review', 'Approved']:
            self.assertEqual(self.client.post(url + '/transition', {'status': status}, format='json').status_code, 200)
        r = self.client.put(url, {'title': 'Updated', 'text': 'Updated content'}, format='json')
        self.assertEqual(r.json()['status'], 'Draft')


class ProjectTypeTests(Base):
    def test_seeded_company_projects_intact(self):
        names = sorted(p.payload['name'] for p in Project.objects.filter(account_type='company', owner=None))
        self.assertEqual(names, ['FahrQube', 'Jurbyte', 'LunarisFlow'])

    def test_create_personal_and_type_immutable(self):
        r = self.client.post('/api/projects', {'name': 'Me', 'account_type': 'personal', 'audience': 'Founders', 'tone': 'Direct'}, format='json')
        self.assertEqual(r.status_code, 201)
        pid = r.json()['id']
        self.assertEqual(r.json()['account_type'], 'personal')
        r = self.client.put(f'/api/projects/{pid}', {'name': 'Me 2', 'account_type': 'company'}, format='json')
        self.assertEqual(r.json()['account_type'], 'personal')
        self.assertEqual(Project.objects.get(pk=pid).account_type, 'personal')
        self.assertNotIn('account_type', Project.objects.get(pk=pid).payload)

    def test_invalid_account_type(self):
        self.assertEqual(self.client.post('/api/projects', {'name': 'X', 'account_type': 'group'}, format='json').status_code, 400)

    def test_update_preserves_cadence(self):
        self.project.payload['cadence'] = {'interval': 1}; self.project.save()
        self.client.put(f'/api/projects/{self.project.pk}', {'name': 'FahrQube', 'prompt': 'New'}, format='json')
        p = Project.objects.get(pk=self.project.pk).payload
        self.assertEqual(p['cadence'], {'interval': 1}); self.assertEqual(p['prompt'], 'New')


class IsolationAndOwnershipTests(Base):
    def test_other_user_cannot_access_personal_project(self):
        p = self.personal_project(self.alice)
        d = self.approved_draft(p)
        bob = self.as_user(self.bob)
        self.assertNotIn(str(p.pk), [x['id'] for x in bob.get('/api/projects').json()])
        for url in [f'/api/projects/{p.pk}', f'/api/projects/{p.pk}/page', f'/api/projects/{p.pk}/cadence', f'/api/drafts/{d.pk}']:
            self.assertEqual(bob.get(url).status_code, 404, url)
        self.assertEqual(bob.post(f'/api/projects/{p.pk}/generate', {}, format='json').status_code, 404)
        self.assertEqual(bob.post(f'/api/drafts/{d.pk}/publish').status_code, 404)
        self.assertEqual(bob.post(f'/api/drafts/{d.pk}/transition', {'status': 'Review'}, format='json').status_code, 404)
        self.assertEqual(bob.delete(f'/api/projects/{p.pk}/page').status_code, 404)
        self.assertNotIn(str(d.pk), [x['id'] for x in bob.get('/api/drafts').json()])
        self.assertTrue(PageConnection.objects.filter(project=p).exists())

    def test_owner_and_manager_access(self):
        p = self.personal_project(self.alice)
        self.assertIn(str(p.pk), [x['id'] for x in self.as_user(self.alice).get('/api/projects').json()])
        self.assertEqual(self.client.get(f'/api/projects/{p.pk}').status_code, 200)  # staff manager approves content
        # ...but only the owner manages the connection credentials.
        self.assertEqual(self.client.delete(f'/api/projects/{p.pk}/page').status_code, 403)

    def test_shared_seed_projects_visible_to_all(self):
        self.assertEqual(len([p for p in self.as_user(self.bob).get('/api/projects').json() if p['name'] in ('FahrQube', 'Jurbyte', 'LunarisFlow')]), 3)

    def test_tokens_never_returned(self):
        p = self.personal_project(self.alice, token='SECRET-ALICE')
        self.company_connection(token='SECRET-ORG', refresh_token=encrypt_value('SECRET-REFRESH'))
        alice = self.as_user(self.alice)
        blobs = [alice.get('/api/projects').content, alice.get(f'/api/projects/{p.pk}/page').content,
                 self.client.get(f'/api/projects/{self.project.pk}/page').content, self.client.get('/api/linkedin/oauth/config').content]
        for b in blobs:
            for secret in (b'SECRET', b'client-secret', b'gAAAA'):
                self.assertNotIn(secret, b)

    @patch('backend.services.ai')
    def test_generation_uses_only_own_project_config(self, ai):
        ai.return_value = AI_POSTS
        p = self.personal_project(self.alice)
        jur = Project.objects.get(payload__name='Jurbyte')
        jur.payload.update(prompt='JURBYTE PROMPT', context='Legal tech context', brand='Jurbyte purple'); jur.save()
        self.as_user(self.alice).post(f'/api/projects/{p.pk}/generate', {}, format='json')
        a = ai.call_args[0][1]
        self.client.post(f'/api/projects/{jur.pk}/generate', {}, format='json')
        j = ai.call_args[0][1]
        self.assertIn('ALICE PROMPT', a['instructions']); self.assertIn('PERSONAL PROFILE', a['instructions'])
        self.assertIn('CTOs', a['instructions']); self.assertIn('Warm', a['instructions'])
        self.assertNotIn('JURBYTE', a['instructions'] + a['input']); self.assertNotIn('Jurbyte purple', a['input'])
        self.assertIn('JURBYTE PROMPT', j['instructions']); self.assertIn('COMPANY PAGE', j['instructions'])
        self.assertNotIn('ALICE', j['instructions'] + j['input'])
        self.assertNotIn('cadence', a['input'])
        self.assertEqual(Draft.objects.filter(project=p).count(), 1)
        self.assertEqual(Draft.objects.filter(project=jur).count(), 1)

    @patch('backend.services.gemini_image', return_value=b'PNG')
    @patch('backend.services.ai')
    def test_image_prompt_uses_project_branding(self, ai, gem):
        ai.side_effect = [AI_POSTS]
        p = self.personal_project(self.alice)
        alice = self.as_user(self.alice)
        d = alice.post(f'/api/projects/{p.pk}/generate', {}, format='json').json()[0]
        r = alice.post(f"/api/drafts/{d['id']}/image")
        self.assertEqual(r.status_code, 200)
        prompt = gem.call_args[0][0]
        self.assertIn('Project image prompt: Alice personal style', prompt); self.assertIn('#112233', prompt)
        r = alice.delete(f"/api/drafts/{d['id']}/image")
        self.assertEqual(r.json()['image_url'], ''); self.assertEqual(r.json()['status'], 'Draft')


@override_settings(**LI)
class OAuthTests(Base):
    def start(self, client, kind, project=''):
        r = client.post('/api/linkedin/oauth/start', {'account_type': kind, 'project_id': project}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        q = parse_qs(urlsplit(r.json()['url']).query)
        return q

    def test_config_and_unconfigured(self):
        self.assertTrue(self.client.get('/api/linkedin/oauth/config').json()['default_app'])
        with override_settings(LINKEDIN_CLIENT_ID=''):
            r = self.client.post('/api/linkedin/oauth/start', {'account_type': 'personal'}, format='json')
            self.assertEqual(r.status_code, 400); self.assertIn('Client ID', r.json()['detail'])
        self.assertEqual(self.client.post('/api/linkedin/oauth/start', {'account_type': 'x'}, format='json').status_code, 400)

    def test_scopes_per_type(self):
        q = self.start(self.client, 'personal')
        self.assertEqual(q['scope'][0], 'openid profile w_member_social'); self.assertEqual(q['client_id'][0], 'client-id')
        q = self.start(self.client, 'company')
        self.assertIn('w_organization_social', q['scope'][0]); self.assertNotIn('w_member_social', q['scope'][0])

    def test_state_validation(self):
        alice = self.as_user(self.alice)
        r = alice.get('/api/linkedin/callback?code=x&state=forged')
        self.assertEqual(r['Location'], '/?linkedin=invalid_state')
        q = self.start(alice, 'personal')
        self.assertEqual(alice.get('/api/linkedin/callback?code=x&state=wrong')['Location'], '/?linkedin=invalid_state')
        # state is single use
        self.assertEqual(alice.get(f"/api/linkedin/callback?code=x&state={q['state'][0]}")['Location'], '/?linkedin=invalid_state')
        self.assertEqual(APIClient().get('/api/linkedin/callback?code=x&state=y')['Location'], '/?linkedin=signin_required')

    def test_denied_and_pending_errors(self):
        alice = self.as_user(self.alice)
        q = self.start(alice, 'personal')
        self.assertEqual(alice.get(f"/api/linkedin/callback?error=user_cancelled_authorize&state={q['state'][0]}")['Location'], '/?linkedin=denied')
        q = self.start(alice, 'company')
        self.assertEqual(alice.get(f"/api/linkedin/callback?error=unauthorized_scope_error&state={q['state'][0]}")['Location'], '/?linkedin=company_permissions_pending')
        self.assertFalse(PageConnection.objects.exists())

    @patch('poster.services.linkedin_client.LinkedInClient.get_userinfo')
    @patch('poster.services.linkedin_client.exchange_code_for_token')
    def test_personal_connect_creates_project(self, exchange, info):
        exchange.return_value = {'access_token': 'NEW-ACCESS', 'expires_in': 5184000, 'refresh_token': 'NEW-REFRESH', 'scope': 'openid,profile,w_member_social'}
        info.return_value = {'sub': 'abc123', 'name': 'Alice Example', 'picture': 'https://media.licdn.com/a.jpg'}
        alice = self.as_user(self.alice)
        q = self.start(alice, 'personal')
        r = alice.get(f"/api/linkedin/callback?code=CODE&state={q['state'][0]}")
        p = Project.objects.get(owner=self.alice, account_type='personal')
        self.assertEqual(r['Location'], f'/?linkedin=connected&project={p.pk}')
        self.assertEqual(exchange.call_args[0][:3], ('CODE', 'client-id', 'client-secret'))
        c = PageConnection.objects.get(project=p)
        self.assertEqual((c.account_type, c.member_id, c.author_urn), ('personal', 'abc123', 'urn:li:person:abc123'))
        self.assertNotIn('NEW-ACCESS', c.token); self.assertEqual(decrypt_value(c.token), 'NEW-ACCESS')
        self.assertEqual(decrypt_value(c.refresh_token), 'NEW-REFRESH')
        page = alice.get(f'/api/projects/{p.pk}/page').json()
        self.assertEqual(page['status'], 'connected'); self.assertTrue(page['can_publish']); self.assertEqual(page['name'], 'Alice Example')
        self.assertEqual(page['picture_url'], 'https://media.licdn.com/a.jpg')
        # Reconnecting the same member reuses the project and keeps approvals valid
        rev = c.revision
        q = self.start(alice, 'personal')
        alice.get(f"/api/linkedin/callback?code=CODE2&state={q['state'][0]}")
        self.assertEqual(Project.objects.filter(owner=self.alice, account_type='personal').count(), 1)
        self.assertEqual(PageConnection.objects.get(project=p).revision, rev)

    @patch('poster.services.linkedin_client.exchange_code_for_token', side_effect=Exception('boom'))
    def test_exchange_failure(self, exchange):
        alice = self.as_user(self.alice)
        q = self.start(alice, 'personal')
        self.assertEqual(alice.get(f"/api/linkedin/callback?code=C&state={q['state'][0]}")['Location'], '/?linkedin=failed')

    def test_cannot_connect_into_foreign_or_wrong_type_project(self):
        p = self.personal_project(self.alice)
        r = self.as_user(self.bob).post('/api/linkedin/oauth/start', {'account_type': 'personal', 'project_id': str(p.pk)}, format='json')
        self.assertEqual(r.status_code, 403)
        r = self.client.post('/api/linkedin/oauth/start', {'account_type': 'personal', 'project_id': str(self.project.pk)}, format='json')
        self.assertEqual(r.status_code, 403)

    @patch('backend.pages.requests.request')
    @patch('poster.services.linkedin_client.exchange_code_for_token')
    def test_company_connect_with_org_selection(self, exchange, req):
        exchange.return_value = {'access_token': 'ORG-ACCESS', 'expires_in': 3600, 'scope': 'r_organization_admin,w_organization_social'}
        acl = {'elements': [{'role': 'ADMINISTRATOR', 'state': 'APPROVED', 'organization': 'urn:li:organization:777'},
                            {'role': 'ANALYST', 'state': 'APPROVED', 'organization': 'urn:li:organization:888'},
                            {'role': 'CONTENT_ADMINISTRATOR', 'state': 'APPROVED', 'organizationTarget': 'urn:li:organization:999'}]}
        def fake(method, url, **kw):
            if 'organizationAcls' in url:
                self.assertIn('q=roleAssignee', url); return resp(200, acl)
            oid = url.rsplit('/', 1)[-1]
            return resp(200, {'localizedName': f'Org {oid}', 'vanityName': f'org{oid}'})
        req.side_effect = fake
        q = self.start(self.client, 'company')
        r = self.client.get(f"/api/linkedin/callback?code=C&state={q['state'][0]}")
        self.assertEqual(r['Location'], '/?linkedin=select_organization')
        sel = self.client.get('/api/linkedin/organizations').json()
        self.assertEqual([o['id'] for o in sel['organizations']], ['777', '999'])
        self.assertNotIn(b'ORG-ACCESS', self.client.get('/api/linkedin/organizations').content)
        self.assertIn('FahrQube', [x['name'] for x in sel['projects']])
        self.assertEqual(self.client.post('/api/linkedin/organizations', {'organization_id': '888'}, format='json').status_code, 400)
        r = self.client.post('/api/linkedin/organizations', {'organization_id': '777', 'project_id': str(self.project.pk)}, format='json')
        self.assertEqual(r.json()['project_id'], str(self.project.pk))
        c = PageConnection.objects.get(project=self.project)
        self.assertEqual((c.account_type, c.organization_id, c.author_urn, c.url), ('company', '777', 'urn:li:organization:777', 'https://www.linkedin.com/company/org777/'))
        self.assertEqual(self.client.get(f'/api/projects/{self.project.pk}/page').json()['status'], 'connected')
        self.assertEqual(self.client.get('/api/linkedin/organizations').status_code, 404)  # selection consumed

    @patch('backend.pages.requests.request')
    @patch('poster.services.linkedin_client.exchange_code_for_token')
    def test_company_new_project_and_missing_permissions(self, exchange, req):
        exchange.return_value = {'access_token': 'A', 'expires_in': 3600, 'scope': 'r_organization_admin'}
        req.side_effect = lambda m, url, **k: resp(200, {'elements': [{'role': 'ADMINISTRATOR', 'state': 'APPROVED', 'organization': 'urn:li:organization:42'}]} if 'Acls' in url else {'localizedName': 'NewCo'})
        alice = self.as_user(self.alice)
        q = self.start(alice, 'company')
        alice.get(f"/api/linkedin/callback?code=C&state={q['state'][0]}")
        pid = alice.post('/api/linkedin/organizations', {'organization_id': '42'}, format='json').json()['project_id']
        p = Project.objects.get(pk=pid)
        self.assertEqual((p.account_type, p.owner, p.payload['name']), ('company', self.alice, 'NewCo'))
        page = alice.get(f'/api/projects/{pid}/page').json()
        self.assertEqual(page['status'], 'missing_permissions'); self.assertFalse(page['can_publish'])

    @patch('backend.pages.requests.request', return_value=resp(403))
    @patch('poster.services.linkedin_client.exchange_code_for_token', return_value={'access_token': 'A', 'expires_in': 60})
    def test_company_discovery_forbidden_is_pending(self, exchange, req):
        q = self.start(self.client, 'company')
        self.assertEqual(self.client.get(f"/api/linkedin/callback?code=C&state={q['state'][0]}")['Location'], '/?linkedin=company_permissions_pending')
        self.assertFalse(PageConnection.objects.exists())

    @patch('backend.pages.requests.request', return_value=resp(200, {'elements': []}))
    @patch('poster.services.linkedin_client.exchange_code_for_token', return_value={'access_token': 'A', 'expires_in': 60})
    def test_company_no_organizations(self, exchange, req):
        q = self.start(self.client, 'company')
        self.assertEqual(self.client.get(f"/api/linkedin/callback?code=C&state={q['state'][0]}")['Location'], '/?linkedin=no_organizations')


class ConnectionStatusTests(Base):
    def status(self, project):
        return self.client.get(f'/api/projects/{project.pk}/page').json()

    def test_not_connected(self):
        s = self.status(Project.objects.get(payload__name='Jurbyte'))
        self.assertEqual(s['status'], 'not_connected'); self.assertFalse(s['can_publish'])

    def test_manual_company_saved_then_verified(self):
        r = self.client.put(f'/api/projects/{self.project.pk}/page', {'name': 'FahrQube', 'organization_id': 'urn:li:organization:123', 'token': 'MANUAL'}, format='json')
        self.assertEqual(r.json()['status'], 'saved')
        with patch('backend.pages.requests.request', return_value=resp(200, {'localizedName': 'FahrQube GmbH'})):
            r = self.client.post(f'/api/projects/{self.project.pk}/page')
        self.assertEqual(r.json()['status'], 'connected'); self.assertEqual(r.json()['name'], 'FahrQube GmbH')
        with patch('backend.pages.requests.request', return_value=resp(403)):
            self.client.put(f'/api/projects/{self.project.pk}/page', {'name': 'FahrQube', 'organization_id': '123'}, format='json')
            r = self.client.post(f'/api/projects/{self.project.pk}/page')
        self.assertEqual(r.status_code, 400)

    def test_manual_rejected_for_personal(self):
        p = self.personal_project(self.alice)
        r = self.as_user(self.alice).put(f'/api/projects/{p.pk}/page', {'name': 'x', 'organization_id': '1', 'token': 't'}, format='json')
        self.assertEqual(r.status_code, 400)

    def test_expired_and_refresh(self):
        c = self.company_connection(token_expires_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(self.status(self.project)['status'], 'expired')
        c.refresh_token = encrypt_value('R'); c.save()
        self.assertEqual(self.status(self.project)['status'], 'connected')
        from backend import connections
        with patch('poster.services.linkedin_client.refresh_access_token', return_value={'access_token': 'FRESH', 'expires_in': 3600}) as rf:
            self.assertEqual(connections.access_token(c), 'FRESH')
            self.assertEqual(rf.call_args[0], ('R', 'client-id', 'client-secret'))
        c.token_expires_at = timezone.now() - timedelta(minutes=1); c.save()
        with patch('poster.services.linkedin_client.refresh_access_token', side_effect=Exception('no')):
            with self.assertRaises(connections.ConnectionError_):
                connections.access_token(c)
        self.assertEqual(self.status(self.project)['status'], 'expired')

    def test_disconnect(self):
        self.company_connection()
        r = self.client.delete(f'/api/projects/{self.project.pk}/page')
        self.assertEqual(r.json()['status'], 'not_connected'); self.assertFalse(PageConnection.objects.exists())

    @patch('poster.services.linkedin_client.LinkedInClient.get_userinfo')
    def test_verify_personal(self, info):
        p = self.personal_project(self.alice)
        info.return_value = {'sub': 'someone-else'}
        self.assertEqual(self.as_user(self.alice).post(f'/api/projects/{p.pk}/page').status_code, 400)
        info.return_value = {'sub': 'm-alice', 'name': 'Alice'}
        self.assertEqual(self.as_user(self.alice).post(f'/api/projects/{p.pk}/page').json()['status'], 'connected')


class PublishingTests(Base):
    @patch('poster.services.linkedin_client.LinkedInClient.publish_post', return_value=(True, 'urn:li:share:1'))
    @patch('poster.services.linkedin_client.LinkedInClient.get_user_urn', return_value='m-alice')
    def test_personal_publish_now(self, urn, post):
        p = self.personal_project(self.alice)
        d = self.approved_draft(p)
        r = self.as_user(self.alice).post(f'/api/drafts/{d.pk}/publish')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual((r.json()['status'], r.json()['linkedin_author'], r.json()['linkedin_post_urn']), ('Published', 'urn:li:person:m-alice', 'urn:li:share:1'))
        self.assertEqual(post.call_args[0], ('Approved text', None))
        self.assertIn('Published', PageConnection.objects.get(project=p).last_publish_status)

    @patch('poster.services.linkedin_client.LinkedInClient.publish_post')
    @patch('poster.services.linkedin_client.LinkedInClient.get_user_urn', return_value='m-intruder')
    def test_personal_identity_mismatch_is_definitive(self, urn, post):
        p = self.personal_project(self.alice)
        d = self.approved_draft(p)
        r = self.as_user(self.alice).post(f'/api/drafts/{d.pk}/publish')
        self.assertEqual(r.status_code, 409); post.assert_not_called()
        data = Draft.objects.get(pk=d.pk).payload
        self.assertEqual(data['status'], 'Approved'); self.assertIn('mismatch', data['publish_error'])

    @patch('poster.services.linkedin_client.LinkedInClient.publish_post', side_effect=TimeoutError())
    @patch('poster.services.linkedin_client.LinkedInClient.get_user_urn', return_value='m-alice')
    def test_personal_timeout_locks_publishing(self, urn, post):
        p = self.personal_project(self.alice)
        d = self.approved_draft(p)
        self.assertEqual(self.as_user(self.alice).post(f'/api/drafts/{d.pk}/publish').status_code, 409)
        self.assertEqual(Draft.objects.get(pk=d.pk).payload['status'], 'Publishing')

    def test_unapproved_and_stale_approval_blocked(self):
        self.company_connection()
        for status in ('Draft', 'Review'):
            d = self.approved_draft(self.project, status=status)
            self.assertEqual(self.client.post(f'/api/drafts/{d.pk}/publish').status_code, 409)
            self.assertEqual(Draft.objects.get(pk=d.pk).payload['status'], status)
        d = self.approved_draft(self.project, revision='old-destination')
        r = self.client.post(f'/api/drafts/{d.pk}/publish')
        self.assertEqual(r.status_code, 409); self.assertIn('Reapprove', r.json()['detail'])

    def test_missing_permission_and_expired_block_api_publish(self):
        c = self.company_connection(scopes='r_organization_admin')
        d = self.approved_draft(self.project)
        with patch('backend.pages.requests.request') as req:
            r = self.client.post(f'/api/drafts/{d.pk}/publish'); req.assert_not_called()
        self.assertIn('w_organization_social', r.json()['detail'])
        c.scopes = ''; c.token_expires_at = timezone.now() - timedelta(days=1); c.save()
        self.assertIn('expired', self.client.post(f'/api/drafts/{d.pk}/publish').json()['detail'])
        self.assertEqual(Draft.objects.get(pk=d.pk).payload['status'], 'Approved')

    def test_type_mismatch_never_publishes(self):
        p = self.personal_project(self.alice)
        PageConnection.objects.filter(project=p).update(account_type='company', organization_id='555')
        d = self.approved_draft(p)
        with patch('backend.pages.requests.request') as req, patch('poster.services.linkedin_client.LinkedInClient.publish_post') as post:
            self.assertEqual(self.as_user(self.alice).post(f'/api/drafts/{d.pk}/publish').status_code, 409)
            req.assert_not_called(); post.assert_not_called()

    @patch('backend.pages.requests.put')
    @patch('backend.pages.requests.request')
    def test_company_request_construction_with_image(self, req, put, ):
        from django.conf import settings
        self.company_connection()
        d = self.approved_draft(self.project, image=True)
        settings.MEDIA_ROOT.mkdir(parents=True, exist_ok=True)
        img = settings.MEDIA_ROOT / f'{d.pk}.png'; img.write_bytes(b'PNG')
        calls = []
        def fake(method, url, **kw):
            calls.append((method, url, kw))
            if 'initializeUpload' in url: return resp(200, {'value': {'uploadUrl': 'https://upload', 'image': 'urn:li:image:9'}})
            if '/images/' in url: return resp(200, {'status': 'AVAILABLE'})
            return resp(201, {}, {'x-restli-id': 'urn:li:share:77'})
        req.side_effect = fake
        put.return_value = resp(201)
        try:
            r = self.client.post(f'/api/drafts/{d.pk}/publish')
        finally:
            img.unlink(missing_ok=True)
        self.assertEqual(r.json()['status'], 'Published')
        method, url, kw = calls[-1]
        self.assertEqual((method, url), ('POST', 'https://api.linkedin.com/rest/posts'))
        body = kw['json']
        self.assertEqual(body['author'], 'urn:li:organization:555'); self.assertEqual(body['commentary'], 'Approved text')
        self.assertEqual(body['content']['media']['id'], 'urn:li:image:9')
        self.assertEqual(calls[0][2]['json'], {'initializeUploadRequest': {'owner': 'urn:li:organization:555'}})
        self.assertEqual(calls[0][2]['headers']['Authorization'], 'Bearer ORG-TOKEN')
        self.assertIn('LinkedIn-Version', calls[0][2]['headers'])

    @patch('backend.pages.requests.request', return_value=resp(403))
    def test_company_403_returns_to_approved(self, req):
        self.company_connection()
        d = self.approved_draft(self.project, status='Scheduled')
        self.assertEqual(self.client.post(f'/api/drafts/{d.pk}/publish').status_code, 409)
        data = Draft.objects.get(pk=d.pk).payload
        self.assertEqual(data['status'], 'Approved'); self.assertIsNone(data['scheduled_at'])

    def test_tokens_not_mixed_between_projects(self):
        a = self.personal_project(self.alice, token='TOKEN-A', member='m-a')
        b = self.personal_project(self.bob, name='Bob', token='TOKEN-B', member='m-b')
        da, db = self.approved_draft(a), self.approved_draft(b)
        seen = []
        def client_init(self_, token):
            seen.append(token); self_.access_token = token; self_.headers = {}
        with patch('poster.services.linkedin_client.LinkedInClient.__init__', client_init), \
             patch('poster.services.linkedin_client.LinkedInClient.get_user_urn', side_effect=['m-a', 'm-b']), \
             patch('poster.services.linkedin_client.LinkedInClient.publish_post', return_value=(True, 'urn:li:share:x')):
            self.as_user(self.alice).post(f'/api/drafts/{da.pk}/publish')
            self.as_user(self.bob).post(f'/api/drafts/{db.pk}/publish')
        self.assertEqual(seen, ['TOKEN-A', 'TOKEN-B'])
        self.assertEqual(Draft.objects.get(pk=da.pk).payload['linkedin_author'], 'urn:li:person:m-a')
        self.assertEqual(Draft.objects.get(pk=db.pk).payload['linkedin_author'], 'urn:li:person:m-b')


class SchedulerTests(Base):
    def test_scheduled_publish(self):
        p = self.personal_project(self.alice)
        d = self.approved_draft(p, status='Scheduled')
        d.payload['scheduled_at'] = (timezone.now() - timedelta(minutes=1)).isoformat(); d.save()
        with patch('poster.services.linkedin_client.LinkedInClient.get_user_urn', return_value='m-alice'), \
             patch('poster.services.linkedin_client.LinkedInClient.publish_post', return_value=(True, 'urn:li:share:5')):
            cadence.tick()
        self.assertEqual(Draft.objects.get(pk=d.pk).payload['status'], 'Published')

    def test_scheduled_expired_not_published(self):
        p = self.personal_project(self.alice, token_expires_at=timezone.now() - timedelta(days=1))
        d = self.approved_draft(p, status='Scheduled')
        d.payload['scheduled_at'] = (timezone.now() - timedelta(minutes=1)).isoformat(); d.save()
        with patch('poster.services.linkedin_client.LinkedInClient.publish_post') as post:
            cadence.tick(); post.assert_not_called()
        data = Draft.objects.get(pk=d.pk).payload
        self.assertEqual(data['status'], 'Scheduled'); self.assertIn('expired', data['publish_error'])

    def test_schedule_transition(self):
        self.company_connection()
        d = self.approved_draft(self.project)
        url = f'/api/drafts/{d.pk}/transition'
        self.assertEqual(self.client.post(url, {'status': 'Scheduled', 'scheduled_at': '2020-01-01T00:00:00+00:00'}, format='json').status_code, 400)
        future = (timezone.now() + timedelta(days=1)).isoformat()
        self.assertEqual(self.client.post(url, {'status': 'Scheduled', 'scheduled_at': future}, format='json').json()['status'], 'Scheduled')

    @patch('backend.services.ai', return_value=AI_POSTS)
    def test_recurring_generates_but_never_publishes_unapproved(self, ai):
        p = self.personal_project(self.alice)
        alice = self.as_user(self.alice)
        r = alice.put(f'/api/projects/{p.pk}/cadence', {'interval': 2, 'times': '09:00, 17:30', 'timezone': 'Asia/Karachi', 'enabled': True, 'generate': True, 'image': False}, format='json')
        self.assertEqual(r.status_code, 200); self.assertEqual(r.json()['times'], ['09:00', '17:30'])
        self.assertEqual(self.as_user(self.bob).get(f'/api/projects/{p.pk}/cadence').status_code, 404)
        p.refresh_from_db(); p.payload['cadence']['next_run'] = (timezone.now() - timedelta(minutes=1)).isoformat(); p.save()
        with patch('poster.services.linkedin_client.LinkedInClient.publish_post') as post:
            cadence.tick(); post.assert_not_called()
        self.assertEqual([d.payload['status'] for d in Draft.objects.filter(project=p)], ['Draft'])
        # Approved content is published in the next slot
        d = self.approved_draft(p)
        p.refresh_from_db(); p.payload['cadence']['next_run'] = (timezone.now() - timedelta(minutes=1)).isoformat(); p.save()
        with patch('poster.services.linkedin_client.LinkedInClient.get_user_urn', return_value='m-alice'), \
             patch('poster.services.linkedin_client.LinkedInClient.publish_post', return_value=(True, 'urn:li:share:6')):
            cadence.tick()
        self.assertEqual(Draft.objects.get(pk=d.pk).payload['status'], 'Published')

    def test_run_scheduler_once(self):
        call_command('run_scheduler', '--once')


class ApprovalTests(Base):
    @patch('backend.services.ai', return_value=AI_POSTS)
    def test_non_staff_cannot_approve_and_edits_reset(self, ai):
        p = self.personal_project(self.alice)
        alice = self.as_user(self.alice)
        d = alice.post(f'/api/projects/{p.pk}/generate', {'image': False}, format='json').json()[0]
        url = f"/api/drafts/{d['id']}"
        alice.post(url + '/transition', {'status': 'Review'}, format='json')
        self.assertEqual(alice.post(url + '/transition', {'status': 'Approved'}, format='json').status_code, 403)
        r = self.client.post(url + '/transition', {'status': 'Approved'}, format='json')
        self.assertEqual(r.json()['page_revision'], 'rev-p')
        self.assertEqual(alice.put(url, {'title': 'Hook', 'text': 'Edited #new'}, format='json').json()['status'], 'Draft')
        self.assertEqual(self.client.post(url + '/publish').status_code, 409)


NO_ENV = dict(LI, LINKEDIN_CLIENT_ID='', LINKEDIN_CLIENT_SECRET='')


@override_settings(**NO_ENV)
class PerAccountCredentialTests(Base):
    """LinkedIn app credentials come from the frontend and are stored per connection, not in .env."""
    def start(self, client, kind, **data):
        r = client.post('/api/linkedin/oauth/start', dict(account_type=kind, **data), format='json')
        self.assertEqual(r.status_code, 200, r.content)
        return parse_qs(urlsplit(r.json()['url']).query)

    def test_no_server_app_needed(self):
        self.assertFalse(self.client.get('/api/linkedin/oauth/config').json()['default_app'])
        bad = self.client.post('/api/linkedin/oauth/start', {'account_type': 'personal', 'client_id': 'x', 'client_secret': 's'}, format='json')
        self.assertEqual(bad.status_code, 400)
        half = self.client.post('/api/linkedin/oauth/start', {'account_type': 'personal', 'client_id': '86abcdef12'}, format='json')
        self.assertEqual(half.status_code, 400)

    @patch('poster.services.linkedin_client.LinkedInClient.get_userinfo', return_value={'sub': 'alice-m', 'name': 'Alice'})
    @patch('poster.services.linkedin_client.exchange_code_for_token', return_value={'access_token': 'TOK', 'expires_in': 100, 'scope': 'openid,profile,w_member_social'})
    def test_personal_oauth_with_frontend_credentials(self, exchange, info):
        alice = self.as_user(self.alice)
        q = self.start(alice, 'personal', client_id='86aliceapp', client_secret='ALICE-SECRET')
        self.assertEqual(q['client_id'][0], '86aliceapp')
        self.assertNotIn('ALICE-SECRET', json.dumps(dict(alice.session)))
        alice.get(f"/api/linkedin/callback?code=C&state={q['state'][0]}")
        self.assertEqual(exchange.call_args[0], ('C', '86aliceapp', 'ALICE-SECRET'))
        p = Project.objects.get(owner=self.alice)
        c = PageConnection.objects.get(project=p)
        self.assertEqual(c.client_id, '86aliceapp'); self.assertEqual(decrypt_value(c.client_secret), 'ALICE-SECRET')
        page = alice.get(f'/api/projects/{p.pk}/page')
        self.assertEqual(page.json()['client_id'], '86aliceapp'); self.assertTrue(page.json()['has_client_secret'])
        self.assertNotIn(b'ALICE-SECRET', page.content); self.assertNotIn(b'TOK"', page.content)
        # Reconnect reuses the stored app without retyping
        q = self.start(alice, 'personal', project_id=str(p.pk))
        self.assertEqual(q['client_id'][0], '86aliceapp')
        # Refresh uses this connection's own app
        c.refresh_token = encrypt_value('R'); c.token_expires_at = timezone.now() - timedelta(minutes=1); c.save()
        from backend import connections
        with patch('poster.services.linkedin_client.refresh_access_token', return_value={'access_token': 'NEW', 'expires_in': 60}) as rf:
            connections.access_token(c)
        self.assertEqual(rf.call_args[0], ('R', '86aliceapp', 'ALICE-SECRET'))

    def test_two_projects_two_apps(self):
        q1 = self.start(self.client, 'company', client_id='fahrqubeapp', client_secret='S1', project_id=str(self.project.pk))
        jur = Project.objects.get(payload__name='Jurbyte')
        q2 = self.start(self.client, 'company', client_id='jurbyteapp', client_secret='S2', project_id=str(jur.pk))
        self.assertEqual((q1['client_id'][0], q2['client_id'][0]), ('fahrqubeapp', 'jurbyteapp'))
        # Credentials are remembered (no token yet) so a pending approval can be retried
        self.assertEqual(PageConnection.objects.get(project=self.project).client_id, 'fahrqubeapp')
        self.assertEqual(PageConnection.objects.get(project=jur).client_id, 'jurbyteapp')
        self.assertEqual(self.client.get(f'/api/projects/{jur.pk}/page').json()['status'], 'not_connected')
        self.assertEqual(self.client.post(f'/api/projects/{jur.pk}/page').status_code, 400)

    def test_company_scope_override(self):
        q = self.start(self.client, 'company', client_id='appabcdef', client_secret='S', scopes='rw_organization_admin w_organization_social')
        self.assertEqual(q['scope'][0], 'rw_organization_admin w_organization_social')
        r = self.client.post('/api/linkedin/oauth/start', {'account_type': 'company', 'client_id': 'appabcdef', 'client_secret': 'S', 'scopes': 'w_member_social'}, format='json')
        self.assertEqual(r.status_code, 400)

    @patch('poster.services.linkedin_client.LinkedInClient.get_userinfo', return_value={'sub': 'm-tok', 'name': 'Token User'})
    @patch('poster.services.linkedin_client.introspect_token', return_value={'active': True, 'scope': 'openid,profile,w_member_social', 'expires_at': 4102444800})
    def test_manual_personal_token(self, intro, info):
        alice = self.as_user(self.alice)
        r = alice.post('/api/linkedin/manual', {'account_type': 'personal', 'access_token': 'PASTED', 'client_id': '86aliceapp', 'client_secret': 'SEC'}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(intro.call_args[0], ('PASTED', '86aliceapp', 'SEC'))
        self.assertEqual(r.json()['connection']['status'], 'connected')
        self.assertEqual(r.json()['connection']['author_urn'], 'urn:li:person:m-tok')
        self.assertNotIn(b'PASTED', r.content); self.assertNotIn(b'SEC"', r.content)
        c = PageConnection.objects.get(project_id=r.json()['project_id'])
        self.assertEqual((c.auth_method, decrypt_value(c.token)), ('manual', 'PASTED'))
        self.assertIsNotNone(c.token_expires_at)

    @patch('poster.services.linkedin_client.introspect_token', return_value={'active': False})
    def test_manual_inactive_token_rejected(self, intro):
        r = self.client.post('/api/linkedin/manual', {'account_type': 'personal', 'access_token': 'OLD', 'client_id': '86aliceapp', 'client_secret': 'SEC'}, format='json')
        self.assertEqual(r.status_code, 400); self.assertFalse(PageConnection.objects.exists())

    @patch('poster.services.linkedin_client.LinkedInClient.get_userinfo', return_value=None)
    def test_manual_personal_without_identity_rejected(self, info):
        r = self.client.post('/api/linkedin/manual', {'account_type': 'personal', 'access_token': 'NOPE'}, format='json')
        self.assertEqual(r.status_code, 400); self.assertIn('openid', r.json()['detail'])

    def test_manual_company_verified_and_unverified(self):
        with patch('backend.pages.requests.request', return_value=resp(200, {'localizedName': 'FahrQube GmbH', 'vanityName': 'fahrqube'})):
            r = self.client.post('/api/linkedin/manual', {'account_type': 'company', 'project_id': str(self.project.pk), 'organization_id': 'urn:li:organization:321', 'access_token': 'ORGTOK'}, format='json')
        self.assertEqual(r.json()['connection']['status'], 'connected')
        self.assertEqual(r.json()['connection']['author_urn'], 'urn:li:organization:321')
        jur = Project.objects.get(payload__name='Jurbyte')
        with patch('backend.pages.requests.request', return_value=resp(403)):
            r = self.client.post('/api/linkedin/manual', {'account_type': 'company', 'project_id': str(jur.pk), 'organization_id': '654', 'name': 'Jurbyte', 'access_token': 'T2'}, format='json')
        self.assertEqual(r.json()['connection']['status'], 'saved'); self.assertFalse(r.json()['connection']['can_publish'])
        self.assertEqual(self.client.post('/api/linkedin/manual', {'account_type': 'company', 'organization_id': 'abc', 'access_token': 'T'}, format='json').status_code, 400)

    def test_manual_into_foreign_project_forbidden(self):
        p = self.personal_project(self.alice)
        r = self.as_user(self.bob).post('/api/linkedin/manual', {'account_type': 'personal', 'project_id': str(p.pk), 'access_token': 'T'}, format='json')
        self.assertEqual(r.status_code, 403)


class GenerationConfigTests(Base):
    """Configuration saved through the project API is what the next generation uses."""
    @patch('backend.services.ai', return_value=AI_POSTS)
    def test_saved_config_reaches_ai(self, ai):
        cfg = {'name': 'FahrQube', 'prompt': 'PROMPT-V1', 'context': 'CTX-V1', 'topics': 'TOPIC-V1', 'audience': 'AUD-V1', 'tone': 'TONE-V1',
               'sources': 'https://fahrschule.example.org/news prefer official statistics', 'brand': 'BRAND-V1', 'color': '#abcdef', 'web_search': True}
        self.client.put(f'/api/projects/{self.project.pk}', cfg, format='json')
        self.client.post(f'/api/projects/{self.project.pk}/generate', {'topic': 'Theory exams', 'cta': 'Book a demo'}, format='json')
        payload = ai.call_args[0][1]
        for v in ('PROMPT-V1', 'CTX-V1', 'TOPIC-V1', 'AUD-V1', 'TONE-V1', 'prefer official statistics', 'BRAND-V1', '#abcdef'):
            self.assertIn(v, payload['instructions'], v)
        self.assertEqual(payload['tools'][0]['filters']['allowed_domains'], ['fahrschule.example.org'])
        inp = json.loads(payload['input'])
        self.assertEqual((inp['topic'], inp['cta']), ('Theory exams', 'Book a demo'))
        self.client.put(f'/api/projects/{self.project.pk}', dict(cfg, prompt='PROMPT-V2', web_search=False), format='json')
        self.client.post(f'/api/projects/{self.project.pk}/generate', {}, format='json')
        payload = ai.call_args[0][1]
        self.assertIn('PROMPT-V2', payload['instructions']); self.assertNotIn('PROMPT-V1', payload['instructions'])
        self.assertNotIn('tools', payload); self.assertIn('Online research is disabled', payload['instructions'])

    @patch('backend.services.ai')
    def test_regenerate_text_keeps_project_and_resets_approval(self, ai):
        ai.return_value = AI_POSTS
        d = self.client.post(f'/api/projects/{self.project.pk}/generate', {'topic': 'Onboarding', 'cta': 'Visit us'}, format='json').json()[0]
        url = f"/api/drafts/{d['id']}"
        self.client.post(url + '/transition', {'status': 'Review'}, format='json')
        ai.return_value = {'output': [{'content': [{'type': 'output_text', 'text': '{"posts":[{"title":"New hook","text":"New body #x","image_prompt":"p2"}]}'}]}]}
        r = self.client.post(url + '/regenerate')
        self.assertEqual((r.json()['id'], r.json()['title'], r.json()['status'], r.json()['project_id']), (d['id'], 'New hook', 'Draft', str(self.project.pk)))
        self.assertEqual(json.loads(ai.call_args[0][1]['input'])['topic'], 'Onboarding')
        self.client.post(url + '/transition', {'status': 'Review'}, format='json'); self.client.post(url + '/transition', {'status': 'Approved'}, format='json')
        self.assertEqual(self.client.post(url + '/regenerate').status_code, 409)
        self.assertEqual(Draft.objects.filter(project=self.project).count(), 1)


@override_settings(**NO_ENV)
class PersonalProfileHttpTests(Base):
    """Personal profile end to end at the HTTP boundary: only `requests` is mocked, so the real
    OAuth, userinfo, registerUpload, upload and ugcPosts request construction is verified."""
    def setUp(self):
        super().setUp()
        self.sent = []

    def fake_post(self, url, **kw):
        self.sent.append(('POST', url, kw))
        if url == 'https://www.linkedin.com/oauth/v2/accessToken':
            return resp(200, {'access_token': 'MEMBER-TOKEN', 'expires_in': 5184000, 'scope': 'openid,profile,w_member_social'})
        if 'registerUpload' in url:
            return resp(200, {'value': {'asset': 'urn:li:digitalmediaAsset:A1', 'uploadMechanism': {'com.linkedin.digitalmedia.uploading.MediaUploadHttpRequest': {'uploadUrl': 'https://upload.linkedin.test/1'}}}})
        if url == 'https://api.linkedin.com/v2/ugcPosts':
            return resp(201, {}, {'x-restli-id': 'urn:li:share:999'})
        raise AssertionError(url)

    def fake_get(self, url, **kw):
        self.sent.append(('GET', url, kw))
        assert url == 'https://api.linkedin.com/v2/userinfo', url
        return resp(200, {'sub': 'Ab12Cd', 'name': 'Fahad Javed', 'picture': 'https://media.licdn.com/p.jpg'})

    def fake_put(self, url, **kw):
        self.sent.append(('PUT', url, kw)); return resp(201)

    @patch('backend.services.gemini_image', return_value=b'PNG')
    @patch('backend.services.ai')
    def test_full_personal_flow(self, ai, gem):
        from django.conf import settings
        P = 'poster.services.linkedin_client.requests.'
        with patch(P + 'post', side_effect=self.fake_post), patch(P + 'get', side_effect=self.fake_get), patch(P + 'put', side_effect=self.fake_put):
            alice = self.as_user(self.alice)
            # 1-2. Connect with this profile's own LinkedIn app, retrieve identity and token
            r = alice.post('/api/linkedin/oauth/start', {'account_type': 'personal', 'client_id': '86fahadapp', 'client_secret': 'APP-SECRET'}, format='json')
            q = parse_qs(urlsplit(r.json()['url']).query)
            self.assertEqual((q['scope'][0], q['client_id'][0], q['response_type'][0]), ('openid profile w_member_social', '86fahadapp', 'code'))
            loc = alice.get(f"/api/linkedin/callback?code=AUTHCODE&state={q['state'][0]}")['Location']
            token_call = self.sent[0]
            self.assertEqual(token_call[2]['data'], {'grant_type': 'authorization_code', 'code': 'AUTHCODE', 'redirect_uri': settings.LINKEDIN_REDIRECT_URI, 'client_id': '86fahadapp', 'client_secret': 'APP-SECRET'})
            self.assertEqual(self.sent[1][2]['headers']['Authorization'], 'Bearer MEMBER-TOKEN')
            p = Project.objects.get(owner=self.alice, account_type='personal')
            self.assertIn(str(p.pk), loc)
            page = alice.get(f'/api/projects/{p.pk}/page').json()
            self.assertEqual((page['status'], page['author_urn'], page['scopes']), ('connected', 'urn:li:person:Ab12Cd', ['openid', 'profile', 'w_member_social']))
            # 3. Configure the project
            alice.put(f'/api/projects/{p.pk}', {'name': 'Fahad Javed', 'prompt': 'FAHAD PROMPT', 'context': 'Flutter developer in Faisalabad', 'topics': 'Flutter, Careers',
                                               'sources': 'https://docs.flutter.dev', 'brand': 'Teal accents', 'color': '#0f766e', 'audience': 'Mobile developers', 'tone': 'Friendly'}, format='json')
            # 4-5. Generate text + image -> draft
            ai.side_effect = [AI_POSTS]
            d = alice.post(f'/api/projects/{p.pk}/generate', {'image': True}, format='json').json()[0]
            instr = ai.call_args_list[0][0][1]['instructions']
            for v in ('FAHAD PROMPT', 'Flutter developer in Faisalabad', 'Mobile developers', 'Friendly', 'https://docs.flutter.dev', 'Teal accents', '#0f766e', 'PERSONAL PROFILE'):
                self.assertIn(v, instr)
            self.assertIn('Teal accents', gem.call_args[0][0]); self.assertIn('#0f766e', gem.call_args[0][0])
            self.assertEqual((d['project_id'], d['status'], d['image_url']), (str(p.pk), 'Draft', f"/images/{d['id']}.png"))
            # 6-7. Edit, review, manager approval
            url = f"/api/drafts/{d['id']}"
            alice.put(url, {'title': 'Hook', 'text': 'Edited (final) post #flutter'}, format='json')
            alice.post(url + '/transition', {'status': 'Review'}, format='json')
            self.assertEqual(alice.post(url + '/transition', {'status': 'Approved'}, format='json').status_code, 403)
            self.client.post(url + '/transition', {'status': 'Approved'}, format='json')
            # 8. Publish now -> userinfo, registerUpload, binary upload, ugcPosts
            self.sent.clear()
            r = alice.post(url + '/publish')
        try:
            self.assertEqual(r.status_code, 200, r.content)
            self.assertEqual((r.json()['status'], r.json()['linkedin_post_urn'], r.json()['linkedin_author']), ('Published', 'urn:li:share:999', 'urn:li:person:Ab12Cd'))
            reg = next(x for x in self.sent if 'registerUpload' in x[1])
            self.assertEqual(reg[2]['json']['registerUploadRequest']['owner'], 'urn:li:person:Ab12Cd')
            self.assertEqual(reg[2]['json']['registerUploadRequest']['recipes'], ['urn:li:digitalmediaRecipe:feedshare-image'])
            up = next(x for x in self.sent if x[0] == 'PUT')
            self.assertEqual((up[1], up[2]['headers']['Authorization']), ('https://upload.linkedin.test/1', 'Bearer MEMBER-TOKEN'))
            post = next(x for x in self.sent if x[1].endswith('/ugcPosts'))
            body, headers = post[2]['json'], post[2]['headers']
            self.assertEqual(body['author'], 'urn:li:person:Ab12Cd')
            self.assertEqual(body['lifecycleState'], 'PUBLISHED')
            self.assertEqual(body['visibility'], {'com.linkedin.ugc.MemberNetworkVisibility': 'PUBLIC'})
            share = body['specificContent']['com.linkedin.ugc.ShareContent']
            self.assertEqual(share['shareCommentary']['text'], 'Edited (final) post #flutter')
            self.assertEqual((share['shareMediaCategory'], share['media'][0]['media']), ('IMAGE', 'urn:li:digitalmediaAsset:A1'))
            self.assertEqual((headers['Authorization'], headers['X-Restli-Protocol-Version']), ('Bearer MEMBER-TOKEN', '2.0.0'))
        finally:
            (settings.MEDIA_ROOT / f"{d['id']}.png").unlink(missing_ok=True)

    def _connected(self):
        return self.personal_project(self.alice, member='Ab12Cd', token='MEMBER-TOKEN')

    def test_scheduled_and_recurring_text_posts(self):
        p = self._connected()
        sched = self.approved_draft(p, text='Scheduled text', status='Scheduled')
        sched.payload['scheduled_at'] = (timezone.now() - timedelta(minutes=1)).isoformat(); sched.save()
        P = 'poster.services.linkedin_client.requests.'
        with patch(P + 'post', side_effect=self.fake_post), patch(P + 'get', side_effect=self.fake_get):
            cadence.tick()
            self.assertEqual(Draft.objects.get(pk=sched.pk).payload['status'], 'Published')
            rec = self.approved_draft(p, text='Recurring text')
            p.refresh_from_db(); p.payload['cadence'] = {'interval': 1, 'times': ['09:00'], 'timezone': 'Asia/Karachi', 'enabled': True, 'generate': False, 'image': False, 'anchor': '2026-01-01', 'next_run': (timezone.now() - timedelta(minutes=1)).isoformat()}; p.save()
            cadence.tick()
        self.assertEqual(Draft.objects.get(pk=rec.pk).payload['status'], 'Published')
        posts = [x[2]['json'] for x in self.sent if x[1].endswith('/ugcPosts')]
        self.assertEqual([b['specificContent']['com.linkedin.ugc.ShareContent']['shareCommentary']['text'] for b in posts], ['Scheduled text', 'Recurring text'])
        self.assertTrue(all(b['author'] == 'urn:li:person:Ab12Cd' and b['specificContent']['com.linkedin.ugc.ShareContent']['shareMediaCategory'] == 'NONE' for b in posts))
        self.assertIsNotNone(Project.objects.get(pk=p.pk).payload['cadence']['next_run'])

    def test_userinfo_failure_is_clear_and_not_published(self):
        p = self._connected(); d = self.approved_draft(p)
        P = 'poster.services.linkedin_client.requests.'
        with patch(P + 'get', return_value=resp(401)), patch(P + 'post') as post:
            r = self.as_user(self.alice).post(f'/api/drafts/{d.pk}/publish')
            post.assert_not_called()
        self.assertIn('did not confirm the profile', r.json()['detail'])
        self.assertEqual(Draft.objects.get(pk=d.pk).payload['status'], 'Approved')

    def test_text_limit_matches_client(self):
        p = self._connected(); d = self.approved_draft(p, text='x' * 3000)
        with patch('poster.services.linkedin_client.requests.post') as post:
            r = self.as_user(self.alice).post(f'/api/drafts/{d.pk}/publish')
            post.assert_not_called()
        self.assertIn('2999', r.json()['detail']); self.assertEqual(Draft.objects.get(pk=d.pk).payload['status'], 'Approved')

    def test_linkedin_rejection_returns_to_approved(self):
        p = self._connected(); d = self.approved_draft(p)
        def post(url, **kw):
            return resp(403, {}) if url.endswith('/ugcPosts') else self.fake_post(url, **kw)
        P = 'poster.services.linkedin_client.requests.'
        with patch(P + 'post', side_effect=post), patch(P + 'get', side_effect=self.fake_get):
            self.as_user(self.alice).post(f'/api/drafts/{d.pk}/publish')
        data = Draft.objects.get(pk=d.pk).payload
        self.assertEqual(data['status'], 'Approved'); self.assertIn('403', data['publish_error'])


class SimplifiedGenerationTests(Base):
    """Topic + Text Prompt + Image Prompt flow, brand palettes, language, Gemini images, no LinkedIn connection needed."""
    GERMAN = {'output': [{'content': [{'type': 'output_text', 'text': json.dumps({'posts': [{
        'title': 'Führerschein digital', 'text': 'Fahrschulen digitalisieren den Unterricht. Jetzt Demo buchen! #Fahrschule',
        'image_prompt': 'Moderne Fahrschule mit Tablet', 'image_text': 'Digital zum Führerschein'}]})}]}]}

    def setUp(self):
        super().setUp()
        self.jur = Project.objects.get(payload__name='Jurbyte')  # no LinkedIn connection
        self.assertFalse(PageConnection.objects.filter(project=self.jur).exists())

    def test_multiple_brand_colors(self):
        url = f'/api/projects/{self.jur.pk}'
        r = self.client.put(url, {'name': 'Jurbyte', 'colors': ['#6D28D9', '#0EA5E9', '#f59e0b']}, format='json')
        self.assertEqual(r.json()['colors'], ['#6d28d9', '#0ea5e9', '#f59e0b']); self.assertEqual(r.json()['color'], '#6d28d9')
        self.assertEqual(self.client.put(url, {'name': 'Jurbyte', 'colors': ['red']}, format='json').status_code, 400)
        self.assertEqual(self.client.put(url, {'name': 'Jurbyte', 'colors': ['#000000'] * 9}, format='json').status_code, 400)
        # Older clients sending a single color still work, and older projects expose a one-color palette
        self.assertEqual(self.client.put(url, {'name': 'Jurbyte', 'color': '#112233'}, format='json').json()['colors'], ['#112233'])
        self.assertEqual(self.client.get(f'/api/projects/{self.project.pk}').json()['colors'], [self.project.payload['color']])

    @patch('backend.services.gemini_image', return_value=b'\x89PNG-german')
    @patch('backend.services.ai')
    def test_three_fields_german_without_connection(self, ai, gem):
        ai.return_value = self.GERMAN
        self.client.put(f'/api/projects/{self.jur.pk}', {'name': 'Jurbyte', 'context': 'Software für Fahrschulen', 'prompt': 'Schreibe immer auf Deutsch.', 'brand': 'Klare, moderne Bildsprache', 'colors': ['#0a2540', '#00d4ff']}, format='json')
        r = self.client.post(f'/api/projects/{self.jur.pk}/generate', {'topic': 'Digitale Theorie', 'text_prompt': 'Sachlicher Ton, kurzer CTA: Demo buchen', 'image_prompt': 'Foto-realistisch, Tablet in einer Fahrschule, Überschrift auf dem Bild', 'image': True}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        d = r.json()[0]
        payload = ai.call_args[0][1]
        self.assertIn('Sachlicher Ton, kurzer CTA: Demo buchen', payload['instructions'])
        self.assertIn('Schreibe immer auf Deutsch.', payload['instructions'])
        self.assertIn('Never switch to English unless English is requested', payload['instructions'])
        self.assertIn('#0a2540, #00d4ff', payload['instructions'])
        inp = json.loads(payload['input'])
        self.assertEqual((inp['topic'], inp['image_prompt']), ('Digitale Theorie', 'Foto-realistisch, Tablet in einer Fahrschule, Überschrift auf dem Bild'))
        prompt = gem.call_args[0][0]
        for v in ('#0a2540, #00d4ff', 'Klare, moderne Bildsprache', 'Foto-realistisch, Tablet', 'Moderne Fahrschule mit Tablet', '"Digital zum Führerschein"', 'Not an illustration, cartoon', 'company page Jurbyte'):
            self.assertIn(v, prompt, v)
        self.assertEqual((d['text_prompt'], d['image_text'], d['status'], d['project_id']), ('Sachlicher Ton, kurzer CTA: Demo buchen', 'Digital zum Führerschein', 'Draft', str(self.jur.pk)))
        self.assertTrue(d['text'].startswith('Fahrschulen digitalisieren'))
        # Download works from the saved file
        from django.conf import settings
        self.assertEqual(d['image_url'], f"/images/{d['id']}.png")  # served from MEDIA_ROOT (download checked in browser E2E)
        self.assertEqual((settings.MEDIA_ROOT / f"{d['id']}.png").read_bytes(), b'\x89PNG-german')
        # Editable, regenerate image with a new image prompt (no connection involved)
        r = self.client.put(f"/api/drafts/{d['id']}", {'title': 'Neu', 'text': 'Bearbeiteter Text'}, format='json')
        self.assertEqual(r.json()['text'], 'Bearbeiteter Text')
        r = self.client.post(f"/api/drafts/{d['id']}/image", {'image_prompt': 'Minimalistisch, Studiolicht'}, format='json')
        self.assertEqual(r.json()['image_brief'], 'Minimalistisch, Studiolicht'); self.assertIn('Minimalistisch, Studiolicht', gem.call_args[0][0])
        # Regenerating the text keeps the saved prompts
        self.client.post(f"/api/drafts/{d['id']}/regenerate")
        self.assertIn('Sachlicher Ton', ai.call_args[0][1]['instructions'])
        from django.conf import settings
        (settings.MEDIA_ROOT / f"{d['id']}.png").unlink(missing_ok=True)

    @patch('backend.services.gemini_image', return_value=b'PNG')
    @patch('backend.services.ai', return_value=AI_POSTS)
    def test_palettes_do_not_leak_between_projects(self, ai, gem):
        self.client.put(f'/api/projects/{self.jur.pk}', {'name': 'Jurbyte', 'colors': ['#aa0000', '#bb0000'], 'brand': 'JUR RULES'}, format='json')
        self.client.put(f'/api/projects/{self.project.pk}', {'name': 'FahrQube', 'colors': ['#00aa00'], 'brand': 'FQ RULES'}, format='json')
        self.client.post(f'/api/projects/{self.project.pk}/generate', {'image': True, 'image_prompt': 'FQ IMAGE'}, format='json')
        prompt = gem.call_args[0][0]
        self.assertIn('#00aa00', prompt); self.assertIn('FQ RULES', prompt)
        for leak in ('#aa0000', '#bb0000', 'JUR RULES', 'Jurbyte'):
            self.assertNotIn(leak, prompt + ai.call_args[0][1]['instructions'])
        from django.conf import settings
        for d in Draft.objects.all(): (settings.MEDIA_ROOT / f'{d.pk}.png').unlink(missing_ok=True)

    def _gemini(self, response):
        from backend import services
        captured = {}
        class R:
            def __init__(s, body): s.body = body
            def __enter__(s): return s
            def __exit__(s, *a): return False
            def read(s, *a): return json.dumps(s.body).encode()
        def urlopen(req, timeout=0):
            captured.update(url=req.full_url, headers=dict(req.header_items()), body=json.loads(req.data)); return R(response)
        with patch('backend.services.urllib.request.urlopen', urlopen), patch.dict('os.environ', {'GEMINI_API_KEY': 'G-KEY', 'GEMINI_IMAGE_MODEL': 'gemini-3-pro-image'}):
            out = services.gemini_image('PROMPT')
        return out, captured

    def test_gemini_request_and_response(self):
        out, req = self._gemini({'output_image': {'data': base64_png()}})
        self.assertEqual(req['url'], 'https://generativelanguage.googleapis.com/v1beta/interactions')
        self.assertEqual(req['headers'].get('X-goog-api-key'), 'G-KEY')
        self.assertEqual(req['body'], {'model': 'gemini-3-pro-image', 'input': 'PROMPT', 'response_format': {'type': 'image', 'mime_type': 'image/jpeg', 'aspect_ratio': '1:1'}})
        self.assertEqual(out[:8], b'\x89PNG\r\n\x1a\n')  # converted to PNG for storage
        out, _ = self._gemini({'steps': [{'type': 'model_output', 'content': [{'type': 'text', 'text': 'x'}, {'type': 'image', 'data': base64_png()}]}]})
        self.assertEqual(out[:4], b'\x89PNG')

    def test_gemini_errors(self):
        from backend import services
        with patch.dict('os.environ', {'GEMINI_API_KEY': ''}):
            with self.assertRaises(services.HTTPException) as e: services.gemini_image('P')
            self.assertEqual(e.exception.status, 503)
        with self.assertRaises(services.HTTPException) as e: self._gemini({'steps': []})
        self.assertEqual(e.exception.status, 502)

    @patch('backend.services.ai', return_value=AI_POSTS)
    def test_image_failure_keeps_caption(self, ai):
        with patch.dict('os.environ', {'GEMINI_API_KEY': ''}):
            d = self.client.post(f'/api/projects/{self.jur.pk}/generate', {'image': True, 'image_prompt': 'x'}, format='json').json()[0]
        self.assertEqual(d['text'], 'Content #tag'); self.assertIn('GEMINI_API_KEY', d['image_error'])


def jpeg_bytes(color=(10, 37, 64)):
    from io import BytesIO
    from PIL import Image
    b = BytesIO(); Image.new('RGB', (8, 8), color).save(b, 'JPEG'); return b.getvalue()


def base64_png():
    import base64
    return base64.b64encode(jpeg_bytes()).decode()  # Gemini returns JPEG


class PaletteRegressionTests(Base):
    def test_other_tab_save_keeps_palette(self):
        url = f'/api/projects/{self.project.pk}'
        self.client.put(url, {'name': 'FahrQube', 'colors': ['#111111', '#222222', '#333333']}, format='json')
        cur = self.client.get(url).json()
        r = self.client.put(url, dict({k: cur[k] for k in ('name', 'context', 'prompt', 'brand', 'color', 'colors')}, prompt='Neu'), format='json')
        self.assertEqual(r.json()['colors'], ['#111111', '#222222', '#333333']); self.assertEqual(r.json()['prompt'], 'Neu')


class WebSearchJsonModeTests(Base):
    """OpenAI rejects text.format json_object together with the web_search tool."""
    FENCED = {'output': [{'type': 'web_search_call', 'action': {'sources': [{'url': 'https://example.org/a'}]}},
                         {'content': [{'type': 'output_text', 'text': 'Here you go:\n```json\n{"posts":[{"title":"Hook","text":"Body #x","image_prompt":"p","image_text":""}]}\n```',
                                       'annotations': [{'type': 'url_citation', 'url': 'https://example.org/b'}]}]}]}

    @patch('backend.services.ai')
    def test_web_search_without_json_mode(self, ai):
        ai.return_value = self.FENCED
        r = self.client.post(f'/api/projects/{self.project.pk}/generate', {}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        payload = ai.call_args[0][1]
        self.assertEqual(payload['tools'][0]['type'], 'web_search'); self.assertNotIn('text', payload)
        self.assertIn('Return JSON object', payload['instructions'])
        self.assertEqual(r.json()[0]['title'], 'Hook'); self.assertEqual(r.json()[0]['sources'], ['https://example.org/b', 'https://example.org/a'])

    @patch('backend.services.ai', return_value=AI_POSTS)
    def test_json_mode_kept_without_web_search(self, ai):
        self.project.payload['web_search'] = False; self.project.save()
        self.client.post(f'/api/projects/{self.project.pk}/generate', {}, format='json')
        payload = ai.call_args[0][1]
        self.assertEqual(payload['text'], {'format': {'type': 'json_object'}}); self.assertNotIn('tools', payload)

    @patch('backend.services.ai', return_value={'output': [{'content': [{'type': 'output_text', 'text': 'Sorry, no JSON here.'}]}]})
    def test_unparseable_answer_is_clear_error(self, ai):
        r = self.client.post(f'/api/projects/{self.project.pk}/generate', {}, format='json')
        self.assertEqual(r.status_code, 502); self.assertIn('invalid draft data', r.json()['detail'])
        self.assertFalse(Draft.objects.filter(project=self.project).exists())


class CaptionLanguageTests(Base):
    CAPTION = ('New data shows why. The World Economic Forum reports that AI skills remain hard to hire for. '
               'McKinsey also finds that AI is accelerating the reallocation of work. '
               '([reports.weforum.org](https://reports.weforum.org/docs/WEF_Future_of_Jobs_Report_2027.pdf?utm_source=openai#page=49))\n\n'
               'See [the McKinsey study](https://www.mckinsey.com/x?utm_source=openai) for details.\n\n#Hiring #AI')

    def test_citations_removed_from_caption(self):
        from backend.services import clean_caption
        out = clean_caption(self.CAPTION)
        self.assertNotIn('http', out); self.assertNotIn('](', out); self.assertNotIn('([', out)
        self.assertIn('reallocation of work.\n\nSee the McKinsey study for details.', out)
        self.assertTrue(out.endswith('#Hiring #AI'))
        self.assertEqual(clean_caption('Two sources ([a.org](https://a.org/x), [b.org](https://b.org/y)). Next.'), 'Two sources. Next.')
        self.assertEqual(clean_caption('Keep (normal brackets) and #tags'), 'Keep (normal brackets) and #tags')

    @patch('backend.services.ai')
    def test_generated_draft_has_clean_caption_and_keeps_sources(self, ai):
        ai.return_value = {'output': [{'content': [{'type': 'output_text', 'text': json.dumps({'posts': [{'title': 'Hook', 'text': self.CAPTION, 'image_prompt': ''}]}),
                                                    'annotations': [{'type': 'url_citation', 'url': 'https://reports.weforum.org/docs/WEF_Future_of_Jobs_Report_2027.pdf'}]}]}]}
        d = self.client.post(f'/api/projects/{self.project.pk}/generate', {}, format='json').json()[0]
        self.assertNotIn('http', d['text']); self.assertEqual(d['sources'], ['https://reports.weforum.org/docs/WEF_Future_of_Jobs_Report_2027.pdf'])
        self.assertIn('Never put URLs, markdown links or citation markers', ai.call_args[0][1]['instructions'])

    @patch('backend.services.gemini_image', return_value=b'PNG')
    @patch('backend.services.ai', return_value=AI_POSTS)
    def test_language_dropdown_controls_caption_and_image_text(self, ai, gem):
        d = self.client.post(f'/api/projects/{self.project.pk}/generate', {'language': 'de', 'image': True}, format='json').json()[0]
        self.assertIn('Write the title, caption, hashtags and image_text in German.', ai.call_args[0][1]['instructions'])
        self.assertEqual(json.loads(ai.call_args[0][1]['input'])['language'], 'German')
        self.assertIn('must be in German', gem.call_args[0][0]); self.assertEqual(d['language'], 'de')
        self.client.post(f"/api/drafts/{d['id']}/regenerate")  # regenerate keeps the language
        self.assertIn('in German.', ai.call_args[0][1]['instructions'])
        self.client.post(f'/api/projects/{self.project.pk}/generate', {'language': 'en'}, format='json')
        self.assertIn('in English.', ai.call_args[0][1]['instructions'])
        self.assertEqual(self.client.post(f'/api/projects/{self.project.pk}/generate', {'language': 'fr'}, format='json').status_code, 400)
        from django.conf import settings
        (settings.MEDIA_ROOT / f"{d['id']}.png").unlink(missing_ok=True)

    @patch('backend.services.ai', return_value=AI_POSTS)
    def test_gemini_jpeg_saved_as_valid_png(self, ai):
        from backend import services
        from django.conf import settings
        from PIL import Image
        with patch('backend.services.gemini_image', side_effect=lambda prompt: services.to_png(jpeg_bytes((0, 212, 255)))):
            d = self.client.post(f'/api/projects/{self.project.pk}/generate', {'image': True}, format='json').json()[0]
        path = settings.MEDIA_ROOT / f"{d['id']}.png"
        try:
            self.assertEqual(Image.open(path).format, 'PNG')
        finally:
            path.unlink(missing_ok=True)


class SavedPromptsAndSourcesTests(Base):
    """Text and image prompts live in Prompt Setup and are reused on every generation; sources drive research."""
    @patch('backend.services.gemini_image', return_value=b'PNG')
    @patch('backend.services.ai')
    def test_saved_prompts_count_and_sources(self, ai, gem):
        three = {'output': [
            {'type': 'web_search_call', 'action': {'sources': [{'url': 'https://www.fahrlehrerverband.de/news'}]}},
            {'content': [{'type': 'output_text', 'annotations': [{'type': 'url_citation', 'url': 'https://www.destatis.de/stat'}],
                          'text': json.dumps({'posts': [{'title': f'Hook {i}', 'text': f'Text {i} #x', 'image_prompt': f'concept {i}', 'image_text': ''} for i in range(3)]})}]}]}
        ai.return_value = three
        url = f'/api/projects/{self.project.pk}'
        self.client.put(url, {'name': 'FahrQube', 'description': 'Plattform für Fahrschulen',
                              'prompt': 'SAVED TEXT PROMPT: sachlich, CTA Demo buchen', 'brand': 'SAVED IMAGE PROMPT: fotorealistisch, Tablet',
                              'sources': 'https://www.fahrlehrerverband.de https://www.destatis.de nur offizielle Zahlen', 'web_search': True,
                              'colors': ['#1764d8', '#0f172a']}, format='json')
        for _ in range(2):  # nothing typed per request: only topic, count, image, language
            r = self.client.post(url + '/generate', {'topic': 'Theorieprüfung', 'count': 3, 'image': True, 'language': 'de'}, format='json')
            self.assertEqual(r.status_code, 201, r.content); self.assertEqual(len(r.json()), 3)
            payload = ai.call_args[0][1]
            self.assertIn('SAVED TEXT PROMPT: sachlich, CTA Demo buchen', payload['instructions'])
            self.assertIn('Plattform für Fahrschulen', payload['instructions'])
            self.assertIn('nur offizielle Zahlen', payload['instructions'])
            self.assertEqual(payload['tools'][0]['filters']['allowed_domains'], ['www.fahrlehrerverband.de', 'www.destatis.de'])
            self.assertEqual(payload['tool_choice'], 'required')
            self.assertIn('SAVED IMAGE PROMPT: fotorealistisch, Tablet', gem.call_args[0][0])
            self.assertIn('#1764d8, #0f172a', gem.call_args[0][0])
            self.assertEqual(r.json()[0]['sources'], ['https://www.destatis.de/stat', 'https://www.fahrlehrerverband.de/news'])
        self.assertEqual(Draft.objects.filter(project=self.project).count(), 6)
        self.assertEqual(gem.call_count, 6)
        self.assertEqual(self.client.post(url + '/generate', {'count': 6}, format='json').status_code, 400)
        from django.conf import settings
        for d in Draft.objects.all(): (settings.MEDIA_ROOT / f'{d.pk}.png').unlink(missing_ok=True)


class ModelAgnosticTests(Base):
    """Text and image providers are chosen from .env (OpenAI or Gemini); keys are never exposed."""
    ENV_CLEAR = {'OPENAI_API_KEY': '', 'GEMINI_API_KEY': '', 'TEXT_PROVIDER': '', 'IMAGE_PROVIDER': ''}

    def env(self, **kw):
        return patch.dict('os.environ', dict(self.ENV_CLEAR, **kw))

    def test_provider_selection(self):
        from backend.services import provider
        cases = [({'OPENAI_API_KEY': 'o'}, 'openai', 'openai'),
                 ({'GEMINI_API_KEY': 'g'}, 'gemini', 'gemini'),
                 ({'OPENAI_API_KEY': 'o', 'GEMINI_API_KEY': 'g'}, 'openai', 'gemini'),
                 ({'OPENAI_API_KEY': 'o', 'GEMINI_API_KEY': 'g', 'TEXT_PROVIDER': 'gemini', 'IMAGE_PROVIDER': 'openai'}, 'gemini', 'openai'),
                 ({}, 'openai', 'gemini')]
        for env, text, image in cases:
            with self.env(**env):
                self.assertEqual((provider('text'), provider('image')), (text, image), env)

    def test_ai_config_endpoint(self):
        with self.env(OPENAI_API_KEY='sk-SECRET', GEMINI_API_KEY='G-SECRET', TEXT_PROVIDER='openai', IMAGE_PROVIDER='gemini', GEMINI_IMAGE_MODEL='gemini-3-pro-image'):
            r = self.client.get('/api/ai/config')
        self.assertEqual(r.json(), {'text': {'provider': 'openai', 'model': 'gpt-4.1-mini', 'ready': True},
                                    'image': {'provider': 'gemini', 'model': 'gemini-3-pro-image', 'ready': True}})
        self.assertNotIn(b'SECRET', r.content)
        with self.env():
            r = self.client.get('/api/ai/config').json()
        self.assertFalse(r['text']['ready']); self.assertFalse(r['image']['ready'])
        self.assertIn(APIClient().get('/api/ai/config').status_code, (401, 403))

    def test_no_keys_clear_error(self):
        with self.env():
            r = self.client.post(f'/api/projects/{self.project.pk}/generate', {}, format='json')
        self.assertEqual(r.status_code, 503); self.assertIn('GEMINI_API_KEY', r.json()['detail'])

    def _capture(self, response):
        captured = []
        class R:
            def __init__(s, body): s.body = body
            def __enter__(s): return s
            def __exit__(s, *a): return False
            def read(s, *a): return json.dumps(s.body).encode()
        def urlopen(req, timeout=0):
            captured.append((req.full_url, dict(req.header_items()), json.loads(req.data) if req.data else None)); return R(response(captured[-1]))
        return captured, patch('backend.services.urllib.request.urlopen', urlopen)

    def test_gemini_text_with_sources_and_language(self):
        posts = {'posts': [{'title': 'Hook', 'text': 'Text mit Quelle ([a.de](https://a.de/x)) #tag', 'image_prompt': 'p', 'image_text': ''},
                           {'title': 'Hook 2', 'text': 'Zweiter Text', 'image_prompt': 'p2', 'image_text': ''}]}
        resp_body = {'steps': [{'type': 'google_search_call', 'arguments': {'queries': ['x']}},
                               {'type': 'model_output', 'content': [{'type': 'text', 'text': '```json\n' + json.dumps(posts) + '\n```',
                                                                      'annotations': [{'type': 'url_citation', 'url': 'https://www.destatis.de/a'}]}]}]}
        captured, p = self._capture(lambda c: resp_body)
        self.client.put(f'/api/projects/{self.project.pk}', {'name': 'FahrQube', 'prompt': 'GEMINI TEXT PROMPT', 'sources': 'https://www.destatis.de amtliche Zahlen', 'web_search': True}, format='json')
        with p, self.env(GEMINI_API_KEY='G-KEY', GEMINI_TEXT_MODEL='gemini-3.8-flash'):
            r = self.client.post(f'/api/projects/{self.project.pk}/generate', {'topic': 'Prüfung', 'count': 2, 'language': 'de'}, format='json')
        self.assertEqual(r.status_code, 201, r.content); self.assertEqual(len(r.json()), 2)
        url, headers, body = captured[0]
        self.assertEqual(url, 'https://generativelanguage.googleapis.com/v1beta/interactions')
        self.assertEqual(headers.get('X-goog-api-key'), 'G-KEY')
        self.assertEqual((body['model'], body['tools']), ('gemini-3.8-flash', [{'type': 'google_search'}]))
        for v in ('GEMINI TEXT PROMPT', 'amtliche Zahlen', 'use only these websites: www.destatis.de', 'in German.', 'Return only the JSON object', '"topic": "Prüfung"'):
            self.assertIn(v, body['input'], v)
        self.assertNotIn('response_format', body)
        d = r.json()[0]
        self.assertEqual(d['text'], 'Text mit Quelle #tag'); self.assertEqual(d['sources'], ['https://www.destatis.de/a'])

    def test_gemini_text_without_research_has_no_tools(self):
        self.project.payload['web_search'] = False; self.project.save()
        captured, p = self._capture(lambda c: {'output_text': json.dumps({'posts': [{'title': 'T', 'text': 'B'}]})})
        with p, self.env(GEMINI_API_KEY='G', TEXT_PROVIDER='gemini'):
            r = self.client.post(f'/api/projects/{self.project.pk}/generate', {}, format='json')
        self.assertEqual(r.status_code, 201, r.content); self.assertNotIn('tools', captured[0][2])

    def test_openai_image_provider(self):
        import base64
        captured, p = self._capture(lambda c: {'data': [{'b64_json': base64.b64encode(jpeg_bytes()).decode()}]} if 'images' in c[0]
                                    else {'output': [{'content': [{'type': 'output_text', 'text': json.dumps({'posts': [{'title': 'T', 'text': 'B'}]})}]}]})
        self.project.payload['web_search'] = False; self.project.save()
        with p, self.env(OPENAI_API_KEY='sk-o', IMAGE_PROVIDER='openai', OPENAI_IMAGE_MODEL='gpt-image-1'):
            d = self.client.post(f'/api/projects/{self.project.pk}/generate', {'image': True}, format='json').json()[0]
        self.assertEqual([c[0] for c in captured], ['https://api.openai.com/v1/responses', 'https://api.openai.com/v1/images/generations'])
        self.assertEqual(captured[1][2]['model'], 'gpt-image-1'); self.assertEqual(captured[1][1].get('Authorization'), 'Bearer sk-o')
        from django.conf import settings
        path = settings.MEDIA_ROOT / f"{d['id']}.png"
        try: self.assertEqual(path.read_bytes()[:4], b'\x89PNG')
        finally: path.unlink(missing_ok=True)

    def test_mixed_providers_gemini_text_openai_image(self):
        import base64
        captured, p = self._capture(lambda c: {'data': [{'b64_json': base64.b64encode(jpeg_bytes()).decode()}]} if 'openai' in c[0]
                                    else {'steps': [{'type': 'model_output', 'content': [{'type': 'text', 'text': json.dumps({'posts': [{'title': 'T', 'text': 'B'}]})}]}]})
        with p, self.env(OPENAI_API_KEY='o', GEMINI_API_KEY='g', TEXT_PROVIDER='gemini', IMAGE_PROVIDER='openai', OPENAI_IMAGE_MODEL='gpt-image-2.6-flare'):
            d = self.client.post(f'/api/projects/{self.project.pk}/generate', {'image': True}, format='json').json()[0]
        self.assertEqual([c[0].split('/v1')[0] for c in captured], ['https://generativelanguage.googleapis.com', 'https://api.openai.com'])
        from django.conf import settings
        (settings.MEDIA_ROOT / f"{d['id']}.png").unlink(missing_ok=True)


class OpenAIImageModelTests(ModelAgnosticTests):
    """OpenAI renames image models: 'auto' picks the newest available; a retired configured model falls back automatically."""
    MODELS = {'object': 'list', 'data': [{'id': x} for x in ('gpt-5.4', 'gpt-image-1.5', 'gpt-image-2', 'gpt-image-2-2026-04-21',
                                                             'gpt-image-2.6-sunburst', 'gpt-image-2.6-flare', 'gpt-image-1-mini', 'dall-e-3')]}

    def setUp(self):
        super().setUp()
        from backend import services
        services._OPENAI_IMAGE_MODEL.clear()
        self.project.payload['web_search'] = False; self.project.save()

    def run_gen(self, image_model_env, images_handler):
        import base64
        img = {'data': [{'b64_json': base64.b64encode(jpeg_bytes()).decode()}]}
        text = {'output': [{'content': [{'type': 'output_text', 'text': json.dumps({'posts': [{'title': 'T', 'text': 'B', 'image_text': 'Hiring neu gedacht'}]})}]}]}
        def respond(c):
            url, _, body = c
            if url.endswith('/models'): return self.MODELS
            if url.endswith('/responses'): return text
            return images_handler(body, img)
        captured, p = self._capture(respond)
        with p, self.env(OPENAI_API_KEY='sk-5', TEXT_PROVIDER='openai', IMAGE_PROVIDER='openai', OPENAI_TEXT_MODEL='gpt-5.4', OPENAI_IMAGE_MODEL=image_model_env):
            r = self.client.post(f'/api/projects/{self.project.pk}/generate', {'image': True, 'topic': 'Hiring 2026'}, format='json')
        return r, captured

    def test_auto_picks_newest_flare(self):
        r, captured = self.run_gen('auto', lambda body, img: img)
        self.assertEqual(r.status_code, 201, r.content); self.assertNotIn('image_error', r.json()[0])
        self.assertEqual(captured[0][2]['model'], 'gpt-5.4')
        img_call = [c for c in captured if c[0].endswith('/images/generations')][0]
        self.assertEqual(img_call[2]['model'], 'gpt-image-2.6-flare')
        self.assertIn('"Hiring neu gedacht"', img_call[2]['prompt']); self.assertIn('premium sans-serif', img_call[2]['prompt'])
        self.cleanup(r)

    def test_retired_model_error_then_fallback(self):
        import base64, urllib.error, io
        from backend import services
        calls = []
        text = {'output': [{'content': [{'type': 'output_text', 'text': json.dumps({'posts': [{'title': 'T', 'text': 'B'}]})}]}]}
        img = {'data': [{'b64_json': base64.b64encode(jpeg_bytes()).decode()}]}
        class R:
            def __init__(s, b): s.b = b
            def __enter__(s): return s
            def __exit__(s, *a): return False
            def read(s, *a): return json.dumps(s.b).encode()
        def urlopen(req, timeout=0):
            body = json.loads(req.data) if req.data else None
            calls.append((req.full_url, body and body.get('model')))
            if req.full_url.endswith('/models'): return R(self.MODELS)
            if req.full_url.endswith('/responses'): return R(text)
            if body['model'] == 'gpt-image-1':
                raise urllib.error.HTTPError(req.full_url, 400, 'bad', {}, io.BytesIO(b'{"error":{"message":"The model \'gpt-image-1\' does not exist.","code":"invalid_value"}}'))
            return R(img)
        with patch('backend.services.urllib.request.urlopen', urlopen), self.env(OPENAI_API_KEY='sk-5', IMAGE_PROVIDER='openai', OPENAI_IMAGE_MODEL='gpt-image-1'):
            r = self.client.post(f'/api/projects/{self.project.pk}/generate', {'image': True}, format='json')
        d = r.json()[0]
        self.assertNotIn('image_error', d); self.assertTrue(d['image_url'])
        self.assertEqual([c[1] for c in calls if c[0].endswith('/images/generations')], ['gpt-image-1', 'gpt-image-2.6-flare'])
        self.cleanup(r)

    def test_no_image_model_available(self):
        from backend import services
        with patch('backend.services.ai', return_value={'data': [{'id': 'gpt-5.4'}]}), self.env(OPENAI_API_KEY='sk'):
            with self.assertRaises(services.HTTPException) as e: services.detect_openai_image_model()
        self.assertIn('No OpenAI image model', str(e.exception.detail))

    def cleanup(self, r):
        from django.conf import settings
        for d in r.json(): (settings.MEDIA_ROOT / f"{d['id']}.png").unlink(missing_ok=True)


class ImageHeadlineTests(Base):
    @patch('backend.services.gemini_image', return_value=b'PNG')
    @patch('backend.services.ai')
    def test_headline_from_topic_brand_colors_and_language(self, ai, gem):
        ai.return_value = {'output': [{'content': [{'type': 'output_text', 'text': json.dumps({'posts': [{'title': 'T', 'text': 'B', 'image_prompt': 'c', 'image_text': 'Fähigkeiten statt Volumen'}]})}]}]}
        self.client.put(f'/api/projects/{self.project.pk}', {'name': 'FahrQube', 'colors': ['#0a2540', '#00d4ff'], 'brand': 'Clean corporate look'}, format='json')
        self.client.post(f'/api/projects/{self.project.pk}/generate', {'topic': 'Hiring capability', 'image': True, 'language': 'de'}, format='json')
        instr = ai.call_args[0][1]['instructions']
        self.assertIn('at most 8 words for the image, taken from the topic', instr)
        prompt = gem.call_args[0][0]
        for v in ('"Fähigkeiten statt Volumen"', 'premium sans-serif', 'brand colors for text or accent', '#0a2540, #00d4ff', 'Clean corporate look', 'must be in German', 'Not an illustration, cartoon'):
            self.assertIn(v, prompt, v)
        from django.conf import settings
        for d in Draft.objects.all(): (settings.MEDIA_ROOT / f'{d.pk}.png').unlink(missing_ok=True)


class RegistrationTests(TestCase):
    def setUp(self):
        self.c = APIClient(enforce_csrf_checks=True)
        self.csrf = self.c.get('/api/session').json()['csrf']

    def post(self, url, data, client=None):
        client = client or self.c
        return client.post(url, json.dumps(data), content_type='application/json', HTTP_X_CSRFTOKEN=client.get('/api/session').json()['csrf'])

    def reg(self, **kw):
        data = dict(username='fahad', email='fahad@example.com', password='Strong-Pass-2026', password2='Strong-Pass-2026'); data.update(kw)
        return self.post('/api/register', data)

    def test_register_login_and_persist(self):
        s = self.c.get('/api/session').json()
        self.assertTrue(s['registration']); self.assertFalse(s['invite_code_required'])
        r = self.reg()
        self.assertEqual(r.status_code, 201, r.content)
        self.assertTrue(self.c.get('/api/session').json()['authenticated'])
        self.assertEqual(self.c.get('/api/projects').status_code, 200)
        u = User.objects.get(username='fahad'); self.assertFalse(u.is_staff); self.assertNotEqual(u.password, 'Strong-Pass-2026')
        # later session: sign in again with username or email, no new registration needed
        for name in ('fahad', 'FAHAD@example.com'):
            c2 = APIClient(enforce_csrf_checks=True)
            self.assertEqual(self.post('/api/login', {'username': name, 'password': 'Strong-Pass-2026'}, c2).status_code, 200, name)
            self.assertTrue(c2.get('/api/session').json()['authenticated'])
        c3 = APIClient(enforce_csrf_checks=True)
        self.assertEqual(self.post('/api/login', {'username': 'fahad', 'password': 'wrong'}, c3).status_code, 401)

    def test_validation(self):
        self.reg()
        r = APIClient(enforce_csrf_checks=True)
        self.c = r
        self.assertIn('already taken', self.reg(email='x@example.com').json()['detail'])
        self.assertIn('email already exists', self.reg(username='other').json()['detail'])
        self.assertIn('do not match', self.reg(username='u2', email='u2@example.com', password2='nope').json()['detail'])
        self.assertEqual(self.reg(username='u3', email='u3@example.com', password='12345678', password2='12345678').status_code, 400)
        self.assertEqual(self.reg(username='u4', email='not-an-email').status_code, 400)
        self.assertEqual(self.reg(username='a b', email='u5@example.com').status_code, 400)
        self.assertEqual(User.objects.count(), 1)

    def test_csrf_required(self):
        r = self.c.post('/api/register', json.dumps({'username': 'x'}), content_type='application/json')
        self.assertEqual(r.status_code, 403)

    def test_disabled_and_invite_code(self):
        with override_settings(ALLOW_REGISTRATION=False):
            self.assertEqual(self.reg().status_code, 403)
            self.assertFalse(self.c.get('/api/session').json()['registration'])
        with override_settings(REGISTRATION_CODE='TEAM-2026'):
            self.assertTrue(self.c.get('/api/session').json()['invite_code_required'])
            self.assertEqual(self.reg(code='wrong').status_code, 403)
            self.assertEqual(self.reg(code='TEAM-2026').status_code, 201)

    @patch('backend.services.ai', return_value={'output': [{'content': [{'type': 'output_text', 'text': json.dumps({'posts': [{'title': f'T{i}', 'text': 'B'} for i in range(2)]})}]}]})
    def test_registered_user_creates_project_without_credentials(self, ai):
        self.reg()
        r = self.post('/api/projects', {'name': 'My New Page', 'description': 'Test page', 'prompt': 'Write short', 'brand': 'Minimal', 'account_type': 'company'})
        self.assertEqual(r.status_code, 201, r.content)
        pid = r.json()['id']
        self.assertEqual(r.json()['account_type'], 'company'); self.assertTrue(r.json()['can_manage'])
        self.assertFalse(PageConnection.objects.filter(project_id=pid).exists())
        self.assertEqual(self.c.get(f'/api/projects/{pid}/page').json()['status'], 'not_connected')
        g = self.post(f'/api/projects/{pid}/generate', {'topic': 'Launch', 'count': 2})
        self.assertEqual(g.status_code, 201); self.assertEqual(len(g.json()), 2)
        d = g.json()[0]['id']
        self.post(f'/api/drafts/{d}/transition', {'status': 'Review'})
        self.assertEqual(self.post(f'/api/drafts/{d}/transition', {'status': 'Approved'}).status_code, 403)  # managers approve
        self.assertEqual(self.post('/api/projects', {'name': ''}).status_code, 400)


class ImageServingTests(Base):
    """Generated images are served by an authenticated view, with DEBUG on or off."""
    def setUp(self):
        super().setUp()
        from django.conf import settings
        self.d = self.approved_draft(self.project, status='Draft', revision='') if PageConnection.objects.filter(project=self.project).exists() else None
        d = Draft(project=self.project); d.payload = dict(id=str(d.id), project_id=str(self.project.pk), title='Wir wachsen – und suchen!', text='t', image_url=f'/images/{d.id}.png', status='Draft', updated='2026-12-04T00:00:00+00:00'); d.save()
        self.d = d
        settings.MEDIA_ROOT.mkdir(parents=True, exist_ok=True)
        self.path = settings.MEDIA_ROOT / f'{d.pk}.png'; self.path.write_bytes(b'\x89PNG\r\n\x1a\nDATA')

    def tearDown(self):
        self.path.unlink(missing_ok=True)

    def test_served_without_debug(self):
        from django.conf import settings
        self.assertFalse(settings.DEBUG)  # the test runner always runs with DEBUG off
        r = self.client.get(f'/images/{self.d.pk}.png')
        self.assertEqual(r.status_code, 200); self.assertEqual(r['Content-Type'], 'image/png')
        self.assertEqual(b''.join(r.streaming_content), b'\x89PNG\r\n\x1a\nDATA')
        self.assertNotIn('attachment', r.get('Content-Disposition', ''))

    def test_download_attachment_name(self):
        r = self.client.get(f'/images/{self.d.pk}.png?download=1')
        self.assertEqual(r.status_code, 200)
        self.assertIn('attachment', r['Content-Disposition']); self.assertIn('Wir wachsen  und suchen.png', r['Content-Disposition'])

    def test_access_control_and_missing(self):
        self.assertEqual(APIClient().get(f'/images/{self.d.pk}.png').status_code, 404)  # not signed in
        p = self.personal_project(self.alice)
        d = Draft(project=p); d.payload = dict(id=str(d.id), project_id=str(p.pk), title='x', text='t', image_url=f'/images/{d.id}.png', status='Draft'); d.save()
        from django.conf import settings
        other = settings.MEDIA_ROOT / f'{d.pk}.png'; other.write_bytes(b'PNG')
        try:
            self.assertEqual(self.as_user(self.bob).get(f'/images/{d.pk}.png').status_code, 404)
            self.assertEqual(self.as_user(self.alice).get(f'/images/{d.pk}.png').status_code, 200)
        finally: other.unlink(missing_ok=True)
        self.path.unlink()
        self.assertEqual(self.client.get(f'/images/{self.d.pk}.png').status_code, 404)
        self.assertEqual(self.client.get('/images/../db.sqlite3').status_code, 404)


class DeleteTests(Base):
    def make_draft(self, project, status='Draft', image=True):
        from django.conf import settings
        d = Draft(project=project); d.payload = dict(id=str(d.id), project_id=str(project.pk), title='T', text='x', status=status, image_url=f'/images/{d.id}.png' if image else '')
        d.save()
        if image:
            settings.MEDIA_ROOT.mkdir(parents=True, exist_ok=True); (settings.MEDIA_ROOT / f'{d.pk}.png').write_bytes(b'PNG')
        return d

    def test_delete_draft_and_image(self):
        from django.conf import settings
        for status in ('Draft', 'Review', 'Approved', 'Scheduled', 'Published'):
            d = self.make_draft(self.project, status)
            self.assertEqual(self.client.delete(f'/api/drafts/{d.pk}').status_code, 204, status)
            self.assertFalse(Draft.objects.filter(pk=d.pk).exists()); self.assertFalse((settings.MEDIA_ROOT / f'{d.pk}.png').exists())
        d = self.make_draft(self.project, 'Publishing')
        self.assertEqual(self.client.delete(f'/api/drafts/{d.pk}').status_code, 409)
        self.assertTrue(Draft.objects.filter(pk=d.pk).exists())
        (settings.MEDIA_ROOT / f'{d.pk}.png').unlink(missing_ok=True)

    def test_delete_draft_access(self):
        p = self.personal_project(self.alice); d = self.make_draft(p, image=False)
        self.assertEqual(self.as_user(self.bob).delete(f'/api/drafts/{d.pk}').status_code, 404)
        self.assertEqual(self.as_user(self.alice).delete(f'/api/drafts/{d.pk}').status_code, 204)

    def test_delete_own_project_cascades(self):
        from django.conf import settings
        p = self.personal_project(self.alice); d = self.make_draft(p)
        alice = self.as_user(self.alice)
        self.assertTrue(alice.get(f'/api/projects/{p.pk}').json()['can_delete'])
        self.assertEqual(self.as_user(self.bob).delete(f'/api/projects/{p.pk}').status_code, 404)
        self.assertEqual(self.client.delete(f'/api/projects/{p.pk}').status_code, 403)  # a manager cannot delete someone's own project
        self.assertEqual(alice.delete(f'/api/projects/{p.pk}').status_code, 204)
        self.assertFalse(Project.objects.filter(pk=p.pk).exists()); self.assertFalse(Draft.objects.filter(pk=d.pk).exists())
        self.assertFalse(PageConnection.objects.filter(project_id=p.pk).exists()); self.assertFalse((settings.MEDIA_ROOT / f'{d.pk}.png').exists())

    def test_shared_project_needs_manager(self):
        bob = self.as_user(self.bob)
        self.assertFalse(bob.get(f'/api/projects/{self.project.pk}').json()['can_delete'])
        self.assertEqual(bob.delete(f'/api/projects/{self.project.pk}').status_code, 403)
        self.assertTrue(self.client.get(f'/api/projects/{self.project.pk}').json()['can_delete'])
        self.assertEqual(self.client.delete(f'/api/projects/{self.project.pk}').status_code, 204)
        self.assertEqual(Project.objects.filter(payload__name='Jurbyte').count(), 1)


class SessionRoleTests(Base):
    def test_session_reports_role(self):
        self.assertEqual(self.client.get('/api/session').json()['staff'], True)
        s = self.as_user(self.alice).get('/api/session').json()
        self.assertEqual((s['username'], s['staff']), ('alice', False))
        self.assertEqual(APIClient().get('/api/session').json()['staff'], False)


class SharedProjectConnectionTests(Base):
    """On a shared project each user has their own LinkedIn connection. Nobody sees or publishes with another user's."""

    def test_other_users_do_not_see_my_connection(self):
        c = self.company_connection(); c.user = self.manager; c.save()
        url = f'/api/projects/{self.project.pk}/page'
        mine, theirs = self.client.get(url).json(), self.as_user(self.alice).get(url).json()
        self.assertEqual(mine['name'], 'FahrQube')
        self.assertNotIn('name', theirs)
        self.assertEqual(theirs['status'], 'not_connected')
        self.assertFalse(theirs['can_publish'])

    def test_second_user_connecting_does_not_replace_mine(self):
        c = self.company_connection(); c.user = self.manager; c.save()
        PageConnection.objects.create(project=self.project, user=self.alice, account_type='company', auth_method='oauth', name='Alice Page', organization_id='777', token=encrypt_value('ALICE'), verified=True, revision='rev-a')
        self.assertEqual(PageConnection.objects.filter(project=self.project).count(), 2)
        from backend.services import conn_for
        self.assertEqual(conn_for(self.project, self.manager).organization_id, '555')
        self.assertEqual(conn_for(self.project, self.alice).organization_id, '777')
        self.assertIsNone(conn_for(self.project, self.bob))
        self.as_user(self.alice).delete(f'/api/projects/{self.project.pk}/page')       # alice disconnecting leaves mine alone
        self.assertEqual(conn_for(self.project, self.manager).organization_id, '555')


class BrandAssetTests(Base):
    """Reference images, fonts, footer and the image format (aspect ratio) of generated pictures."""

    def png(self, size=(1080, 1350), color=(10, 37, 64)):
        from io import BytesIO
        from PIL import Image
        b = BytesIO(); Image.new('RGB', size, color).save(b, 'PNG'); return b.getvalue()

    def upload(self, client=None, data=None, name='post.png', project=None):
        from django.core.files.uploadedfile import SimpleUploadedFile
        return (client or self.client).post(f'/api/projects/{(project or self.project).pk}/assets', {'file': SimpleUploadedFile(name, data or self.png(), content_type='image/png')}, format='multipart')

    def test_upload_list_serve_and_delete(self):
        r = self.upload()
        self.assertEqual(r.status_code, 201, r.content)
        a = r.json()['assets'][0]
        self.assertEqual((a['w'], a['h'], a['name']), (1080, 1350, 'post.png'))
        f = self.client.get(f"/api/projects/{self.project.pk}/assets/{a['id']}/file")
        self.assertEqual((f.status_code, f['Content-Type']), (200, 'image/jpeg'))
        self.assertEqual(self.client.get('/api/projects').json()[0]['assets'][0]['id'], a['id']) if len(self.client.get('/api/projects').json()) == 1 else None
        d = self.client.delete(f"/api/projects/{self.project.pk}/assets/{a['id']}")
        self.assertEqual(d.json()['assets'], [])
        self.assertEqual(self.client.get(f"/api/projects/{self.project.pk}/assets/{a['id']}/file").status_code, 404)

    def test_bad_files_limit_and_access(self):
        self.assertEqual(self.upload(data=b'not an image').status_code, 400)
        self.assertEqual(self.client.post(f'/api/projects/{self.project.pk}/assets', {}, format='multipart').status_code, 400)
        mine = self.personal_project(self.alice)
        a = self.upload(self.as_user(self.alice), project=mine).json()['assets'][0]
        self.assertEqual(self.as_user(self.bob).get(f"/api/projects/{mine.pk}/assets/{a['id']}/file").status_code, 404)    # another user's project
        self.assertEqual(self.upload(self.as_user(self.bob), project=mine).status_code, 404)
        self.assertEqual(self.as_user(self.bob).delete(f"/api/projects/{mine.pk}/assets/{a['id']}").status_code, 404)
        from backend import brand
        with patch.object(brand, 'MAX_ASSETS', 2):
            self.upload(project=mine, client=self.as_user(self.alice))
            self.assertEqual(self.upload(project=mine, client=self.as_user(self.alice)).status_code, 400)

    def test_fonts_footer_saved_and_assets_survive_project_edit(self):
        self.upload()
        r = self.client.put(f'/api/projects/{self.project.pk}', {'name': 'FahrQube', 'fonts': 'Inter Tight, Space Grotesk', 'footer': 'lunarisflow.com'}, format='json').json()
        self.assertEqual((r['fonts'], r['footer'], len(r['assets'])), ('Inter Tight, Space Grotesk', 'lunarisflow.com', 1))

    def test_final_sizes_for_every_format(self):
        from io import BytesIO
        from PIL import Image
        from backend import brand
        for ratio, size in [('1:1', (1024, 1024)), ('4:5', (1024, 1280)), ('1.91:1', (1200, 627)), ('16:9', (1280, 720))]:
            src = (1024, 1024) if brand.RATIOS[ratio][0] == '1024x1024' else (1024, 1536) if brand.RATIOS[ratio][0] == '1024x1536' else (1536, 1024)
            self.assertEqual(Image.open(BytesIO(brand.to_ratio(self.png(src), ratio))).size, size, ratio)
        self.assertEqual(brand.to_ratio(b'PNG', '4:5'), b'PNG')
        self.assertEqual(brand.ratio_of('nonsense'), '1:1')

    def post_with_ratio(self, ratio):
        d = self.client.post(f'/api/projects/{self.project.pk}/generate', {'ratio': ratio}, format='json')
        return d

    def openai_run(self, handler, ratio='4:5', refs=2):
        import base64
        from backend import services
        for _ in range(refs): self.upload()
        calls = []
        class R:
            def __init__(s, body): s.body = body
            def __enter__(s): return s
            def __exit__(s, *a): return False
            def read(s, *a): return json.dumps(s.body).encode()
        def urlopen(req, timeout=0):
            calls.append((req.full_url, dict(req.header_items()), req.data))
            return R(handler(req))
        text = {'output': [{'content': [{'type': 'output_text', 'text': json.dumps({'posts': [{'title': 'T', 'text': 'B', 'image_text': 'We are hiring'}]})}]}]}
        img = {'data': [{'b64_json': base64.b64encode(self.png((1024, 1536))).decode()}]}
        def route(req):
            if req.full_url.endswith('/responses'): return text
            return handler(req, img)
        self.project.refresh_from_db()
        self.project.payload.update(web_search=False, fonts='Inter Tight', footer='lunarisflow.com'); self.project.save()
        services._OPENAI_IMAGE_MODEL.clear()
        with patch('backend.services.urllib.request.urlopen', lambda req, timeout=0: (calls.append((req.full_url, dict(req.header_items()), req.data)) or R(route(req)))), \
                patch.dict('os.environ', {'OPENAI_API_KEY': 'sk', 'GEMINI_API_KEY': '', 'TEXT_PROVIDER': 'openai', 'IMAGE_PROVIDER': 'openai', 'OPENAI_IMAGE_MODEL': 'gpt-image-1'}):
            r = self.client.post(f'/api/projects/{self.project.pk}/generate', {'image': True, 'ratio': ratio}, format='json')
        return r, calls

    def test_openai_uses_reference_images_ratio_and_brand_prompt(self):
        from io import BytesIO
        from PIL import Image
        from django.conf import settings
        r, calls = self.openai_run(lambda req, img: img)
        self.assertEqual(r.status_code, 201, r.content)
        d = r.json()[0]
        edit = [c for c in calls if c[0].endswith('/images/edits')]
        self.assertEqual(len(edit), 1)
        self.assertTrue(edit[0][1]['Content-type'].startswith('multipart/form-data; boundary='))
        body = edit[0][2]
        self.assertEqual(body.count(b'name="image[]"'), 2)
        self.assertIn(b'1024x1536', body)
        for word in (b'Inter Tight', b'lunarisflow.com', b'We are hiring', b'Portrait 4:5', b'middle 80%', b'existing designs of this brand'):
            self.assertIn(word, body)
        self.assertEqual(d['ratio'], '4:5'); self.assertNotIn('image_note', d)
        path = settings.MEDIA_ROOT / f"{d['id']}.png"
        try: self.assertEqual(Image.open(BytesIO(path.read_bytes())).size, (1024, 1280))
        finally: path.unlink(missing_ok=True)

    def test_without_reference_images_plain_generation_is_used(self):
        from django.conf import settings
        r, calls = self.openai_run(lambda req, img: img, ratio='1.91:1', refs=0)
        gen = [c for c in calls if c[0].endswith('/images/generations')]
        self.assertEqual(len(gen), 1); self.assertEqual(json.loads(gen[0][2])['size'], '1536x1024')
        self.assertNotIn('existing designs', json.loads(gen[0][2])['prompt'])
        (settings.MEDIA_ROOT / f"{r.json()[0]['id']}.png").unlink(missing_ok=True)

    def test_refused_edit_falls_back_and_says_so(self):
        from django.conf import settings
        def handler(req, img):
            import io, urllib.error
            if req.full_url.endswith('/images/edits'):
                raise urllib.error.HTTPError(req.full_url, 400, 'bad', {}, io.BytesIO(b'{"error":{"message":"edits not allowed for this key"}}'))
            return img
        r, calls = self.openai_run(handler, ratio='16:9')
        d = r.json()[0]
        self.assertEqual(r.status_code, 201); self.assertTrue(d['image_url'])
        self.assertIn('Reference images could not be used', d['image_note'])
        self.assertEqual([c[0].rsplit('/', 1)[1] for c in calls], ['responses', 'edits', 'generations'])
        (settings.MEDIA_ROOT / f"{d['id']}.png").unlink(missing_ok=True)

    def test_image_endpoint_changes_format_and_regenerate_keeps_it(self):
        from django.conf import settings
        r, _ = self.openai_run(lambda req, img: img, ratio='1:1', refs=0)
        d = r.json()[0]
        seen = []
        def fake(prompt, ratio='1:1', refs=()):
            seen.append(ratio); return self.png((1536, 1024)), ''
        with patch('backend.services.openai_image', fake), patch.dict('os.environ', {'OPENAI_API_KEY': 'sk', 'IMAGE_PROVIDER': 'openai'}):
            self.client.post(f"/api/drafts/{d['id']}/image", {'ratio': '16:9'}, format='json')
            self.client.post(f"/api/drafts/{d['id']}/image", {}, format='json')
            bad = self.client.post(f"/api/drafts/{d['id']}/image", {'ratio': '3:7'}, format='json')
        self.assertEqual(seen, ['16:9', '16:9']); self.assertEqual(bad.status_code, 400)
        (settings.MEDIA_ROOT / f"{d['id']}.png").unlink(missing_ok=True)

    def test_gemini_gets_the_aspect_ratio(self):
        from backend import services
        sent = []
        with patch('backend.services.gemini_call', lambda body: sent.append(body) or {'output_image': {'data': __import__('base64').b64encode(jpeg_bytes()).decode()}}):
            services.gemini_image('P', '4:5'); services.gemini_image('P', '1.91:1'); services.gemini_image('P')
        self.assertEqual([b['response_format']['aspect_ratio'] for b in sent], ['4:5', '16:9', '1:1'])

    def test_deleting_project_removes_reference_images(self):
        from backend import brand
        mine = self.personal_project(self.alice)
        a = self.upload(self.as_user(self.alice), project=mine).json()['assets'][0]
        self.assertTrue(brand.asset_path(str(mine.pk), a['id']))
        self.assertEqual(self.as_user(self.alice).delete(f'/api/projects/{mine.pk}').status_code, 204)
        self.assertFalse(brand.folder(str(mine.pk)).exists())

    def test_generate_rejects_unknown_ratio(self):
        self.assertEqual(self.post_with_ratio('2:1').status_code, 400)


class ThemeAndFooterTests(Base):
    """Dark and light references are never mixed up or favoured by upload order; the footer is demanded in every image prompt."""
    DARK, LIGHT = (10, 24, 42), (238, 244, 250)
    png, upload = BrandAssetTests.png, BrandAssetTests.upload

    def setUp(self):
        super().setUp()
        shades = [(10 + 4 * i, 24, 42) for i in range(5)] + [(238, 244, 250), (230, 240, 248)]           # dark ones uploaded first, like in real life; all different
        for c in shades:
            self.upload(data=self.png(color=c))
        self.project.refresh_from_db()
        self.project.payload.update(web_search=False, footer='lunarisflow.com'); self.project.save()

    def assets(self):
        self.project.refresh_from_db(); return self.project.payload['assets']

    def test_tone_detection_and_theme_plan(self):
        from backend import brand
        pid = str(self.project.pk); assets = self.assets()
        self.assertEqual(sorted(brand.tones(pid, assets).values()), ['dark'] * 5 + ['light'] * 2)
        self.assertEqual(brand.plan_themes(pid, assets, 'dark', 3), ['dark'] * 3)
        auto = brand.plan_themes(pid, assets, 'auto', 5)
        self.assertEqual(set(auto), {'dark', 'light'}); self.assertTrue(all(a != b for a, b in zip(auto, auto[1:])))   # alternates
        self.assertEqual(brand.plan_themes(pid, assets[:5], 'auto', 3), [''] * 3)                       # only dark uploaded: no theme forced

    def test_references_follow_the_theme_and_ignore_upload_order(self):
        from backend import brand
        from io import BytesIO
        from PIL import Image
        pid = str(self.project.pk); assets = self.assets()
        def tones(refs): return {brand.tone_of(BytesIO(r)) for r in refs}
        for theme, want in (('light', 'light'), ('dark', 'dark')):
            refs = brand.reference_images(pid, assets, '4:5', theme)
            self.assertEqual(tones(refs), {want}); self.assertEqual(len(refs), 2 if theme == 'light' else 4)
        runs = [frozenset(brand.reference_images(pid, assets[:5], '4:5', 'dark')) for _ in range(80)]
        self.assertGreater(len(set(runs)), 1)                                         # not always the same 4 images
        self.assertEqual(len(set().union(*runs)), 5)                                  # every uploaded image gets used, not only the first ones

    def run_generate(self, ratio='4:5', theme='auto', count=4):
        from django.conf import settings
        sent = []
        def fake(prompt, ratio='1:1', refs=()):
            sent.append((prompt, ratio, list(refs))); return self.png((1024, 1536)), ''
        posts = {'posts': [{'title': f'T{i}', 'text': 'B', 'image_text': f'Headline {i}'} for i in range(count)]}
        text = {'output': [{'content': [{'type': 'output_text', 'text': json.dumps(posts)}]}]}
        class R:
            def __init__(s, b): s.b = b
            def __enter__(s): return s
            def __exit__(s, *a): return False
            def read(s, *a): return json.dumps(s.b).encode()
        with patch('backend.services.urllib.request.urlopen', lambda req, timeout=0: R(text)), patch('backend.services.openai_image', fake), \
                patch.dict('os.environ', {'OPENAI_API_KEY': 'sk', 'GEMINI_API_KEY': '', 'TEXT_PROVIDER': 'openai', 'IMAGE_PROVIDER': 'openai'}):
            r = self.client.post(f'/api/projects/{self.project.pk}/generate', {'image': True, 'count': count, 'ratio': ratio, 'theme': theme}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        for d in r.json(): (settings.MEDIA_ROOT / f"{d['id']}.png").unlink(missing_ok=True)
        return r.json(), sent

    def test_auto_mixes_dark_and_light_and_matches_references(self):
        from backend import brand
        from io import BytesIO
        drafts, sent = self.run_generate(count=4)
        themes = [d['theme'] for d in drafts]
        self.assertEqual(set(themes), {'dark', 'light'}); self.assertTrue(all(a != b for a, b in zip(themes, themes[1:])))
        for d, (prompt, ratio, refs) in zip(drafts, sent):
            self.assertEqual({brand.tone_of(BytesIO(x)) for x in refs}, {d['theme']})              # references of the same look only
            self.assertIn('Theme of this image: ' + d['theme'].upper(), prompt)

    def test_chosen_theme_is_kept_for_all_posts_and_on_regenerate(self):
        drafts, sent = self.run_generate(theme='light', count=3)
        self.assertEqual({d['theme'] for d in drafts}, {'light'})
        self.assertTrue(all('Theme of this image: LIGHT' in s[0] for s in sent))
        from django.conf import settings
        with patch('backend.services.openai_image', lambda prompt, ratio='1:1', refs=(): (sent.append((prompt, ratio, list(refs))) or (self.png((1024, 1536)), ''))), \
                patch.dict('os.environ', {'OPENAI_API_KEY': 'sk', 'IMAGE_PROVIDER': 'openai'}):
            self.client.post(f"/api/drafts/{drafts[0]['id']}/image", {'theme': 'dark'}, format='json')
            self.client.post(f"/api/drafts/{drafts[0]['id']}/image", {}, format='json')
        self.assertTrue(all('Theme of this image: DARK' in s[0] for s in sent[-2:]))                 # new choice sticks on the next regenerate
        for d in drafts: (settings.MEDIA_ROOT / f"{d['id']}.png").unlink(missing_ok=True)

    def test_footer_is_demanded_in_every_image_inside_the_safe_area(self):
        for ratio, margin in (('1:1', 6), ('4:5', 13), ('1.91:1', 17), ('16:9', 13)):
            _, sent = self.run_generate(ratio=ratio, count=3)
            self.assertEqual(len(sent), 3)
            for prompt, r, _ in sent:
                self.assertIn('MANDATORY', prompt); self.assertIn('"lunarisflow.com"', prompt)
                self.assertIn(f'about {margin}% of the image height above the bottom edge', prompt)
                self.assertNotIn('at the bottom edge reading', prompt)
        self.project.refresh_from_db(); self.project.payload['footer'] = ''; self.project.save()
        _, sent = self.run_generate(count=1)
        self.assertNotIn('footer line', sent[0][0])

    def test_generate_rejects_unknown_theme(self):
        r = self.client.post(f'/api/projects/{self.project.pk}/generate', {'theme': 'blue'}, format='json')
        self.assertEqual(r.status_code, 400)


class AuditFixTests(Base):
    """v25: edits made while an image is generated are kept; cadence failures are shown on the draft; the scheduler only looks at scheduled drafts."""
    def draft(self, status='Draft', **kw):
        d = Draft(project=self.project)
        d.payload = dict(id=str(d.id), project_id=str(self.project.pk), title='T', text='Original text', image_prompt='', image_url='', sources=[], status=status, created=timezone.now().isoformat(), updated=timezone.now().isoformat(), **kw)
        d.save(); return d

    def test_edit_during_image_generation_is_kept(self):
        d = self.draft()
        def slow_openai(prompt, ratio='1:1', refs=()):
            # the person edits the text while the image is being made
            fresh = Draft.objects.get(pk=d.pk); fresh.payload['text'] = 'Edited meanwhile'; fresh.save()
            from PIL import Image; from io import BytesIO
            out = BytesIO(); Image.new('RGB', (64, 64), (20, 20, 80)).save(out, 'PNG'); return out.getvalue(), ''
        with patch.dict('os.environ', {'IMAGE_PROVIDER': 'openai', 'OPENAI_API_KEY': 'k'}), patch('backend.services.openai_image', side_effect=slow_openai):
            r = self.client.post(f'/api/drafts/{d.pk}/image', {'ratio': '1:1'}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        data = Draft.objects.get(pk=d.pk).payload
        self.assertEqual(data['text'], 'Edited meanwhile'); self.assertTrue(data['image_url'])
        from django.conf import settings
        (settings.BASE_DIR / 'data' / 'images' / f'{d.pk}.png').unlink(missing_ok=True)

    def test_cadence_failure_is_visible_on_the_draft(self):
        self.company_connection()
        d = self.approved_draft(self.project, revision='old-revision')   # the connection changed after approval
        self.project.payload['cadence'] = {'interval': 1, 'times': ['09:00'], 'timezone': 'UTC', 'enabled': True, 'generate': False, 'image': False, 'anchor': '2020-01-01', 'next_run': '2020-01-01T09:00:00+00:00'}
        self.project.save()
        cadence.tick()
        data = Draft.objects.get(pk=d.pk).payload
        self.assertEqual(data['status'], 'Approved'); self.assertIn('Reapprove', data['publish_error'])

    def test_scheduler_ignores_other_statuses(self):
        d = self.draft(status='Draft', scheduled_at=(timezone.now() - timedelta(hours=1)).isoformat())
        with patch('backend.cadence.publish_draft') as pub:
            cadence.tick(); pub.assert_not_called()


class ResolveUncertainTests(Base):
    def stuck(self):
        d = Draft(project=self.project)
        d.payload = dict(id=str(d.id), project_id=str(self.project.pk), title='T', text='x', image_url='', sources=[], status='Publishing', publish_error='uncertain', created=timezone.now().isoformat(), updated=timezone.now().isoformat())
        d.save(); return d

    def test_mark_published_and_not_published(self):
        d = self.stuck()
        r = self.client.post(f'/api/drafts/{d.pk}/resolve', {'outcome': 'published'}, format='json')
        self.assertEqual(r.status_code, 200); self.assertEqual(Draft.objects.get(pk=d.pk).payload['status'], 'Published')
        self.assertNotIn('publish_error', Draft.objects.get(pk=d.pk).payload)
        d2 = self.stuck()
        self.assertEqual(self.client.post(f'/api/drafts/{d2.pk}/resolve', {'outcome': 'not_published'}, format='json').json()['status'], 'Approved')

    def test_only_for_stuck_posts_and_valid_outcome(self):
        d = self.stuck()
        self.assertEqual(self.client.post(f'/api/drafts/{d.pk}/resolve', {'outcome': 'x'}, format='json').status_code, 400)
        self.client.post(f'/api/drafts/{d.pk}/resolve', {'outcome': 'published'}, format='json')
        self.assertEqual(self.client.post(f'/api/drafts/{d.pk}/resolve', {'outcome': 'published'}, format='json').status_code, 409)

    def test_other_users_cannot_resolve(self):
        p = self.personal_project(self.alice); d = Draft(project=p)
        d.payload = dict(id=str(d.id), project_id=str(p.pk), status='Publishing', text='x', title='T'); d.save()
        self.assertEqual(self.as_user(self.bob).post(f'/api/drafts/{d.pk}/resolve', {'outcome': 'published'}, format='json').status_code, 404)


class RecolorTests(Base):
    def test_palette_overrides_reference_colors(self):
        from . import services as sv
        p = dict(self.project.payload, colors=['#112233', '#ff8800'], footer='example.de', fonts='Inter')
        pr = sv.image_prompt_for(p, {'text': 'x', 'image_text': 'Head'}, False, '1:1', True, 'dark')
        self.assertIn('NOT their colors', pr); self.assertIn('#112233', pr); self.assertIn('example.de', pr); self.assertIn('Inter', pr)
        self.assertNotIn('NOT their colors', sv.image_prompt_for(dict(p, colors=[], color=''), {'text': 'x'}, False, '1:1', True, 'dark'))


class PaletteRuleTests(Base):
    def prompt(self, cols, theme):
        from . import services as sv
        return sv.image_prompt_for(dict(self.project.payload, colors=cols), {'text': 'x'}, False, '1:1', True, theme)

    def test_dark_and_light_roles(self):
        pr = self.prompt(['#6d28d9', '#ffffff', '#9ca3af', '#1e1b4b'], 'dark')
        self.assertIn('ONLY these exact colors', pr); self.assertIn('Dark palette colors: #1e1b4b.', pr); self.assertIn('Light palette colors: #ffffff', pr)
        self.assertIn('no black, no white or grey unless', pr); self.assertIn('chromatic-aberration', pr); self.assertIn('DARK palette colors', pr)
        self.assertNotIn('navy', pr)

    def test_no_dark_color_never_black(self):
        pr = self.prompt(['#a78bfa', '#ffffff'], 'dark')
        self.assertIn('darkest palette color, never black', pr)
        self.assertIn('the lightest palette color', self.prompt(['#1e1b4b', '#6d28d9'], 'light'))


class PriorityInstructionTests(Base):
    def prompt(self, brand='', brief='', text='', foot=''):
        from . import services as sv
        p = dict(self.project.payload, brand=brand, footer=foot, colors=['#1e1b4b', '#ffffff'])
        return sv.image_prompt_for(p, {'text': 'Post body', 'image_brief': brief, 'image_text': text}, False, '1:1', False, 'dark')

    def test_user_rules_come_last_and_override(self):
        pr = self.prompt(brand='Do not add any text on the image.', foot='x.de')
        self.assertIn('PRIORITY INSTRUCTIONS', pr); self.assertTrue(pr.rstrip().endswith('Do not add any text on the image.'))
        self.assertIn('unless the PRIORITY INSTRUCTIONS below forbid text', pr)
        self.assertLess(pr.index('footer line reading'), pr.index('PRIORITY INSTRUCTIONS'))

    def test_box_instruction_and_both_prompts(self):
        pr = self.prompt(brand='Add a box with the text Free demo.', brief='Use a purple glow.')
        self.assertIn('Project image prompt: Add a box with the text Free demo.', pr); self.assertIn('Image prompt for this post: Use a purple glow.', pr)

    def test_no_user_prompt_no_block(self):
        self.assertNotIn('PRIORITY INSTRUCTIONS (', self.prompt())


class ReferenceBackgroundTests(Base):
    def test_prompt_demands_the_reference_background(self):
        from . import services as sv
        p = dict(self.project.payload, colors=['#6d28d9', '#ffffff'])
        pr = sv.image_prompt_for(p, {'text': 'x'}, False, '1:1', True, 'light')
        self.assertIn('BACKGROUND must be rebuilt as richly', pr); self.assertIn('Recoloring never means simplifying', pr)
        self.assertNotIn('BACKGROUND must be rebuilt', sv.image_prompt_for(p, {'text': 'x'}, False, '1:1', False, 'light'))
