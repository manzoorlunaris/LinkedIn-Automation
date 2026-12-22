import re
from datetime import timedelta
from functools import wraps
from urllib.parse import urlsplit

from django.db.models import Count, Q
from django.utils import timezone
from rest_framework.decorators import api_view
from rest_framework.response import Response

from . import llm, mailbox, pipeline, research, sources
from .models import (COUNTRIES, EMAIL_STATUSES, JOB_STATUSES, SOURCE_LABELS, Company, Contact, FocusArea, JobPosting, LeadSettings, OutreachEmail,
                     SearchRun)

EMAIL_OK = re.compile(r'^[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}$')
STALE = timedelta(minutes=15)


class Bad(Exception):
    def __init__(self, detail, status=400):
        self.detail, self.status = detail, status


def endpoint(methods):
    def decorate(fn):
        @api_view(methods)
        @wraps(fn)
        def wrapped(*a, **k):
            try:
                return fn(*a, **k)
            except Bad as e:
                return Response({'detail': e.detail}, status=e.status)
        return wrapped
    return decorate


def get_or_404(model, pk):
    try:
        return model.objects.get(pk=pk)
    except (model.DoesNotExist, ValueError):
        raise Bad('Not found.', 404)


def text(data, key, limit, required=False):
    v = str(data.get(key) or '').strip()
    if required and not v:
        raise Bad(f'{key.replace("_", " ").capitalize()} is required.')
    if len(v) > limit:
        raise Bad(f'{key.replace("_", " ").capitalize()} is too long (max {limit}).')
    return v


def iso(d):
    return d.isoformat() if d else None


def contact_d(c):
    return dict(id=c.id, name=c.name, role=c.role, email=c.email, phone=c.phone, kind=c.kind, source_url=c.source_url, source_label=c.source_label)


def job_d(j, full=False):
    if j.pipeline in ('queued', 'running') and j.pipeline_updated and timezone.now() - j.pipeline_updated > STALE:
        j.pipeline, j.pipeline_error = 'failed', 'The previous run did not finish (server restarted?). Try again.'
        j.save(update_fields=['pipeline', 'pipeline_error'])
    d = dict(id=j.id, title=j.title, company=j.company_name, company_id=j.company_id, location=j.location, country=j.country, url=j.url, source=j.source,
             source_label=SOURCE_LABELS.get(j.source, j.source), status=j.status, status_note=j.status_note, pipeline=j.pipeline,
             pipeline_error=j.pipeline_error, language=j.language, skip_reason=j.skip_reason if j.status == 'New' else '', found_at=iso(j.found_at), posted_at=iso(j.posted_at), focus_area=j.focus_area.name if j.focus_area else '',
             contact_email=j.contact_email, has_draft=j.emails.filter(status__in=['Draft', 'Approved']).exists())
    if full:
        d['description'] = j.description
        d['company_website'] = j.company_website
        d['contact_source'] = j.contact_source
        d['image_count'] = len(j.image_urls or [])
        d['image_text'] = j.image_text
        d['emails'] = [email_d(e) for e in j.emails.all()[:10]]
    return d


def company_d(c, full=False):
    d = dict(id=c.id, name=c.name, website=c.website, summary=c.summary, research_status=c.research_status, research_quality=c.research_quality,
             researched_at=iso(c.researched_at), job_count=getattr(c, 'job_count', None) if hasattr(c, 'job_count') else c.jobs.count(),
             tech_stack=c.tech_stack)
    if full:
        d.update(offering=c.offering, projects=c.projects, needs=c.needs, source_urls=c.source_urls, research_error=c.research_error,
                 contacts=[contact_d(x) for x in c.contacts.all()], jobs=[job_d(j) for j in c.jobs.all()[:30]])
    return d


def email_d(e):
    return dict(id=e.id, job_id=e.job_id, job_title=e.job.title, job_url=e.job.url, company=e.company.name if e.company else e.job.company_name,
                company_id=e.company_id, language=e.language, has_email=bool(e.to_email), to_email=e.to_email, to_name=e.to_name, subject=e.subject, body=e.body, status=e.status, source=e.source,
                source_label=e.source_label or SOURCE_LABELS.get(e.source, e.source), warnings=e.warnings, model_info=e.model_info,
                created=iso(e.created), sent_at=iso(e.sent_at), mailbox_saved=bool(e.mailbox_saved_at), mailbox_address=e.mailbox_address)


def area_d(a):
    return dict(id=a.id, name=a.name, keywords=a.keywords, exclude=a.exclude, countries=a.country_list, enabled=a.enabled, job_count=a.jobs.count())


SETTING_FIELDS = {'sender_name': 120, 'sender_role': 120, 'company_name': 150, 'company_website': 300, 'phone': 60, 'calendar_url': 300, 'offer': 3000,
                  'proof_points': 3000}


def settings_d(s):
    d = {k: getattr(s, k) for k in SETTING_FIELDS}
    d.update(auto_search=s.auto_search, search_interval_hours=s.search_interval_hours, search_days=s.search_days, auto_process=s.auto_process, use_web_search=s.use_web_search,
             scheduler=pipeline.scheduler_status(), max_open_drafts=s.max_open_drafts, last_auto_run=iso(s.last_auto_run), next_auto_run=iso((s.last_auto_run + timedelta(hours=max(1, s.search_interval_hours))) if s.last_auto_run else None), ready_for_email=s.ready_for_email, ai_ready=llm.ready(),
             ai=llm.model_info())
    return d


def run_d(r):
    return dict(id=r.id, started=iso(r.started), finished=iso(r.finished), trigger=r.trigger, status=r.status, stats=r.stats, error=r.error)


@endpoint(['GET'])
def overview(request):
    jobs = JobPosting.objects
    by_status = {x['status']: x['n'] for x in jobs.values('status').annotate(n=Count('id'))}
    since = timezone.now() - timedelta(days=7)
    last = SearchRun.objects.first()
    s = LeadSettings.get()
    return Response(dict(
        jobs_total=jobs.count(), jobs_week=jobs.filter(found_at__gte=since).count(), by_status={k: by_status.get(k, 0) for k in JOB_STATUSES},
        companies=Company.objects.count(), companies_researched=Company.objects.filter(research_status='done').count(),
        emails_draft=OutreachEmail.objects.filter(status='Draft').count(), emails_approved=OutreachEmail.objects.filter(status='Approved').count(),
        emails_sent=OutreachEmail.objects.filter(status='Sent').count(), last_run=run_d(last) if last else None,
        by_source={x['source']: x['n'] for x in jobs.values('source').annotate(n=Count('id'))}, queue=pipeline.queue_state(),
        recent=[job_d(j) for j in jobs.all()[:6]], setup=dict(settings=s.ready_for_email, ai=llm.ready(), focus=FocusArea.objects.filter(enabled=True).exists())))


@endpoint(['GET', 'POST'])
def focus_areas(request):
    if request.method == 'GET':
        return Response([area_d(a) for a in FocusArea.objects.all()])
    return Response(area_d(save_area(FocusArea(), request.data)), status=201)


def save_area(a, data):
    name = text(data, 'name', 100, True)
    if FocusArea.objects.filter(name__iexact=name).exclude(pk=a.pk).exists():
        raise Bad('A focus area with this name already exists.')
    kw = text(data, 'keywords', 1500, True)
    countries = data.get('countries', ['DE', 'AT', 'CH'])
    if isinstance(countries, str):
        countries = countries.split(',')
    countries = [c for c in countries if c in dict(COUNTRIES)]
    if not countries:
        raise Bad('Choose at least one country.')
    a.name, a.keywords, a.exclude, a.countries = name, kw, text(data, 'exclude', 1000), ','.join(countries)
    if 'enabled' in data:
        a.enabled = bool(data['enabled'])
    a.save()
    return a


@endpoint(['PUT', 'DELETE'])
def focus_area(request, id):
    a = get_or_404(FocusArea, id)
    if request.method == 'DELETE':
        a.delete()
        return Response(status=204)
    return Response(area_d(save_area(a, request.data)))


def filtered_jobs(p):
    """Job list filters shared by the list and the bulk actions. p is a QueryDict or a plain dict."""
    q = JobPosting.objects.select_related('focus_area').all()
    if p.get('status') in JOB_STATUSES:
        q = q.filter(status=p['status'])
    if p.get('source') in SOURCE_LABELS:
        q = q.filter(source=p['source'])
    if p.get('country') in dict(COUNTRIES):
        q = q.filter(country=p['country'])
    if str(p.get('focus', '')).isdigit():
        q = q.filter(focus_area_id=int(p['focus']))
    if str(p.get('company', '')).isdigit():
        q = q.filter(company_id=int(p['company']))
    if str(p.get('waiting', '')) == '1':
        q = q.filter(status='New', pipeline='idle', emails__isnull=True)
    if p.get('q'):
        t = str(p['q'])[:100]
        q = q.filter(Q(title__icontains=t) | Q(company_name__icontains=t) | Q(location__icontains=t))
    return q


@endpoint(['GET'])
def jobs(request):
    q = filtered_jobs(request.query_params)
    p = request.query_params
    try:
        limit, offset = min(int(p.get('limit', 50)), 200), max(int(p.get('offset', 0)), 0)
    except ValueError:
        raise Bad('Invalid paging.')
    total = q.count()
    return Response({'total': total, 'items': [job_d(j) for j in q[offset:offset + limit]], 'queue': pipeline.queue_state()})


def contacted(q):
    """Jobs that were already emailed. They stay, so the same company is not emailed again by mistake."""
    return q.filter(Q(status='Contacted') | Q(emails__status='Sent')).distinct()


@endpoint(['POST'])
def jobs_bulk(request):
    d = request.data
    action = str(d.get('action') or '')
    if action not in ('delete', 'skip'):
        raise Bad('Unknown action.')
    if d.get('all'):
        q = filtered_jobs(d.get('filters') if isinstance(d.get('filters'), dict) else {})
    else:
        ids = d.get('ids')
        if not isinstance(ids, list) or not ids or len(ids) > 1000 or not all(isinstance(i, int) for i in ids):
            raise Bad('Select at least one job.')
        q = JobPosting.objects.filter(pk__in=ids)
    q = q.exclude(pipeline__in=['queued', 'running'])
    keep = contacted(q).values_list('pk', flat=True)
    todo = JobPosting.objects.filter(pk__in=list(q.values_list('pk', flat=True))).exclude(pk__in=list(keep))
    n = todo.count()
    if action == 'delete':
        todo.delete()
        pipeline.kick_safe()
    else:
        todo.update(status='Skipped', status_note='Skipped by hand')
    return Response({'done': n, 'kept': len(keep)})


@endpoint(['GET', 'DELETE'])
def job(request, id):
    j = get_or_404(JobPosting, id)
    if request.method == 'DELETE':
        if contacted(JobPosting.objects.filter(pk=j.pk)).exists():
            raise Bad('This job was already emailed. It stays in the list so the company is not contacted again by mistake.')
        j.delete()
        pipeline.kick_safe()                    # a deleted draft frees a slot
        return Response(status=204)
    return Response(job_d(j, full=True))


@endpoint(['POST'])
def job_process(request, id):
    j = get_or_404(JobPosting, id)
    if not LeadSettings.get().ready_for_email:
        raise Bad('Fill in sender name and company name in Lead Generation > Settings first.')
    if not llm.ready():
        raise Bad('AI is not configured. Set OPENAI_API_KEY or GEMINI_API_KEY in .env and restart the backend.', 503)
    started = pipeline.start_process(j.id)
    return Response({'started': started}, status=202)


@endpoint(['POST'])
def job_status(request, id):
    j = get_or_404(JobPosting, id)
    st = str(request.data.get('status') or '')
    if st not in JOB_STATUSES:
        raise Bad('Invalid status.')
    j.status, j.status_note = st, text(request.data, 'note', 200)
    j.save(update_fields=['status', 'status_note'])
    return Response(job_d(j))


@endpoint(['POST'])
def search(request):
    s = LeadSettings.get()
    try:
        days = max(1, min(int(request.data.get('days', s.search_days)), 100))
    except (TypeError, ValueError):
        raise Bad('Invalid number of days.')
    if not FocusArea.objects.filter(enabled=True).exists():
        raise Bad('Turn on at least one focus area first.')
    web_only = bool(request.data.get('web_only'))
    country = str(request.data.get('country') or '').upper()
    city = ' '.join(str(request.data.get('city') or '').split())[:80]
    focus = request.data.get('focus')
    if country and country not in dict(COUNTRIES):
        raise Bad('Choose Germany, Austria or Switzerland.')
    if focus and not (isinstance(focus, int) and FocusArea.objects.filter(pk=focus, enabled=True).exists()):
        raise Bad('This focus area is not available.')
    if web_only and not llm.ready():
        raise Bad('AI is not configured. Set OPENAI_API_KEY or GEMINI_API_KEY in .env and restart the backend.')
    run = pipeline.run_search('manual', days=days, web_only=web_only, country=country, city=city, focus_id=focus or None)
    queued = pipeline.queue_new_jobs(run)
    return Response(dict(run_d(run), queued=queued, queue=pipeline.queue_state()), status=201)


@endpoint(['GET'])
def runs(request):
    return Response([run_d(r) for r in SearchRun.objects.all()[:10]])


@endpoint(['POST'])
def sources_check(request):
    return Response({k: dict(v, label=SOURCE_LABELS.get(k, k)) for k, v in sources.check_sources().items()})


@endpoint(['GET'])
def companies(request):
    q = Company.objects.annotate(job_count=Count('jobs'))
    t = request.query_params.get('q', '')[:100]
    if t:
        q = q.filter(name__icontains=t)
    return Response([company_d(c) for c in q.filter(job_count__gt=0).order_by('-job_count', 'name')[:300]])


@endpoint(['GET'])
def company(request, id):
    return Response(company_d(get_or_404(Company, id), full=True))


@endpoint(['POST'])
def company_research(request, id):
    c = get_or_404(Company, id)
    j = c.jobs.first()
    if not j:
        raise Bad('This company has no saved job posting.')
    research.research_company(c, j)
    return Response(company_d(c, full=True))


@endpoint(['POST'])
def contact_add(request, id):
    c = get_or_404(Company, id)
    email = text(request.data, 'email', 254)
    if email and not EMAIL_OK.match(email):
        raise Bad('This email address is not valid.')
    name = text(request.data, 'name', 150)
    if not email and not name:
        raise Bad('Enter a name or an email address.')
    x = Contact.objects.create(company=c, name=name, role=text(request.data, 'role', 150), email=email.lower(), kind='person',
                               source_label='Added by hand')
    return Response(contact_d(x), status=201)


@endpoint(['GET'])
def emails(request):
    q = OutreachEmail.objects.select_related('job', 'company').all()
    st = request.query_params.get('status')
    if st in EMAIL_STATUSES:
        q = q.filter(status=st)
    if request.query_params.get('job', '').isdigit():
        q = q.filter(job_id=int(request.query_params['job']))
    if request.query_params.get('has_email') in ('0', '1'):
        q = q.filter(to_email='') if request.query_params['has_email'] == '0' else q.exclude(to_email='')
    return Response([email_d(e) for e in q[:300]])


@endpoint(['PUT'])
def email_update(request, id):
    e = get_or_404(OutreachEmail, id)
    if e.status not in ('Draft', 'Approved'):
        raise Bad('Only drafts and approved emails can be edited.')
    to = text(request.data, 'to_email', 254)
    if to and not EMAIL_OK.match(to):
        raise Bad('The recipient email address is not valid.')
    subject, body = text(request.data, 'subject', 150, True), text(request.data, 'body', 6000, True)
    e.to_email, e.to_name, e.subject, e.body = to.lower(), text(request.data, 'to_name', 150), subject, body
    e.mailbox_saved_at, e.mailbox_address = None, ''   # the copy in the mailbox is outdated now
    if e.status == 'Approved':
        e.status = 'Draft'
    e.warnings = [w for w in e.warnings if 'No verified email' not in w] if to else e.warnings
    e.save()
    return Response(email_d(e))


@endpoint(['POST'])
def email_to_mailbox(request, id):
    """Put a copy of this email into the Drafts folder of the company mailbox. Only on request, never automatic, never sent."""
    e = get_or_404(OutreachEmail, id)
    if e.status not in ('Draft', 'Approved'):
        raise Bad('Only drafts and approved emails can be saved to the mailbox.')
    if not e.mailbox_saved_at or e.mailbox_address != mailbox.config(request.user)['address']:   # same address = same state for everybody
        try:
            mailbox.save_draft(e, request.user)
        except mailbox.MailboxError as err:
            raise Bad(str(err))
        e.mailbox_saved_at, e.mailbox_address = timezone.now(), mailbox.config(request.user)['address']
        if e.status == 'Draft':
            e.status = 'Approved'               # handed over to the mailbox: it no longer needs review here, so the next waiting job starts
        e.save(update_fields=['mailbox_saved_at', 'mailbox_address', 'status'])
        pipeline.kick_safe()
    return Response(email_d(e))


@endpoint(['GET'])
def scheduler_state(request):
    return Response(pipeline.scheduler_status())


@endpoint(['GET'])
def mailbox_status(request):
    return Response(mailbox.status(request.user))


@endpoint(['POST'])
def mailbox_connect(request):
    try:
        mailbox.connect(request.user, str(request.data.get('address') or ''), str(request.data.get('password') or ''))
    except mailbox.MailboxError as err:
        raise Bad(str(err))
    return Response(mailbox.status(request.user))


@endpoint(['POST'])
def mailbox_disconnect(request):
    mailbox.disconnect(request.user)
    return Response(mailbox.status(request.user))


@endpoint(['POST'])
def mailbox_check(request):
    try:
        folder = mailbox.check(request.user)
    except mailbox.MailboxError as err:
        raise Bad(str(err))
    return Response({'ok': True, 'address': mailbox.config(request.user)['address'], 'folder': folder})


ALLOWED = {'Draft': {'Approved', 'Discarded'}, 'Approved': {'Draft', 'Sent', 'Discarded'}, 'Sent': set(), 'Discarded': {'Draft'}}


@endpoint(['POST'])
def email_transition(request, id):
    e = get_or_404(OutreachEmail, id)
    to = str(request.data.get('status') or '')
    if to not in ALLOWED.get(e.status, set()):
        raise Bad(f'An email that is {e.status} cannot become {to}.')
    if to == 'Approved' and not (e.to_email and EMAIL_OK.match(e.to_email)):
        raise Bad('Add a valid recipient email address before approving.')
    e.status = to
    if to == 'Sent':
        e.sent_at = timezone.now()
        JobPosting.objects.filter(pk=e.job_id).update(status='Contacted')
    e.save()
    if to in ('Approved', 'Discarded', 'Sent'):
        pipeline.kick_safe()                    # the draft no longer needs review: the next job on the waiting list starts
    return Response(email_d(e))


@endpoint(['POST'])
def email_regenerate(request, id):
    e = get_or_404(OutreachEmail, id)
    if e.status == 'Sent':
        raise Bad('A sent email cannot be regenerated.')
    if not llm.ready():
        raise Bad('AI is not configured.', 503)
    pipeline.start_process(e.job_id)
    return Response({'started': True}, status=202)


@endpoint(['GET', 'PUT'])
def settings_view(request):
    s = LeadSettings.get()
    if request.method == 'PUT':
        d = request.data
        for k, lim in SETTING_FIELDS.items():
            if k in d:
                setattr(s, k, text(d, k, lim))
        for k, lo, hi in [('search_interval_hours', 1, 168), ('search_days', 1, 100), ('max_open_drafts', 1, 100)]:
            if k in d:
                try:
                    v = int(d[k])
                except (TypeError, ValueError):
                    raise Bad(f'{k} must be a number.')
                if not lo <= v <= hi:
                    raise Bad(f'{k} must be between {lo} and {hi}.')
                setattr(s, k, v)
        for k in ('auto_search', 'auto_process', 'use_web_search'):
            if k in d:
                setattr(s, k, bool(d[k]))
        for k in ('company_website', 'calendar_url'):
            v = getattr(s, k)
            if v and (re.match(r'^[A-Za-z][A-Za-z0-9+.\-]*:(?!//)(?!\d)', v) or urlsplit(v if '://' in v else 'https://' + v).scheme not in ('http', 'https')):
                raise Bad('Website must be an http or https address.')
        s.save()
        pipeline.kick_safe()                    # a higher limit or switching automatic drafts on may free work
    return Response(settings_d(s))
