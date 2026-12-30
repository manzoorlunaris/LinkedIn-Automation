import json
import os
import socket
from datetime import datetime, timedelta, timezone as tz
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from . import emailgen, llm, mailbox, matching, netutil, pipeline, research, sources
from .models import Company, Contact, FocusArea, JobPosting, LeadSettings, OutreachEmail, SearchRun

BA_LIST = {'stellenangebote': [
    {'refnr': '10001-ABC-S', 'titel': 'Full Stack Entwickler (m/w/d)', 'arbeitgeber': 'Muster Software GmbH',
     'arbeitsort': {'plz': '80331', 'ort': 'München'}, 'aktuelleVeroeffentlichungsdatum': '2026-12-10'},
    {'refnr': '10002-ABC-S', 'titel': 'Backend Developer', 'arbeitgeber': 'Randstad Deutschland GmbH', 'arbeitsort': {'ort': 'Berlin'}},
    {'refnr': '10003-ABC-S', 'titel': 'Buchhalter', 'arbeitgeber': 'Zahlen AG', 'arbeitsort': {'ort': 'Köln'}},
    {'titel': 'broken row without refnr'}]}
BA_DETAIL = {'stellenangebote': None, 'stellenbeschreibung': '<p>Wir suchen Python und Django Know-how. Bewerbung an jobs@muster-software.de</p>',
             'arbeitgeber': 'Muster Software GmbH'}
ARBEITNOW = {'data': [
    {'slug': 'react-dev-wien', 'company_name': 'Alpen Apps GmbH', 'title': 'Frontend Developer React', 'description': '<p>React und TypeScript</p>',
     'url': 'https://www.arbeitnow.com/jobs/react-dev-wien', 'location': 'Wien', 'created_at': int(__import__('time').time()) - 86400},
    {'slug': 'devops-hh', 'company_name': 'Nord Cloud GmbH', 'title': 'DevOps Engineer', 'description': 'Kubernetes', 'url': 'https://www.arbeitnow.com/jobs/devops-hh',
     'location': 'Hamburg', 'created_at': int(__import__('time').time()) - 86400}], 'links': {'next': None}}
EURES = {'jvs': [{'id': 'EU-1', 'title': 'Backend Engineer Java', 'employer': {'name': 'Swiss Data AG'}, 'locationMap': {'ch': ['Zürich']},
                  'description': 'Java Spring', 'creationDate': '2026-12-08'}]}


def fake_http(method, url, params=None, body=None, headers=None):
    if 'jobdetails' in url:
        return BA_DETAIL
    if 'rest.arbeitsagentur' in url:
        return BA_LIST if params and params.get('was') and 'full' in params['was'].lower() else {'stellenangebote': []}
    if 'arbeitnow' in url:
        return ARBEITNOW
    if 'europa.eu' in url:
        return EURES if 'backend' in json.dumps(body).lower() else {'jvs': []}
    raise AssertionError(url)


class Base(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('lead-user', password='x')
        self.client = APIClient(); self.client.force_login(self.user)
        patcher = mock.patch('leads.pipeline.time.sleep'); patcher.start(); self.addCleanup(patcher.stop)
        bg = mock.patch.object(pipeline, 'BACKGROUND', False); bg.start(); self.addCleanup(bg.stop)    # waiting list runs inline in tests
        s = LeadSettings.get()
        s.sender_name, s.company_name, s.sender_role = 'Max Beispiel', 'Beispiel Dev GmbH', 'Geschäftsführer'
        s.save()


class MatchingTests(TestCase):
    def test_title_match_variants(self):
        kw = ['Full Stack Entwickler']
        self.assertTrue(matching.title_matches('Fullstack-Entwickler (m/w/d)', kw))
        self.assertTrue(matching.title_matches('Senior Full-Stack Entwickler', kw))
        self.assertFalse(matching.title_matches('Buchhalter', kw))
        self.assertFalse(matching.title_matches('Praktikum Full Stack Entwickler', kw, ['Praktikum']))

    def test_agency_and_dedupe(self):
        self.assertTrue(matching.is_agency('Randstad Deutschland GmbH'))
        self.assertTrue(matching.is_agency('Müller Personaldienstleistungen'))
        self.assertFalse(matching.is_agency('Muster Software GmbH'))
        a = matching.dedupe_key('Muster Software GmbH', 'Full Stack Entwickler (m/w/d)', '80331 München')
        b = matching.dedupe_key('Muster Software', 'Full Stack Entwickler', 'München')
        self.assertEqual(a, b)

    def test_country(self):
        self.assertEqual(matching.detect_country('Zürich'), 'CH')
        self.assertEqual(matching.detect_country('Wien'), 'AT')
        self.assertEqual(matching.detect_country('Hamburg', 'DE'), 'DE')


class NetTests(TestCase):
    def test_blocks_private_and_bad_schemes(self):
        for url in ['http://127.0.0.1/', 'http://localhost/', 'http://169.254.169.254/latest', 'http://10.0.0.5/', 'file:///etc/passwd', 'ftp://x.de', 'http://[::1]/']:
            with self.assertRaises(netutil.UnsafeURL, msg=url):
                netutil.check_public_url(url)

    def test_blocks_redirect_to_private(self):
        class R:
            status_code, is_redirect, headers, encoding = 302, True, {'Location': 'http://127.0.0.1/admin'}, 'utf-8'
            def close(self): pass
        with mock.patch('leads.netutil.socket.getaddrinfo', return_value=[(2, 1, 6, '', ('93.184.216.34', 80))]), \
                mock.patch('leads.netutil.requests.get', return_value=R()):
            with self.assertRaises(netutil.UnsafeURL):
                netutil.safe_get('http://example.test/')

    def test_html_parse_and_emails(self):
        html = '<html><title>X</title><script>var a="a@b.de"</script><body><p>Kontakt: info(at)firma.de</p><a href="mailto:ceo@firma.de?subject=x">Mail</a><a href="/impressum">Impressum</a></body></html>'
        page = netutil.parse_html(html, 'https://firma.de/')
        self.assertIn('info@firma.de', netutil.find_emails(page.text))
        self.assertEqual(page.emails, ['ceo@firma.de'])
        self.assertNotIn('a@b.de', page.text)
        self.assertEqual(page.links[0][0], 'https://firma.de/impressum')


class SourceParserTests(TestCase):
    @mock.patch('leads.sources.http_json', side_effect=fake_http)
    def test_parsers(self, _):
        ba = sources.search_bundesagentur('full stack')
        self.assertEqual(len(ba), 3)
        self.assertEqual(ba[0]['url'], 'https://www.arbeitsagentur.de/jobsuche/jobdetail/10001-ABC-S')
        self.assertEqual(ba[0]['location'], '80331, München')
        an = sources.fetch_arbeitnow(pages=1)
        self.assertEqual([r['country'] for r in an], ['AT', 'DE'])
        eu = sources.search_eures('backend')
        self.assertEqual(eu[0]['country'], 'CH')
        row = sources.enrich_bundesagentur(dict(source_id='10001-ABC-S', company='Muster Software GmbH'))
        self.assertEqual(row['contact_email'], 'jobs@muster-software.de')
        self.assertIn('Django', row['description'])


class WebSearchTests(Base):
    def test_only_cited_urls_survive(self):
        data = {'jobs': [
            {'title': 'Full Stack Entwickler', 'company': 'Echt GmbH', 'location': 'Zürich', 'country': 'CH', 'url': 'https://www.echt.ch/jobs/fs-1?utm=x', 'posted': '2026-12-17', 'summary': 'React und Django.'},
            {'title': 'Full Stack Entwickler', 'company': 'Erfunden AG', 'location': 'Bern', 'country': 'CH', 'url': 'https://erfunden.ch/jobs/1', 'summary': 'x'},
            {'title': 'Backend Developer', 'company': 'Indeed', 'location': 'Wien', 'country': 'AT', 'url': 'https://echt.ch/jobs/fs-1'},
            {'title': 'Dev', 'company': 'Ohne Url GmbH', 'url': 'javascript:alert(1)'}]}
        with mock.patch('leads.llm.search_json', return_value=(data, ['https://echt.ch/jobs/fs-1'])):
            rows, info = sources.search_web('Full Stack', ['Full Stack Entwickler'], ['CH'], 7)
        self.assertEqual([r['company'] for r in rows], ['Echt GmbH'])
        self.assertEqual(rows[0]['source'], 'websearch')
        self.assertEqual(rows[0]['country'], 'CH')
        self.assertEqual((info['returned'], info['kept']), (4, 1))

    @mock.patch('leads.sources.http_json', side_effect=sources.SourceError('HTTP 500'))
    def test_search_run_includes_web_source(self, _):
        row = dict(source='websearch', source_id='https://echt.ch/jobs/fs-1', title='Full Stack Entwickler', company='Echt GmbH', description='Django',
                   location='Zürich', country='CH', url='https://echt.ch/jobs/fs-1', posted_at=None, company_website='', contact_email='', contact_name='', external_url='')
        with mock.patch('leads.llm.ready', return_value=True), mock.patch('leads.pipeline.kick', return_value=0), mock.patch('leads.sources.search_web', return_value=([row], {'returned': 1, 'kept': 1, 'dropped': {'invalid': 0, 'no_url_cited': 0}})),                 mock.patch('leads.netutil.safe_get', side_effect=netutil.UnsafeURL('blocked')):
            r = self.client.post('/api/leads/search', {}, format='json').json()
        self.assertGreaterEqual(r['stats']['websearch']['new'], 1)
        self.assertTrue(JobPosting.objects.filter(source='websearch', company_name='Echt GmbH').exists())


class SearchTests(Base):
    @mock.patch('leads.sources.http_json', side_effect=fake_http)
    def test_search_saves_all_and_dedupes(self, _):
        FocusArea.objects.all().delete()
        FocusArea.objects.create(name='Full Stack', keywords='Full Stack Entwickler', exclude='Praktikum')
        FocusArea.objects.create(name='Backend', keywords='Backend Developer, Backend Engineer')
        FocusArea.objects.create(name='Frontend', keywords='Frontend Developer')
        FocusArea.objects.create(name='DevOps', keywords='DevOps Engineer')
        r = self.client.post('/api/leads/search', {}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        titles = set(JobPosting.objects.values_list('title', flat=True))
        self.assertIn('Full Stack Entwickler (m/w/d)', titles)
        self.assertIn('Frontend Developer React', titles)
        self.assertIn('Backend Engineer Java', titles)
        self.assertNotIn('Buchhalter', titles)
        agency = JobPosting.objects.get(title='Backend Developer')
        self.assertEqual(agency.status, 'Skipped')
        count = JobPosting.objects.count()
        self.client.post('/api/leads/search', {}, format='json')
        self.assertEqual(JobPosting.objects.count(), count)
        self.assertEqual(JobPosting.objects.get(title__startswith='Full Stack').contact_email, 'jobs@muster-software.de')

    @mock.patch('leads.sources.http_json', side_effect=sources.SourceError('HTTP 500'))
    def test_source_failure_is_recorded_not_fatal(self, _):
        r = self.client.post('/api/leads/search', {}, format='json')
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.json()['stats']['arbeitnow']['error'], 'HTTP 500')
        self.assertEqual(r.json()['status'], 'done')


GOOD_MAIL = {'subject': 'Verstärkung für Ihr Backend-Team bei Muster Software',
             'body': ('Guten Tag Anna Muster,\n\nIhre Ausschreibung für einen Full Stack Entwickler mit Python und Django ist mir aufgefallen. '
                      'Gerade bei einem Stack wie Ihrem dauert die Suche nach einer Festanstellung oft Monate, und das Projekt wartet in der Zwischenzeit.\n\n'
                      'Wir stellen Unternehmen einen dedizierten externen Entwickler zur Seite, der wie ein fester Teil Ihres Teams arbeitet. '
                      'Er kann innerhalb weniger Tage starten, Sie sparen sich den Aufwand der Personalsuche und binden sich nur monatlich. '
                      'So kommt Ihr Produkt voran, ohne dass Sie eine weitere Stelle dauerhaft besetzen müssen.\n\n'
                      'Hätten Sie Interesse an einem kurzen Gespräch von etwa 15 Minuten? Dann erkläre ich Ihnen gern, wie das konkret aussieht.\n\nFreundliche Grüße\nMax')}
HOME = '<html><body><a href="/impressum">Impressum</a><a href="/kontakt">Kontakt</a><p>Muster Software baut Django Plattformen für Logistik.</p></body></html>'
IMPRESSUM = '<html><body><h1>Impressum</h1><p>Muster Software GmbH</p><p>Geschäftsführer: Anna Muster</p><p>E-Mail: anna.muster@muster-software.de</p><p>info@muster-software.de</p><p>Telefon: +49 89 123456</p></body></html>'


def fake_page(url, *a, **k):
    if url.rstrip('/').endswith('impressum'):
        return url, IMPRESSUM
    if url.rstrip('/').endswith('kontakt'):
        return url, IMPRESSUM
    if 'robots' in url:
        raise netutil.UnsafeURL('none')
    return url, HOME


GOOD_MAIL_EN = {'subject': 'Extra backend capacity for Muster Software',
                'body': ('Hello Anna Muster,\n\nI noticed your opening for a Full Stack Developer working with Python and Django. '
                         'Finding a permanent hire for a stack like yours often takes months, and the product waits in the meantime.\n\n'
                         'We place a dedicated external developer next to your team, who works as a permanent part of it. '
                         'He can start within a few days, you skip the effort of recruiting, and the terms stay monthly. '
                         'That way your roadmap keeps moving without another permanent role to fill.\n\n'
                         'Would you be open to a short call of about 15 minutes? I would gladly show you what this looks like in practice.\n\nBest regards\nMax')}


def fake_ai(instructions, payload, web_search=False):
    if 'first-contact B2B email in English' in instructions:
        return dict(GOOD_MAIL_EN)
    if 'first-contact B2B email' in instructions:
        return dict(GOOD_MAIL)
    if 'research a company' in instructions:
        return {'summary': 'Builds Django platforms.', 'offering': 'Logistics software', 'projects': '', 'needs': 'Python developers',
                'tech_stack': ['Django'], 'decision_makers': [{'name': 'Anna Muster', 'role': 'Geschäftsführerin'}, {'name': 'Invented Person', 'role': 'CEO'}]}
    return {'website': ''}


class PipelineTests(Base):
    def make_job(self, **kw):
        d = dict(source='bundesagentur', source_id='J1', dedupe_key='k1', company_name='Muster Software GmbH', title='Full Stack Entwickler',
                 description='Python Django', url='https://www.arbeitsagentur.de/jobsuche/jobdetail/J1', company_website='https://muster-software.de')
        d.update(kw)
        return JobPosting.objects.create(**d)

    def run_pipeline(self, job):
        with mock.patch('leads.netutil.safe_get', side_effect=fake_page), mock.patch('leads.llm.complete_json', side_effect=fake_ai), \
                mock.patch('leads.llm.ready', return_value=True):
            pipeline.start_process(job.id, background=False)
        job.refresh_from_db()

    def test_full_pipeline_creates_accurate_draft(self):
        job = self.make_job()
        self.run_pipeline(job)
        self.assertEqual(job.pipeline, 'idle', job.pipeline_error)
        self.assertEqual(job.status, 'Drafted')
        email = job.emails.get()
        self.assertEqual(email.to_email, 'anna.muster@muster-software.de')
        self.assertEqual(email.to_name, 'Anna Muster')
        self.assertEqual(email.status, 'Draft')
        self.assertEqual(email.source, 'bundesagentur')
        self.assertIn('Bundesagentur', email.source_label)
        for ch in '\u2014\u2013':
            self.assertNotIn(ch, email.body + email.subject)
        self.assertTrue(email.body.rstrip().endswith('Beispiel Dev GmbH'))
        company = Company.objects.get()
        self.assertEqual(company.research_status, 'done')
        names = [c.name for c in company.contacts.all()]
        self.assertIn('Anna Muster', names)
        self.assertNotIn('Invented Person', names)    # name not present in fetched text
        for c in company.contacts.exclude(email=''):
            self.assertTrue(c.email.endswith('@muster-software.de'))

    def test_posting_email_has_priority_and_unknown_email_never_invented(self):
        job = self.make_job(contact_email='bewerbung@muster-software.de', company_website='')
        self.run_pipeline(job)
        self.assertEqual(job.emails.get().to_email, 'bewerbung@muster-software.de')
        job2 = self.make_job(source_id='J2', dedupe_key='k2', company_name='Ohne Seite AG', company_website='')
        with mock.patch('leads.netutil.safe_get', side_effect=netutil.UnsafeURL('x')), mock.patch('leads.llm.complete_json', side_effect=fake_ai), \
                mock.patch('leads.llm.ready', return_value=True):
            pipeline.start_process(job2.id, background=False)
        e = job2.emails.get()
        self.assertEqual(e.to_email, '')
        self.assertTrue(any('No verified email' in w for w in e.warnings))

    def test_needs_sender_settings(self):
        LeadSettings.objects.update(sender_name='')
        job = self.make_job()
        r = self.client.post(f'/api/leads/jobs/{job.id}/process')
        self.assertEqual(r.status_code, 400)

    def test_ai_missing_reports_failure(self):
        job = self.make_job()
        with mock.patch('leads.netutil.safe_get', side_effect=fake_page), mock.patch('leads.llm.complete_json', side_effect=fake_ai), \
                mock.patch('leads.llm.ready', return_value=False):
            pipeline.process_job(job.id)
        job.refresh_from_db()
        self.assertEqual(job.pipeline, 'failed')
        self.assertIn('AI is not configured', job.pipeline_error)

    def test_regenerate_replaces_open_draft(self):
        job = self.make_job()
        self.run_pipeline(job)
        self.run_pipeline(job)
        self.assertEqual(job.emails.filter(status='Draft').count(), 1)
        self.assertEqual(job.emails.filter(status='Discarded').count(), 1)


class EmailTextTests(TestCase):
    def test_sanitizer_removes_dashes_markdown_emoji(self):
        raw = 'Guten Tag,\n\nwir bieten Entwickler \u2014 flexibel \u2013 schnell - und günstig 🚀.\n\n**Fett** und Full-Stack bleibt.'
        out = emailgen.sanitize_german(raw)
        for ch in '\u2014\u2013\U0001F680*':
            self.assertNotIn(ch, out)
        self.assertIn('Full-Stack', out)
        self.assertNotIn(' - ', out)

    def test_bad_ai_draft_is_regenerated_then_flagged(self):
        s = LeadSettings.get(); s.sender_name, s.company_name = 'A B', 'C GmbH'; s.save()
        job = JobPosting.objects.create(source='arbeitnow', source_id='x', dedupe_key='x', company_name='Foo GmbH', title='Dev')
        company = Company.objects.create(name='Foo GmbH', key='foo')
        calls = []
        def ai(instr, payload, web_search=False):
            calls.append(instr)
            return {'subject': 'Hi', 'body': 'Hello there [Name], we have developers.'}
        with mock.patch('leads.llm.complete_json', side_effect=ai):
            subject, body, warnings = emailgen.generate_email(job, company)
        self.assertEqual(len(calls), 2)
        self.assertTrue(any('Quality check' in w for w in warnings))


class ApiTests(Base):
    def test_auth_required(self):
        c = APIClient()
        for path in ['/api/leads/overview', '/api/leads/jobs', '/api/leads/emails', '/api/leads/settings', '/api/leads/companies']:
            self.assertEqual(c.get(path).status_code, 403, path)
        self.assertEqual(c.post('/api/leads/search').status_code, 403)

    def test_csrf_enforced(self):
        c = APIClient(enforce_csrf_checks=True); c.force_login(self.user)
        self.assertEqual(c.post('/api/leads/search', {}, format='json').status_code, 403)

    def test_seeded_focus_areas_and_crud(self):
        names = [a['name'] for a in self.client.get('/api/leads/focus-areas').json()]
        self.assertIn('Full Stack', names)
        r = self.client.post('/api/leads/focus-areas', {'name': 'Data', 'keywords': 'Data Engineer', 'countries': ['DE']}, format='json')
        self.assertEqual(r.status_code, 201)
        self.assertEqual(self.client.post('/api/leads/focus-areas', {'name': 'data', 'keywords': 'x'}, format='json').status_code, 400)
        self.assertEqual(self.client.post('/api/leads/focus-areas', {'name': 'Z', 'keywords': 'x', 'countries': ['US']}, format='json').status_code, 400)
        self.assertEqual(self.client.delete(f"/api/leads/focus-areas/{r.json()['id']}").status_code, 204)

    def test_email_workflow_and_validation(self):
        job = JobPosting.objects.create(source='arbeitnow', source_id='x', dedupe_key='x', company_name='Foo GmbH', title='Dev')
        e = OutreachEmail.objects.create(job=job, subject='S', body='B', source='arbeitnow')
        self.assertEqual(self.client.post(f'/api/leads/emails/{e.id}/transition', {'status': 'Approved'}, format='json').status_code, 400)  # no recipient
        self.assertEqual(self.client.put(f'/api/leads/emails/{e.id}', {'subject': 'S', 'body': 'B', 'to_email': 'not-an-email'}, format='json').status_code, 400)
        ok = self.client.put(f'/api/leads/emails/{e.id}', {'subject': 'S2', 'body': 'B2', 'to_email': 'Boss@Foo.de'}, format='json')
        self.assertEqual(ok.json()['to_email'], 'boss@foo.de')
        self.assertEqual(self.client.post(f'/api/leads/emails/{e.id}/transition', {'status': 'Approved'}, format='json').json()['status'], 'Approved')
        self.assertEqual(self.client.post(f'/api/leads/emails/{e.id}/transition', {'status': 'Sent'}, format='json').json()['status'], 'Sent')
        job.refresh_from_db()
        self.assertEqual(job.status, 'Contacted')
        self.assertEqual(self.client.post(f'/api/leads/emails/{e.id}/transition', {'status': 'Draft'}, format='json').status_code, 400)
        self.assertEqual(self.client.put(f'/api/leads/emails/{e.id}', {'subject': 'x', 'body': 'y'}, format='json').status_code, 400)

    def test_settings_roundtrip_and_validation(self):
        r = self.client.put('/api/leads/settings', {'sender_name': 'Z', 'auto_search': True, 'search_interval_hours': 12}, format='json')
        self.assertTrue(r.json()['auto_search'])
        self.assertEqual(self.client.put('/api/leads/settings', {'search_days': 9999}, format='json').status_code, 400)
        self.assertEqual(self.client.put('/api/leads/settings', {'company_website': 'javascript:alert(1)'}, format='json').status_code, 400)

    def test_jobs_filters_and_overview(self):
        JobPosting.objects.create(source='arbeitnow', source_id='1', dedupe_key='1', company_name='A GmbH', title='Dev', country='DE')
        JobPosting.objects.create(source='eures', source_id='2', dedupe_key='2', company_name='B AG', title='Dev', country='CH')
        self.assertEqual(self.client.get('/api/leads/jobs?country=CH').json()['total'], 1)
        self.assertEqual(self.client.get('/api/leads/jobs?q=A GmbH').json()['total'], 1)
        self.assertEqual(self.client.get('/api/leads/jobs?limit=abc').status_code, 400)
        self.assertEqual(self.client.get('/api/leads/overview').json()['jobs_total'], 2)

    @mock.patch('leads.pipeline.kick', return_value=2)
    @mock.patch('leads.llm.ready', return_value=True)
    @mock.patch('leads.sources.http_json', side_effect=fake_http)
    def test_search_queues_research_for_new_jobs(self, _h, _r, kick):
        r = self.client.post('/api/leads/search', {}, format='json')
        self.assertEqual(r.json()['queued'], 2)
        kick.assert_called()
        self.assertTrue(JobPosting.objects.filter(status='New').exists())

    @mock.patch('leads.sources.http_json', side_effect=fake_http)
    def test_repeated_searches_never_duplicate_or_redraft(self, _):
        LeadSettings.objects.update(auto_process=True)
        with mock.patch('leads.netutil.safe_get', side_effect=fake_page), mock.patch('leads.llm.complete_json', side_effect=fake_ai), \
                mock.patch('leads.llm.ready', return_value=True):
            self.client.post('/api/leads/search', {}, format='json')
            jobs, mails = JobPosting.objects.count(), OutreachEmail.objects.count()
            self.assertGreater(mails, 0)
            for _ in range(2):
                r = self.client.post('/api/leads/search', {}, format='json')
                self.assertEqual(r.json()['queued'], 0)
            self.assertEqual(JobPosting.objects.count(), jobs)
            self.assertEqual(OutreachEmail.objects.count(), mails)

    def test_auto_tick_respects_interval(self):
        from django.utils import timezone as tzu
        s = LeadSettings.get(); s.auto_search, s.search_interval_hours, s.last_auto_run = True, 12, tzu.now(); s.save()
        with mock.patch('leads.pipeline.run_search') as rs:
            pipeline.auto_tick()
            rs.assert_not_called()

    def test_auto_search_is_off_until_start_is_pressed(self):
        self.assertFalse(LeadSettings.get().auto_search)
        with mock.patch('leads.pipeline.run_search') as rs:
            pipeline.auto_tick()
            rs.assert_not_called()
        self.assertTrue(self.client.put('/api/leads/settings', {'auto_search': True}, format='json').json()['auto_search'])     # Start
        self.assertFalse(self.client.put('/api/leads/settings', {'auto_search': False}, format='json').json()['auto_search'])   # Stop

    def test_auto_tick_off_when_disabled(self):
        LeadSettings.objects.update(auto_search=False)
        with mock.patch('leads.pipeline.run_search') as rs:
            self.assertEqual(pipeline.auto_tick(), 0)
            rs.assert_not_called()


class RepoSafetyTests(TestCase):
    """Regression: the supply chain payload that once sat in the repo must never come back."""
    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    BAD = ('AUTH_API_KEY', 'node init &&', 'eval(atob', 'atob(process.env')

    def test_no_malicious_patterns(self):
        for rel in ['frontend/vite.config.ts', 'frontend/package.json', 'frontend/index.html']:
            text = open(os.path.join(self.ROOT, rel), encoding='utf-8').read()
            for bad in self.BAD:
                self.assertNotIn(bad, text, f'{bad} in {rel}')
        self.assertFalse(os.path.exists(os.path.join(self.ROOT, 'frontend', 'init')))
        self.assertFalse(os.path.exists(os.path.join(self.ROOT, '.vscode', 'tasks.json')))


class ImageContactTests(Base):
    def make(self, **kw):
        d = dict(source='websearch', source_id='J9', dedupe_key='k9', company_name='Muster Software GmbH', title='Full Stack Entwickler',
                 description='Kurzer Text ohne Kontakt.', url='https://muster-software.de/jobs/1', company_website='https://muster-software.de',
                 image_urls=['https://cdn.muster-software.de/flyer.png'])
        d.update(kw)
        return JobPosting.objects.create(**d)

    def test_email_only_in_image_is_used(self):
        from . import images
        job = self.make()
        vision = {'text': 'Jetzt bewerben: bewerbung@muster-software.de oder 089 123', 'emails': ['Bewerbung@Muster-Software.de', 'fake@invented.de'],
                  'contact_name': 'Frau Beispiel'}
        with mock.patch('leads.netutil.safe_get_image', return_value=('image/png', b'x')), mock.patch('leads.llm.vision_json', return_value=vision):
            images.read_images(job)
        job.refresh_from_db()
        self.assertEqual(job.contact_email, 'bewerbung@muster-software.de')     # verified against the transcription, invented one ignored
        self.assertEqual(job.contact_source, 'Job posting image')
        self.assertIn('bewerbung@', job.description)

    def test_text_contact_wins_over_image(self):
        from . import images
        job = self.make(contact_email='hr@muster-software.de')
        with mock.patch('leads.netutil.safe_get_image', return_value=('image/png', b'x')), \
                mock.patch('leads.llm.vision_json', return_value={'text': 'x other@muster-software.de', 'emails': ['other@muster-software.de']}):
            images.read_images(job)
        job.refresh_from_db()
        self.assertEqual(job.contact_email, 'hr@muster-software.de')

    def test_pipeline_drafts_to_image_address_with_warning(self):
        job = self.make()
        vision = {'text': 'Bewerbung an bewerbung@muster-software.de', 'emails': ['bewerbung@muster-software.de']}
        with mock.patch('leads.netutil.safe_get', side_effect=fake_page), mock.patch('leads.llm.complete_json', side_effect=fake_ai), \
                mock.patch('leads.llm.ready', return_value=True), mock.patch('leads.netutil.safe_get_image', return_value=('image/png', b'x')), \
                mock.patch('leads.llm.vision_json', return_value=vision):
            pipeline.start_process(job.id, background=False)
        e = job.emails.get()
        self.assertEqual(e.to_email, 'bewerbung@muster-software.de')
        self.assertTrue(any('image' in w for w in e.warnings))

    def test_image_helpers(self):
        html = '<div><img src="/a/flyer.jpg" width="600"><img src="/logo.png"><img src="x.svg"><img src="data:image/png;base64,AA"><img src="/t.gif" width="1"></div>'
        page = netutil.parse_html(html, 'https://firma.de/job')
        self.assertEqual(netutil.pick_images(page.images), ['https://firma.de/a/flyer.jpg'])
        with self.assertRaises(netutil.UnsafeURL):
            netutil.safe_get_image('http://127.0.0.1/a.png')


class ProviderFixTests(Base):
    def test_openai_input_contains_word_json(self):
        seen = {}
        def fake_ai(endpoint, body):
            seen.update(body)
            return {'output': [{'content': [{'type': 'output_text', 'text': '{"a": 1}'}]}]}
        with mock.patch('backend.services.ai', side_effect=fake_ai), mock.patch('backend.services.provider', return_value='openai'):
            self.assertEqual(llm.complete_json('Return data', {'x': 1}), {'a': 1})
        self.assertIn('json', seen['input'].lower())

    def test_bundesagentur_403_message_and_ua_fallback(self):
        calls = []
        def fake(method, url, params=None, body=None, headers=None, user_agent=None):
            calls.append(user_agent)
            if user_agent:
                return {'stellenangebote': []}
            raise sources.SourceError('HTTP 403', 403)
        with mock.patch('leads.sources.http_json', side_effect=fake):
            self.assertEqual(sources.search_bundesagentur('x'), [])
        self.assertEqual(len(calls), 2)

    def test_eures_400_skips_keyword_only(self):
        FocusArea.objects.all().delete()
        FocusArea.objects.create(name='A', keywords='Backend Engineer, Node.js Entwickler')
        def fake(method, url, params=None, body=None, headers=None, user_agent=None):
            if 'europa.eu' in url:
                if 'node' in json.dumps(body).lower():
                    raise sources.SourceError('HTTP 400', 400)
                return EURES
            return {'data': [], 'links': {}} if 'arbeitnow' in url else {'stellenangebote': []}
        with mock.patch('leads.sources.http_json', side_effect=fake):
            self.client.post('/api/leads/search', {}, format='json')
        self.assertTrue(JobPosting.objects.filter(source='eures').exists())


class LanguageTests(Base):
    def test_detect_language(self):
        self.assertEqual(matching.detect_language('Wir suchen einen Full Stack Entwickler für unser Team. Ihre Aufgaben: Sie entwickeln Software mit Python.'), 'de')
        self.assertEqual(matching.detect_language('We are looking for a Backend Developer to join our team. You will work with Python and have experience with APIs.'), 'en')
        self.assertEqual(matching.detect_language('Nous recherchons un développeur pour notre équipe. Vous avez une expérience dans le poste.'), 'fr')
        self.assertEqual(matching.detect_language('Cerchiamo uno sviluppatore per il nostro team. Il ruolo richiede esperienza con Python e il profilo è chiaro.'), 'it')
        self.assertEqual(matching.detect_language('Python Django'), '')

    def test_english_posting_gets_english_email(self):
        job = JobPosting.objects.create(source='arbeitnow', source_id='en1', dedupe_key='en1', company_name='Muster Software GmbH', title='Full Stack Developer',
                                        description='We are looking for a Full Stack Developer to join our team. You will work with Python and Django and have experience with APIs.',
                                        company_website='https://muster-software.de')
        with mock.patch('leads.netutil.safe_get', side_effect=fake_page), mock.patch('leads.llm.complete_json', side_effect=fake_ai), mock.patch('leads.llm.ready', return_value=True):
            pipeline.start_process(job.id, background=False)
        job.refresh_from_db()
        e = job.emails.get()
        self.assertEqual((job.language, e.language), ('en', 'en'))
        self.assertTrue(e.body.startswith('Hello Anna Muster,'))
        self.assertIn('Best regards\nMax Beispiel', e.body)
        self.assertNotIn('Freundliche', e.body)

    def test_german_posting_stays_german_and_language_check_regenerates(self):
        job = JobPosting.objects.create(source='arbeitnow', source_id='de1', dedupe_key='de1', company_name='Muster Software GmbH', title='Full Stack Entwickler',
                                        description='Wir suchen einen Entwickler für unser Team. Ihre Aufgaben: Sie entwickeln Software mit Python und Django.')
        company = Company.objects.create(name='Muster Software GmbH', key='muster software')
        calls = []

        def ai(instr, payload, web_search=False):
            calls.append(instr)
            return dict(GOOD_MAIL_EN) if len(calls) == 1 else dict(GOOD_MAIL)
        with mock.patch('leads.llm.complete_json', side_effect=ai):
            subject, body, warnings = emailgen.generate_email(job, company, 'Anna Muster')
        self.assertEqual(len(calls), 2)
        self.assertTrue(body.startswith('Guten Tag'))
        self.assertIn('Freundliche Grüße', body)
        self.assertFalse(warnings)


class WaitingListTests(Base):
    def job(self, n, company=None, **kw):
        d = dict(source='arbeitnow', source_id=f'w{n}', dedupe_key=f'w{n}', company_name=company or f'Firma{n} GmbH', title=f'Backend Entwickler {n}',
                 description='Wir suchen einen Entwickler für unser Team. Ihre Aufgaben: Sie entwickeln Software mit Python.', contact_email=f'jobs@firma{n}.de')
        d.update(kw)
        return JobPosting.objects.create(**d)

    def kick(self):
        with mock.patch('leads.netutil.safe_get', side_effect=netutil.UnsafeURL('x')), mock.patch('leads.llm.complete_json', side_effect=fake_ai), \
                mock.patch('leads.llm.ready', return_value=True):
            return pipeline.kick(False)

    def test_limit_waiting_list_and_refill_when_a_draft_is_approved(self):
        LeadSettings.objects.update(max_open_drafts=2)
        jobs = [self.job(i) for i in range(1, 5)]
        self.assertEqual(self.kick(), 2)
        self.assertEqual(OutreachEmail.objects.filter(status='Draft').count(), 2)
        waiting = JobPosting.objects.filter(status='New')
        self.assertEqual(waiting.count(), 2)
        self.assertTrue(all('slot' in j.skip_reason for j in waiting))
        self.assertEqual(self.kick(), 0)                       # nothing more while two drafts are open
        e = OutreachEmail.objects.filter(status='Draft').first()
        with mock.patch('leads.netutil.safe_get', side_effect=netutil.UnsafeURL('x')), mock.patch('leads.llm.complete_json', side_effect=fake_ai), \
                mock.patch('leads.llm.ready', return_value=True):
            r = self.client.post(f'/api/leads/emails/{e.id}/transition', {'status': 'Approved'}, format='json')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(OutreachEmail.objects.filter(status='Draft').count(), 2)      # one approved, the next one was drafted
        self.assertEqual(JobPosting.objects.filter(status='New').count(), 1)
        self.assertEqual(OutreachEmail.objects.count(), 3)
        self.assertEqual(len({m.job_id for m in OutreachEmail.objects.all()}), 3)       # no job drafted twice

    def test_one_draft_per_company(self):
        LeadSettings.objects.update(max_open_drafts=10)
        a, b = self.job(1, 'Same GmbH'), self.job(2, 'Same GmbH')
        self.job(3)
        self.kick()
        self.assertEqual(OutreachEmail.objects.filter(company__key='same').count(), 1)
        loser = [j for j in (a, b) if not j.emails.exists()][0]
        loser.refresh_from_db()
        self.assertEqual(loser.status, 'New')
        self.assertIn('already has an open email', loser.skip_reason)
        self.assertEqual(self.client.get(f'/api/leads/jobs/{loser.id}').json()['skip_reason'], loser.skip_reason)

    def test_company_emailed_within_90_days_is_left_alone_later_is_fine(self):
        from datetime import timedelta
        from django.utils import timezone as tzu
        LeadSettings.objects.update(max_open_drafts=10)
        old = self.job(1, 'Alt GmbH', source_id='o1', dedupe_key='o1')
        comp = Company.objects.create(name='Alt GmbH', key='alt')
        OutreachEmail.objects.create(job=old, company=comp, subject='s', body='b', status='Sent', sent_at=tzu.now() - timedelta(days=10))
        old.emails.update(status='Sent'); JobPosting.objects.filter(pk=old.pk).update(status='Contacted')
        newer = self.job(2, 'Alt GmbH')
        self.kick()
        newer.refresh_from_db()
        self.assertFalse(newer.emails.exists())
        self.assertIn('less than 90 days', newer.skip_reason)
        OutreachEmail.objects.update(sent_at=tzu.now() - timedelta(days=100))
        self.kick()
        self.assertTrue(newer.emails.exists())

    def test_jobs_with_known_address_go_first_and_no_address_means_no_auto_draft(self):
        LeadSettings.objects.update(max_open_drafts=1)
        no_mail = self.job(1, contact_email='', company_website='')
        with_mail = self.job(2)
        self.kick()
        self.assertTrue(with_mail.emails.exists())
        self.assertFalse(no_mail.emails.exists())
        LeadSettings.objects.update(max_open_drafts=5)
        self.kick()
        no_mail.refresh_from_db()
        self.assertFalse(no_mail.emails.exists())
        self.assertEqual(no_mail.status, 'Researched')
        self.assertEqual(no_mail.pipeline, 'idle')
        # a person can still draft it by hand
        with mock.patch('leads.netutil.safe_get', side_effect=netutil.UnsafeURL('x')), mock.patch('leads.llm.complete_json', side_effect=fake_ai), mock.patch('leads.llm.ready', return_value=True):
            pipeline.start_process(no_mail.id, background=False)
        e = no_mail.emails.get()
        self.assertEqual(e.to_email, '')

    def test_manual_draft_for_busy_company_is_allowed_with_a_warning(self):
        a = self.job(1, 'Dup GmbH')
        self.kick()
        b = self.job(2, 'Dup GmbH')
        with mock.patch('leads.netutil.safe_get', side_effect=netutil.UnsafeURL('x')), mock.patch('leads.llm.complete_json', side_effect=fake_ai), mock.patch('leads.llm.ready', return_value=True):
            pipeline.start_process(b.id, background=False)
        self.assertTrue(any('already has an open email' in w for w in b.emails.get().warnings))

    def test_reasons_shown_when_drafts_cannot_start(self):
        LeadSettings.objects.update(sender_name='')
        self.job(1)
        with mock.patch('leads.llm.ready', return_value=True):
            self.assertIn('fill in your name', pipeline.queue_state()['reason'])
            self.assertEqual(pipeline.kick(False), 0)
        LeadSettings.objects.update(sender_name='Max')
        with mock.patch('leads.llm.ready', return_value=False):
            self.assertIn('AI key', pipeline.queue_state()['reason'])

    def test_api_exposes_queue_and_filters(self):
        LeadSettings.objects.update(max_open_drafts=1)
        self.job(1); self.job(2)
        self.kick()
        d = self.client.get('/api/leads/jobs').json()
        self.assertEqual((d['queue']['open'], d['queue']['limit'], d['queue']['waiting']), (1, 1, 1))
        self.assertEqual(self.client.get('/api/leads/jobs?waiting=1').json()['total'], 1)
        self.assertEqual(self.client.get('/api/leads/emails?has_email=1').json()[0]['language'], 'de')
        self.assertEqual(self.client.get('/api/leads/emails?has_email=0').json(), [])
        self.assertIn('queue', self.client.get('/api/leads/overview').json())
        r = self.client.put('/api/leads/settings', {'max_open_drafts': 0}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.client.put('/api/leads/settings', {'max_open_drafts': 20}, format='json').json()['max_open_drafts'], 20)


class BulkTests(Base):
    def mk(self, n, **kw):
        d = dict(source='arbeitnow', source_id=f'b{n}', dedupe_key=f'b{n}', company_name=f'B{n} GmbH', title=f'Dev {n}')
        d.update(kw)
        return JobPosting.objects.create(**d)

    def test_bulk_delete_by_ids_keeps_contacted_and_running(self):
        a, b, c, d = self.mk(1), self.mk(2), self.mk(3), self.mk(4, pipeline='running')
        OutreachEmail.objects.create(job=c, subject='s', body='b', status='Sent')
        r = self.client.post('/api/leads/jobs/bulk', {'action': 'delete', 'ids': [a.id, b.id, c.id, d.id]}, format='json')
        self.assertEqual(r.json(), {'done': 2, 'kept': 1})
        self.assertEqual(sorted(JobPosting.objects.values_list('pk', flat=True)), sorted([c.id, d.id]))

    def test_bulk_by_filter_and_skip(self):
        for i in range(1, 6):
            self.mk(i, country='CH' if i > 3 else 'DE')
        r = self.client.post('/api/leads/jobs/bulk', {'action': 'skip', 'all': True, 'filters': {'country': 'CH'}}, format='json')
        self.assertEqual(r.json()['done'], 2)
        self.assertEqual(JobPosting.objects.filter(status='Skipped').count(), 2)
        r = self.client.post('/api/leads/jobs/bulk', {'action': 'delete', 'all': True, 'filters': {'status': 'Skipped'}}, format='json')
        self.assertEqual(JobPosting.objects.count(), 3)

    def test_bulk_validation_and_single_delete_guard(self):
        self.assertEqual(self.client.post('/api/leads/jobs/bulk', {'action': 'delete', 'ids': []}, format='json').status_code, 400)
        self.assertEqual(self.client.post('/api/leads/jobs/bulk', {'action': 'nope', 'ids': [1]}, format='json').status_code, 400)
        j = self.mk(9)
        OutreachEmail.objects.create(job=j, subject='s', body='b', status='Sent')
        self.assertEqual(self.client.delete(f'/api/leads/jobs/{j.id}').status_code, 400)
        j2 = self.mk(10)
        self.assertEqual(self.client.delete(f'/api/leads/jobs/{j2.id}').status_code, 204)


class WebSearchSourcesTests(Base):
    def test_cited_site_with_other_path_is_kept_with_note_unknown_site_dropped(self):
        data = {'jobs': [
            {'title': 'Backend Entwickler', 'company': 'Alpha GmbH', 'location': 'Berlin', 'country': 'DE', 'url': 'https://alpha.jobs.personio.de/job/123', 'summary': 'Python'},
            {'title': 'Backend Entwickler', 'company': 'Beta GmbH', 'location': 'Berlin', 'country': 'DE', 'url': 'https://de.indeed.com/viewjob?jk=abc', 'summary': 'Go'},
            {'title': 'Backend Entwickler', 'company': 'Gamma GmbH', 'location': 'Berlin', 'country': 'DE', 'url': 'https://nirgends.example/job/9', 'summary': 'x'}]}
        cited = ['https://alpha.jobs.personio.de/job/123', 'https://de.indeed.com/jobs?q=backend']
        with mock.patch('leads.llm.search_json', return_value=(data, cited)), mock.patch('leads.netutil.safe_get', side_effect=netutil.UnsafeURL('blocked')):
            rows, info = sources.search_web('Backend', ['Backend Entwickler'], ['DE'], 7)
        by = {r['company']: r for r in rows}
        self.assertEqual(sorted(by), ['Alpha GmbH', 'Beta GmbH'])
        self.assertEqual(by['Alpha GmbH']['note'], '')
        self.assertIn('Open it to check', by['Beta GmbH']['note'])
        self.assertEqual(info['dropped']['no_url_cited'], 1)

    def test_openai_sources_are_collected_and_include_is_optional(self):
        res = {'output': [
            {'type': 'web_search_call', 'action': {'type': 'search', 'sources': [{'url': 'https://a.example/x'}], 'url': 'https://b.example/y'}},
            {'type': 'message', 'content': [{'type': 'output_text', 'text': '{"jobs": []}', 'annotations': [{'type': 'url_citation', 'url': 'https://c.example/z'}]}]}]}
        calls = []

        def fake(endpoint, body):
            calls.append(body)
            if 'include' in body:
                raise llm.s.HTTPException(502, 'unsupported include')
            return res
        with mock.patch('leads.llm.s.provider', return_value='openai'), mock.patch('leads.llm.s.ai', side_effect=fake):
            data, urls = llm.search_json('x', {})
        self.assertEqual(len(calls), 2)
        self.assertEqual(data, {'jobs': []})
        self.assertEqual(urls, ['https://c.example/z', 'https://a.example/x', 'https://b.example/y'])


class PlaceSearchTests(Base):
    def web_rows(self, company='Berliner GmbH'):
        return ([dict(source='websearch', source_id='https://x.example/b1', title='Backend Entwickler', company=company, description='Python Django API',
                      location='Berlin', country='DE', url='https://x.example/b1', posted_at=None, company_website='', contact_email='', contact_name='', external_url='',
                      note='')],
                {'returned': 1, 'kept': 1, 'dropped': {'no_url_cited': 0, 'invalid': 0}, 'cited_pages': 1})

    def test_web_only_place_search_uses_no_other_source(self):
        with mock.patch('leads.llm.ready', return_value=True), mock.patch('leads.sources.search_web', return_value=self.web_rows()) as sw, \
                mock.patch('leads.sources.search_bundesagentur') as ba, mock.patch('leads.sources.fetch_arbeitnow') as an, mock.patch('leads.sources.search_eures') as eu, \
                mock.patch('leads.pipeline.kick', return_value=0):
            r = self.client.post('/api/leads/search', {'web_only': True, 'country': 'DE', 'city': ' Berlin ', 'focus': FocusArea.objects.get(name='Backend').id}, format='json')
        self.assertEqual(r.status_code, 201)
        ba.assert_not_called(); an.assert_not_called(); eu.assert_not_called()
        sw.assert_called_once()
        args, kw = sw.call_args
        self.assertEqual((args[0], args[2], kw['city']), ('Backend', ['DE'], 'Berlin'))
        self.assertEqual(list(r.json()['stats']), ['websearch'])
        self.assertEqual(r.json()['stats']['websearch']['new'], 1)
        self.assertIn('Berlin', r.json()['stats']['websearch']['notes'][0])
        self.assertEqual(JobPosting.objects.get().country, 'DE')

    def test_country_choice_filters_and_validation(self):
        rows, info = self.web_rows()
        rows[0]['country'] = 'AT'
        with mock.patch('leads.llm.ready', return_value=True), mock.patch('leads.sources.search_web', return_value=(rows, info)), mock.patch('leads.pipeline.kick', return_value=0):
            r = self.client.post('/api/leads/search', {'web_only': True, 'country': 'DE'}, format='json')
        self.assertEqual(JobPosting.objects.count(), 0)          # AI said Austria, we asked for Germany
        self.assertEqual(self.client.post('/api/leads/search', {'web_only': True, 'country': 'FR'}, format='json').status_code, 400)
        self.assertEqual(self.client.post('/api/leads/search', {'web_only': True, 'focus': 99999}, format='json').status_code, 400)
        with mock.patch('leads.llm.ready', return_value=False):
            self.assertEqual(self.client.post('/api/leads/search', {'web_only': True}, format='json').status_code, 400)

    def test_city_is_sent_to_the_ai(self):
        with mock.patch('leads.llm.search_json', return_value=({'jobs': []}, [])) as sj:
            sources.search_web('Backend', ['Backend'], ['CH'], 7, city='Zürich')
        self.assertEqual(sj.call_args[0][1]['city'], 'Zürich')


class CountryCityFlowTests(Base):
    def rows(self):
        mk = lambda t, c, loc, cc: dict(source='websearch', source_id='https://x.example/' + t, title='Backend Entwickler', company=c, description='Django', location=loc, country=cc,
                                       url='https://x.example/' + t, posted_at=None, company_website='', contact_email='', contact_name='', external_url='', note='')
        return [mk('a', 'Berlin Firma GmbH', 'Berlin', 'DE'), mk('b', 'Wien Firma GmbH', 'Wien', 'AT'), mk('c', 'Zug Firma AG', 'Zug', 'CH')]

    def place(self, **body):
        calls = []
        def sw(name, kws, countries, days=14, city=''):
            calls.append((name, list(countries), city)); return self.rows(), dict(returned=3, kept=3, dropped={'no_url_cited': 0, 'invalid': 0})
        with mock.patch('leads.llm.ready', return_value=True), mock.patch('leads.sources.search_web', side_effect=sw), \
                mock.patch('leads.pipeline.queue_new_jobs', return_value=0), mock.patch('leads.sources.search_bundesagentur') as ba, mock.patch('leads.sources.search_eures') as eu:
            r = self.client.post('/api/leads/search', dict(web_only=True, **body), format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertFalse(ba.called or eu.called)
        return calls

    def test_place_search_country_city_and_focus(self):
        calls = self.place(country='AT', city='Wien')
        self.assertTrue(all(c[1] == ['AT'] and c[2] == 'Wien' for c in calls))
        self.assertEqual(len(calls), FocusArea.objects.filter(enabled=True).count())
        self.assertEqual(list(JobPosting.objects.values_list('country', flat=True)), ['AT'])          # rows of other countries never saved

    def test_one_focus_area_only_and_all_countries(self):
        f = FocusArea.objects.get(name='Backend')
        calls = self.place(focus=f.id)
        self.assertEqual([c[0] for c in calls], ['Backend'])
        self.assertEqual(calls[0][1], ['DE', 'AT', 'CH'])
        self.assertEqual(set(JobPosting.objects.values_list('country', flat=True)), {'DE', 'AT', 'CH'})

    def test_full_search_with_one_country_skips_other_country_sources(self):
        with mock.patch('leads.sources.search_bundesagentur', return_value=[]) as ba, mock.patch('leads.sources.search_eures', return_value=[]) as eu, \
                mock.patch('leads.sources.fetch_arbeitnow', return_value=[]), mock.patch('leads.pipeline.time.sleep'):
            pipeline.run_search('manual', country='AT')
            self.assertFalse(ba.called)
            self.assertTrue(eu.called)
            self.assertTrue(all(c.kwargs.get('countries') == ['at'] for c in eu.call_args_list))
            ba.reset_mock(); eu.reset_mock()
            pipeline.run_search('manual', country='DE')
            self.assertTrue(ba.called)
            self.assertFalse(eu.called)


class MailboxTests(Base):
    """Every user connects their own mailbox. Nobody sees or uses another user's mailbox or password."""

    def mail(self):
        j = JobPosting.objects.create(source='arbeitnow', source_id='m1', dedupe_key='m1', company_name='Muster GmbH', title='Dev')
        return OutreachEmail.objects.create(job=j, to_email='jobs@muster.de', to_name='Anna Muster', subject='Entwickler für Muster', body='Guten Tag Anna,\n\nTest.\n\nFreundliche Grüße\nMax')

    def fake_imap(self, login_error=False):
        m = mock.MagicMock()
        if login_error:
            m.login.side_effect = mailbox.imaplib.IMAP4.error('AUTHENTICATIONFAILED')
        m.list.return_value = ('OK', [b'(\\HasNoChildren) "." "INBOX"', b'(\\HasNoChildren \\Drafts) "." "INBOX.Drafts"'])
        m.append.return_value = ('OK', [b'done'])
        return m

    def connect(self, client=None, address='Info@Beispiel-Dev.de', password='S3cret#pw'):
        with mock.patch('leads.mailbox.imaplib.IMAP4_SSL', return_value=self.fake_imap()):
            return (client or self.client).post('/api/leads/mailbox/connect', {'address': address, 'password': password}, format='json')

    def test_connect_saves_encrypted_and_never_returns_password(self):
        self.assertEqual(self.client.get('/api/leads/mailbox').json(), {'connected': False, 'address': ''})
        r = self.connect()
        self.assertEqual(r.json(), {'connected': True, 'address': 'info@beispiel-dev.de'})
        self.assertNotIn('S3cret', r.content.decode())
        acc = mailbox.MailboxAccount.objects.get(user=self.user)
        self.assertNotIn('S3cret', acc.password_enc)
        self.assertEqual(mailbox.config(self.user)['password'], 'S3cret#pw')

    def test_other_users_never_see_or_use_my_mailbox(self):
        other = User.objects.create_user('other', password='x')
        oc = APIClient(); oc.force_login(other)
        self.connect()
        self.assertEqual(oc.get('/api/leads/mailbox').json(), {'connected': False, 'address': ''})
        e = self.mail()
        r = oc.post(f'/api/leads/emails/{e.id}/mailbox')               # no mailbox of their own: must NOT use mine
        self.assertEqual(r.status_code, 400)
        self.assertIn('not connected', r.json()['detail'])
        self.assertEqual(oc.post('/api/leads/mailbox/check').status_code, 400)
        self.assertNotIn('beispiel-dev', str(oc.get('/api/leads/emails').json()) + str(oc.get('/api/leads/settings').json()))
        self.connect(oc, address='me@other.de', password='pw2')       # they connect theirs; mine is untouched
        self.assertEqual(self.client.get('/api/leads/mailbox').json()['address'], 'info@beispiel-dev.de')
        self.assertEqual(oc.get('/api/leads/mailbox').json()['address'], 'me@other.de')
        oc.post('/api/leads/mailbox/disconnect')
        self.assertTrue(self.client.get('/api/leads/mailbox').json()['connected'])

    def test_move_saves_into_drafts_once_with_own_login(self):
        self.connect()
        e = self.mail()
        m = self.fake_imap()
        with mock.patch('leads.mailbox.imaplib.IMAP4_SSL', return_value=m) as ctor:
            r = self.client.post(f'/api/leads/emails/{e.id}/mailbox')
            self.assertEqual((r.status_code, r.json()['mailbox_saved'], r.json()['status']), (200, True, 'Approved'))
            self.client.post(f'/api/leads/emails/{e.id}/mailbox')
            self.assertEqual(m.append.call_count, 1)
            self.assertEqual(ctor.call_args[0][:2], ('imap.hostinger.com', 993))
        folder, flags, _, raw = m.append.call_args[0]
        self.assertEqual((folder, flags), ('"INBOX.Drafts"', '\\Draft'))
        text = raw.decode('utf-8')
        self.assertIn('From: Max Beispiel <info@beispiel-dev.de>', text)
        self.assertIn('Anna Muster <jobs@muster.de>', text)
        m.login.assert_called_with('info@beispiel-dev.de', 'S3cret#pw')
        self.client.put(f'/api/leads/emails/{e.id}', {'to_email': 'jobs@muster.de', 'subject': 'Neu', 'body': 'Text'}, format='json')
        e.refresh_from_db()
        self.assertIsNone(e.mailbox_saved_at)

    def test_wrong_login_not_saved_and_disconnect_clears(self):
        with mock.patch('leads.mailbox.imaplib.IMAP4_SSL', return_value=self.fake_imap(login_error=True)):
            r = self.client.post('/api/leads/mailbox/connect', {'address': 'a@b.de', 'password': 'bad'}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertIn('login failed', r.json()['detail'])
        self.assertNotIn('bad', r.content.decode().replace('Mailbox login failed. Check the email address and password.', ''))
        self.assertFalse(self.client.get('/api/leads/mailbox').json()['connected'])
        self.assertEqual(self.client.post('/api/leads/mailbox/connect', {'address': 'nope', 'password': ''}, format='json').status_code, 400)
        self.connect()
        self.assertEqual(self.client.post('/api/leads/mailbox/disconnect').json(), {'connected': False, 'address': ''})
        self.assertEqual(mailbox.MailboxAccount.objects.get(user=self.user).password_enc, '')

    def test_same_address_shares_state_different_address_can_move_again(self):
        other = User.objects.create_user('other2', password='x')
        oc = APIClient(); oc.force_login(other)
        self.connect(); self.connect(oc)                                   # both enter the same Hostinger address
        e = self.mail()
        with mock.patch('leads.mailbox.imaplib.IMAP4_SSL', return_value=self.fake_imap()) as ctor:
            self.client.post(f'/api/leads/emails/{e.id}/mailbox')
            r = oc.post(f'/api/leads/emails/{e.id}/mailbox')                # already in that mailbox: no second copy
            self.assertEqual(ctor.call_count, 1)
        mine, theirs = [c.get('/api/leads/emails').json()[0] for c in (self.client, oc)]
        self.assertEqual((mine['mailbox_address'], mine['mailbox_saved'], mine['status']), (theirs['mailbox_address'], theirs['mailbox_saved'], theirs['status']))
        third = User.objects.create_user('third', password='x')
        tc = APIClient(); tc.force_login(third)
        self.connect(tc, address='me@other.de', password='pw3')            # different mailbox: the email can go there as well
        with mock.patch('leads.mailbox.imaplib.IMAP4_SSL', return_value=self.fake_imap()) as ctor:
            tc.post(f'/api/leads/emails/{e.id}/mailbox')
            self.assertEqual(ctor.call_count, 1)
        e.refresh_from_db()
        self.assertEqual(e.mailbox_address, 'me@other.de')

    def test_env_lines_are_ignored(self):
        with mock.patch.dict('os.environ', {'LEADS_MAIL_ADDRESS': 'boss@x.de', 'LEADS_MAIL_PASSWORD': 'secret'}):
            self.assertEqual(self.client.get('/api/leads/mailbox').json(), {'connected': False, 'address': ''})

    def test_drafts_folder_detection(self):
        m = self.fake_imap()
        self.assertEqual(mailbox.drafts_folder(m), 'INBOX.Drafts')
        m.list.return_value = ('OK', [b'(\\HasNoChildren) "/" "Drafts"', b'(\\HasNoChildren) "/" "INBOX"'])
        self.assertEqual(mailbox.drafts_folder(m), 'Drafts')


class MovedMigrationTests(Base):
    def test_old_copied_drafts_become_moved(self):
        import importlib
        mod = importlib.import_module('leads.migrations.0009_moved_drafts')
        j = JobPosting.objects.create(source='arbeitnow', source_id='o1', dedupe_key='o1', company_name='Alt GmbH', title='Dev')
        old = OutreachEmail.objects.create(job=j, subject='a', body='b', mailbox_saved_at=mailbox.timezone.now())
        j2 = JobPosting.objects.create(source='arbeitnow', source_id='o2', dedupe_key='o2', company_name='Neu GmbH', title='Dev')
        fresh = OutreachEmail.objects.create(job=j2, subject='a', body='b')
        from django.apps import apps as dj_apps
        mod.move(dj_apps, None)
        old.refresh_from_db(); fresh.refresh_from_db()
        self.assertEqual((old.status, fresh.status), ('Approved', 'Draft'))


class FocusAreaSeedTests(Base):
    NEW = ['WordPress and Shopify', 'Cloud and Kubernetes', 'UI/UX Design', 'QA and Testing', 'ERP and Odoo', 'AI Solutions']

    def test_migration_adds_only_missing_areas_and_keeps_edits(self):
        import importlib
        m = importlib.import_module('leads.migrations.0013_more_focus_areas')
        from django.apps import apps
        FocusArea.objects.filter(name__in=self.NEW[:2]).delete()
        FocusArea.objects.filter(name='Backend').update(keywords='My own keyword')
        FocusArea.objects.create(name='qa and testing', keywords='Mein Tester', enabled=False)       # same name in another case: not added twice
        FocusArea.objects.filter(name='QA and Testing').delete()
        m.add(apps, None)
        m.add(apps, None)                                                                              # running twice changes nothing
        names = list(FocusArea.objects.values_list('name', flat=True))
        for n in self.NEW:
            self.assertEqual(len([x for x in names if x.lower() == n.lower()]), 1, n)
        self.assertEqual(FocusArea.objects.get(name='Backend').keywords, 'My own keyword')
        self.assertFalse(FocusArea.objects.get(name__iexact='qa and testing').enabled)
        self.assertEqual(len(names), len(set(names)))

    def test_fresh_database_has_old_and_new_areas(self):
        FocusArea.objects.all().delete()
        import importlib
        from django.apps import apps
        importlib.import_module('leads.migrations.0002_seed_focus_areas').seed(apps, None)
        importlib.import_module('leads.migrations.0013_more_focus_areas').add(apps, None)
        self.assertEqual(FocusArea.objects.count(), 11)

    def test_titles_of_new_areas_match(self):
        for title, area in [('WordPress Entwickler (m/w/d)', 'WordPress and Shopify'), ('Shopify Developer', 'WordPress and Shopify'), ('Senior UX Designer', 'UI/UX Design'),
                            ('Software Tester (m/w/d)', 'QA and Testing'), ('Test Automation Engineer', 'QA and Testing'), ('Odoo Consultant', 'ERP and Odoo'),
                            ('Azure Cloud Engineer', 'Cloud and Kubernetes'), ('AI Engineer', 'AI Solutions')]:
            kw = FocusArea.objects.get(name=area).keyword_list
            self.assertTrue(matching.title_matches(title, kw), title)
        self.assertFalse(matching.title_matches('Buchhalter', FocusArea.objects.get(name='UI/UX Design').keyword_list))

    def test_eures_and_web_search_serve_every_area(self):
        areas = list(FocusArea.objects.filter(enabled=True))
        self.assertEqual(len(areas), 11)
        terms = pipeline.spread_terms(areas)
        self.assertLessEqual(len(terms), 60)
        for a in areas:
            self.assertGreaterEqual(len([k for k in a.keyword_list if k in terms]), 4, a.name)      # no area is starved by the cap
        asked, web = [], []
        def eures(kw, countries=('at', 'ch'), size=50):
            asked.append(kw); return []
        def search_web(name, kws, countries, days=14, city=''):
            web.append(name); return [], dict(returned=0, kept=0, dropped={})
        with mock.patch('leads.sources.search_eures', side_effect=eures), mock.patch('leads.sources.search_bundesagentur', return_value=[]), \
                mock.patch('leads.sources.fetch_arbeitnow', return_value=[]), mock.patch('leads.llm.ready', return_value=True), \
                mock.patch('leads.sources.search_web', side_effect=search_web), mock.patch('leads.pipeline.time.sleep'):
            s = LeadSettings.get(); s.use_web_search = True; s.save()
            pipeline.run_search('manual', days=7)
        self.assertEqual(set(web), {a.name for a in areas})
        for a in areas:
            self.assertTrue(set(a.keyword_list) & set(asked), a.name)


class SchedulerTests(Base):
    """The automation: run_scheduler -> automatic search (all APIs plus the AI web search) -> waiting list -> drafts."""

    def web_rows(self):
        return PlaceSearchTests.web_rows(self, 'Webfirma GmbH')

    def set_auto(self, **kw):
        s = LeadSettings.get()
        for k, v in dict(auto_search=True, use_web_search=True, auto_process=True, search_interval_hours=24, search_days=14, last_auto_run=None, max_open_drafts=15).items():
            setattr(s, k, kw.get(k, v))
        s.save()

    def env(self, web=True):
        return [mock.patch('leads.sources.http_json', side_effect=fake_http), mock.patch('leads.netutil.safe_get', side_effect=fake_page),
                mock.patch('leads.llm.complete_json', side_effect=fake_ai), mock.patch('leads.llm.ready', return_value=True),
                mock.patch('leads.sources.search_web', return_value=self.web_rows())]

    def run_with(self, fn):
        ps = self.env()
        for p in ps:
            p.start(); self.addCleanup(p.stop)
        return fn()

    def test_auto_search_uses_every_source_and_writes_drafts(self):
        self.set_auto()
        self.run_with(lambda: pipeline.auto_tick())
        run = SearchRun.objects.get()
        self.assertEqual((run.trigger, run.status), ('auto', 'done'))
        self.assertEqual(set(run.stats), {'bundesagentur', 'arbeitnow', 'eures', 'websearch'})
        for k in ('bundesagentur', 'arbeitnow', 'eures', 'websearch'):
            self.assertGreater(run.stats[k]['new'], 0, k)
        self.assertTrue(JobPosting.objects.filter(source='websearch').exists())
        self.assertGreater(OutreachEmail.objects.count(), 0)                       # the waiting list wrote drafts after the search
        self.assertIsNotNone(LeadSettings.get().last_auto_run)

    def test_second_tick_inside_the_interval_does_nothing(self):
        self.set_auto()
        self.run_with(lambda: (pipeline.auto_tick(), pipeline.auto_tick(), pipeline.auto_tick()))
        self.assertEqual(SearchRun.objects.count(), 1)

    def test_interval_in_days(self):
        s = LeadSettings.get()
        s.auto_search, s.search_interval_hours = True, 48
        for hours_ago, due in ((47, False), (49, True)):
            s.last_auto_run = timezone.now() - timedelta(hours=hours_ago)
            self.assertEqual(pipeline.search_due(s), due, hours_ago)
        s.last_auto_run, s.auto_search = None, False
        self.assertFalse(pipeline.search_due(s))
        s.auto_search = True
        self.assertTrue(pipeline.search_due(s))                                     # never ran: runs at once

    def test_next_run_is_shown_and_follows_the_interval(self):
        self.set_auto(search_interval_hours=72, last_auto_run=timezone.now())
        d = self.client.get('/api/leads/settings').json()
        gap = datetime.fromisoformat(d['next_auto_run'].replace('Z', '+00:00')) - datetime.fromisoformat(d['last_auto_run'].replace('Z', '+00:00'))
        self.assertEqual(gap, timedelta(hours=72))
        r = self.client.put('/api/leads/settings', {'search_interval_hours': 168, 'search_days': 30}, format='json')
        self.assertEqual((r.json()['search_interval_hours'], r.json()['search_days']), (168, 30))

    def test_web_search_off_skips_only_the_ai_search(self):
        self.set_auto(use_web_search=False)
        self.run_with(lambda: pipeline.auto_tick())
        run = SearchRun.objects.get()
        self.assertEqual(run.stats['websearch']['found'], 0)
        self.assertGreater(run.stats['arbeitnow']['new'], 0)
        self.assertFalse(JobPosting.objects.filter(source='websearch').exists())

    def test_look_back_days_reach_the_sources(self):
        self.set_auto(search_days=5)
        with mock.patch('leads.pipeline.run_search', return_value=mock.Mock(new_job_ids=[])) as rs, mock.patch('leads.pipeline.kick', return_value=0):
            pipeline.auto_tick()
        self.assertEqual(rs.call_args[1], {'days': 5})
        self.assertEqual(rs.call_args[0], ('auto',))

    def test_one_failing_source_does_not_stop_the_others(self):
        self.set_auto()
        ps = self.env()
        ps.append(mock.patch('leads.sources.search_bundesagentur', side_effect=sources.SourceError('HTTP 403', status=403)))
        for p in ps:
            p.start(); self.addCleanup(p.stop)
        pipeline.auto_tick()
        run = SearchRun.objects.get()
        self.assertEqual(run.status, 'done')
        self.assertIn('403', run.stats['bundesagentur']['error'])
        self.assertGreater(run.stats['arbeitnow']['new'], 0)
        self.assertGreater(run.stats['websearch']['new'], 0)

    def test_search_runs_in_its_own_thread_and_never_twice(self):
        import threading
        self.set_auto()
        started, release, calls = threading.Event(), threading.Event(), []

        def slow(*a, **kw):
            calls.append(1); started.set(); release.wait(5)
            return mock.Mock(new_job_ids=[])
        with mock.patch('leads.pipeline.run_search', side_effect=slow), mock.patch('leads.pipeline.kick', return_value=0):
            self.assertEqual(pipeline.auto_tick(background=True), 0)               # returns at once: LinkedIn publishing is not blocked
            self.assertTrue(started.wait(5))
            LeadSettings.objects.update(last_auto_run=None)                        # even if it looked due again, no second search starts
            pipeline.auto_tick(background=True)
            self.assertEqual(len(calls), 1)
            release.set()
            for _ in range(50):
                if pipeline.SEARCH_LOCK.acquire(blocking=False):
                    pipeline.SEARCH_LOCK.release(); break
                threading.Event().wait(.05)
            else:
                self.fail('search thread did not finish')

    def test_recover_stuck_jobs_and_runs(self):
        old = timezone.now() - timedelta(hours=1)
        mk = lambda n, **kw: JobPosting.objects.create(source='arbeitnow', source_id=n, dedupe_key=n, company_name=n, title='Dev', **kw)
        a, b, c = mk('a', pipeline='running', pipeline_updated=old), mk('b', pipeline='queued', pipeline_updated=timezone.now()), mk('c', pipeline='queued')
        r_old = SearchRun.objects.create(); SearchRun.objects.filter(pk=r_old.pk).update(started=old)
        r_new = SearchRun.objects.create()
        self.assertEqual(pipeline.recover_stuck(20), 2)                             # old running job and the queued one without a time
        for j in (a, b, c):
            j.refresh_from_db()
        self.assertEqual((a.pipeline, b.pipeline, c.pipeline), ('idle', 'queued', 'idle'))
        r_old.refresh_from_db(); r_new.refresh_from_db()
        self.assertEqual((r_old.status, r_new.status), ('failed', 'running'))
        self.assertEqual(pipeline.recover_stuck(0), 1)                              # fresh scheduler process: nothing can still be running
        b.refresh_from_db(); self.assertEqual(b.pipeline, 'idle')

    def test_run_scheduler_command_once(self):
        from django.core.management import call_command
        self.set_auto()
        ps = self.env()
        for p in ps:
            p.start(); self.addCleanup(p.stop)
        with mock.patch('backend.management.commands.run_scheduler.tick') as tick:
            call_command('run_scheduler', '--once')
        tick.assert_called_once()
        self.assertEqual(SearchRun.objects.get().trigger, 'auto')
        self.assertGreater(OutreachEmail.objects.count(), 0)

    def test_a_failing_linkedin_tick_does_not_stop_lead_automation(self):
        from django.core.management import call_command
        self.set_auto()
        ps = self.env()
        for p in ps:
            p.start(); self.addCleanup(p.stop)
        with mock.patch('backend.management.commands.run_scheduler.tick', side_effect=RuntimeError('boom')):
            call_command('run_scheduler', '--once')
        self.assertEqual(SearchRun.objects.count(), 1)

    def test_a_crashing_lead_tick_does_not_stop_the_scheduler(self):
        from django.core.management import call_command
        with mock.patch('backend.management.commands.run_scheduler.tick') as tick, mock.patch('leads.pipeline.auto_tick', side_effect=RuntimeError('boom')):
            call_command('run_scheduler', '--once')
        tick.assert_called_once()

    def test_auto_process_off_still_saves_jobs_but_writes_no_drafts(self):
        self.set_auto(auto_process=False)
        self.run_with(lambda: pipeline.auto_tick())
        self.assertGreater(JobPosting.objects.count(), 0)
        self.assertEqual(OutreachEmail.objects.count(), 0)

    def test_draft_limit_holds_in_automation(self):
        self.set_auto(max_open_drafts=1)
        self.run_with(lambda: pipeline.auto_tick())
        self.assertEqual(OutreachEmail.objects.filter(status='Draft').count(), 1)
        self.assertGreater(JobPosting.objects.filter(status='New').count(), 0)     # the rest wait

    def test_scheduler_tick_recovers_stuck_jobs_by_itself(self):
        j = JobPosting.objects.create(source='arbeitnow', source_id='s1', dedupe_key='s1', company_name='Stuck GmbH', title='Dev', pipeline='running',
                                      pipeline_updated=timezone.now() - timedelta(hours=2))
        LeadSettings.objects.update(auto_search=False, auto_process=False)
        pipeline.auto_tick()
        j.refresh_from_db()
        self.assertEqual(j.pipeline, 'idle')

    def test_scheduler_heartbeat_shows_running_or_not(self):
        self.assertEqual(self.client.get('/api/leads/scheduler').json(), {'running': False, 'seen': ''})
        from django.core.management import call_command
        with mock.patch('backend.management.commands.run_scheduler.tick'):
            call_command('run_scheduler', '--once')
        d = self.client.get('/api/leads/scheduler').json()
        self.assertTrue(d['running'])
        self.assertTrue(self.client.get('/api/leads/settings').json()['scheduler']['running'])
        LeadSettings.objects.update(scheduler_seen=timezone.now() - timedelta(minutes=4))
        self.assertFalse(self.client.get('/api/leads/scheduler').json()['running'])            # scheduler was closed

    def test_stopped_automation_is_skipped_while_the_other_one_runs(self):
        """LinkedIn tick always runs; the lead search only when Start was pressed."""
        from django.core.management import call_command
        self.set_auto(auto_search=False)
        ps = self.env()
        for p in ps:
            p.start(); self.addCleanup(p.stop)
        with mock.patch('backend.management.commands.run_scheduler.tick') as tick:
            call_command('run_scheduler', '--once')
        tick.assert_called_once()
        self.assertEqual(SearchRun.objects.count(), 0)
        self.set_auto(auto_search=True)
        with mock.patch('backend.management.commands.run_scheduler.tick') as tick:
            call_command('run_scheduler', '--once')
        tick.assert_called_once()
        self.assertEqual(SearchRun.objects.count(), 1)

    def test_migration_stops_existing_automatic_search(self):
        import importlib
        mod = importlib.import_module('leads.migrations.0012_start_stop_heartbeat')
        LeadSettings.objects.update(auto_search=True)
        from django.apps import apps as dj_apps
        mod.stop_auto(dj_apps, None)
        self.assertFalse(LeadSettings.get().auto_search)


class RegenerateApprovedTests(Base):
    job = WaitingListTests.job
    kick = WaitingListTests.kick

    def test_regenerate_replaces_an_approved_email(self):
        LeadSettings.objects.update(max_open_drafts=5)
        j = self.job(1)
        self.kick()
        e = OutreachEmail.objects.get(job=j)
        self.client.post(f'/api/leads/emails/{e.id}/transition', {'status': 'Approved'}, format='json')
        with mock.patch('leads.netutil.safe_get', side_effect=netutil.UnsafeURL('x')), mock.patch('leads.llm.complete_json', side_effect=fake_ai), \
                mock.patch('leads.llm.ready', return_value=True):
            pipeline.process_job(j.id)
        self.assertEqual(OutreachEmail.objects.filter(job=j, status__in=['Draft', 'Approved']).count(), 1)
        self.assertEqual(OutreachEmail.objects.get(pk=e.id).status, 'Discarded')
