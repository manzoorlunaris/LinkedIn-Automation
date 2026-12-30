"""Search runs, the per-job pipeline (research the company, write the draft) and the waiting list that feeds it."""
import threading
import time
from datetime import timedelta

from django.db import close_old_connections, models, transaction
from django.utils import timezone

from . import emailgen, images, llm, research, sources
from .matching import company_key, dedupe_key, detect_country, is_agency, title_matches
from .models import Company, Contact, FocusArea, JobPosting, LeadSettings, OutreachEmail, SearchRun, SOURCE_LABELS

RUN_LOCK = threading.Lock()
RUNNING = set()
STATE = {'active': False, 'again': False}   # the waiting-list worker of this process
BACKGROUND = True                           # tests switch this off so work runs inline
RECENT_DAYS = 90                            # a company that got an email is left alone for this long
MAX_ATTEMPTS = 40                           # jobs examined in one pass (bounds AI usage)
NO_EMAIL = 'No email address found. Press "Research + draft" if you still want to write to them by hand.'


def search_terms(areas):
    """One query per keyword (deduplicated), remembering which focus area asked for it."""
    terms = {}
    for a in areas:
        for kw in a.keyword_list:
            terms.setdefault(kw.lower(), (kw, a))
    return list(terms.values())


def spread_terms(areas, limit=60):
    """Keywords taken in turns from every focus area (1st of each, then 2nd of each ...), so a capped source still serves all areas."""
    lists = [[kw for kw in a.keyword_list] for a in areas]
    seen, out = set(), []
    for i in range(max((len(x) for x in lists), default=0)):
        for kws in lists:
            if i < len(kws) and kws[i].lower() not in seen:
                seen.add(kws[i].lower())
                out.append(kws[i])
    return out[:limit]


def assign_area(title, areas):
    for a in areas:
        if title_matches(title, a.keyword_list, a.exclude_list):
            return a
    return None


def store_job(row, area):
    """Insert a normalized posting unless already known. Returns the job or None for duplicates."""
    company = (row.get('company') or '').strip()
    title = (row.get('title') or '').strip()
    if not company or not title:
        return None
    key = dedupe_key(company, title, row.get('location'))
    if JobPosting.objects.filter(source=row['source'], source_id=row['source_id']).exists() or JobPosting.objects.filter(dedupe_key=key).exists():
        return None
    country = row.get('country') or detect_country(row.get('location'))
    agency = is_agency(company)
    job = JobPosting.objects.create(
        source=row['source'], source_id=row['source_id'], dedupe_key=key, company_name=company[:250], title=title[:300],
        description=row.get('description') or '', url=row.get('url') or '', location=(row.get('location') or '')[:250], country=country,
        posted_at=row.get('posted_at'), company_website=row.get('company_website') or '', contact_email=row.get('contact_email') or '',
        contact_name=row.get('contact_name') or '', image_urls=row.get('image_urls') or [], focus_area=area, status='Skipped' if agency else 'New',
        status_note='Looks like a staffing agency or recruiter' if agency else (row.get('note') or '')[:200])
    return job


def run_search(trigger='manual', days=14, web_only=False, country='', city='', focus_id=None):
    """Query every enabled focus area on every source and save all matching postings. Returns the SearchRun.

    web_only=True runs the AI web search only, optionally for one country, one city and one focus area."""
    run = SearchRun.objects.create(trigger=trigger)
    areas = list(FocusArea.objects.filter(enabled=True))
    if focus_id:
        areas = [a for a in areas if a.id == focus_id]
    stats = {k: {'found': 0, 'new': 0, 'error': ''} for k in sources.SOURCES if not web_only or k == 'websearch'}
    new_ids = []

    def keep(row, source):
        stats[source]['found'] += 1
        area = assign_area(row['title'], areas)
        allowed = [country] if country else area.country_list if area else []
        if not area or row.get('country') not in allowed:
            return
        job = store_job(row, area)
        if job:
            stats[source]['new'] += 1
            new_ids.append((job.id, source))

    terms = search_terms(areas)
    wanted = {c for a in areas for c in a.country_list}
    if country:
        wanted &= {country}     # one country chosen: do not ask the sources of the other countries
    place = ', '.join(x for x in (city, {'DE': 'Germany', 'AT': 'Austria', 'CH': 'Switzerland'}.get(country, '')) if x)
    try:
        if not web_only and 'DE' in wanted:
            for kw, _ in terms:
                try:
                    for row in sources.search_bundesagentur(kw, days=days):
                        keep(row, 'bundesagentur')
                except sources.SourceError as e:
                    stats['bundesagentur']['error'] = str(e)
                    break
        try:
            if wanted and not web_only:
                for row in sources.fetch_arbeitnow():
                    if row.get('posted_at') is None or row['posted_at'] >= timezone.now() - timedelta(days=days):
                        keep(row, 'arbeitnow')
        except sources.SourceError as e:
            stats['arbeitnow']['error'] = str(e)
        if wanted & {'AT', 'CH'} and not web_only:
            for kw in spread_terms(areas):
                try:
                    for row in sources.search_eures(kw, countries=[c.lower() for c in wanted & {'AT', 'CH'}]):
                        keep(row, 'eures')
                except sources.SourceError as e:
                    stats['eures']['error'] = f'{kw}: {e}'
                    if e.status not in (400, 404):      # a bad keyword only skips that keyword
                        break
                time.sleep(1.5)
        if (web_only or LeadSettings.get().use_web_search) and llm.ready():
            for a in areas:
                try:
                    rows, info = sources.search_web(a.name, a.keyword_list, [country] if country else a.country_list, days=min(days, 14), city=city)
                    stats['websearch']['notes'] = stats['websearch'].get('notes', []) + [f"{a.name}{' in ' + place if place else ''}: AI returned {info['returned']}, kept {info['kept']}"
                                                                                         + (f", dropped {sum(info['dropped'].values())} (no real source link)" if sum(info['dropped'].values()) else '')]
                    for row in rows:
                        keep(row, 'websearch')
                except (llm.LLMError, sources.SourceError) as e:
                    stats['websearch']['error'] = str(e)[:200]
                    break
        elif web_only or LeadSettings.get().use_web_search:
            stats['websearch']['error'] = 'AI is not configured (needed for web search).'
        # Bundesagentur list results carry no description. Fetch it only for postings we kept.
        for job_id, source in new_ids:
            if source == 'bundesagentur':
                job = JobPosting.objects.get(pk=job_id)
                try:
                    row = sources.enrich_bundesagentur(dict(source_id=job.source_id, company=job.company_name, external_url=''))
                    job.description, job.company_website, job.contact_email = row['description'], row['company_website'], row['contact_email']
                    job.save(update_fields=['description', 'company_website', 'contact_email'])
                except sources.SourceError:
                    pass
        for job_id, source in new_ids:      # web search items only carry a short summary: try to read the posting page itself
            if source == 'websearch':
                job = JobPosting.objects.get(pk=job_id)
                try:
                    from . import netutil
                    _, html = netutil.safe_get(job.url, timeout=8)
                    page = netutil.parse_html(html, job.url)
                    text = page.text
                    imgs = netutil.pick_images(page.images)
                    if imgs:
                        job.image_urls = imgs
                        job.save(update_fields=['image_urls'])
                    if len(text) > len(job.description) + 200:
                        job.description = text[:8000]
                        job.contact_email = job.contact_email or (netutil.find_emails(text) or [''])[0]
                        job.save(update_fields=['description', 'contact_email'])
                except Exception:
                    pass
        run.status = 'done'
    except Exception as e:
        run.status, run.error = 'failed', f'{type(e).__name__}'
    run.stats, run.finished = stats, timezone.now()
    run.save()
    run.new_job_ids = [i for i, _ in new_ids]
    return run


def ckey(name):
    return company_key(name) or (name or '').lower()[:240]


def company_notice(company, job):
    """Why this company should not get another email right now ('' when it is fine)."""
    if not company:
        return ''
    open_mail = OutreachEmail.objects.filter(company=company, status__in=['Draft', 'Approved']).exclude(job=job).select_related('job').first()
    if open_mail:
        return f'This company already has an open email ("{open_mail.job.title}").'
    sent = OutreachEmail.objects.filter(company=company, status='Sent', sent_at__gte=timezone.now() - timedelta(days=RECENT_DAYS)).order_by('-sent_at').first()
    if sent:
        return f'This company was emailed on {sent.sent_at:%d %b %Y}, less than {RECENT_DAYS} days ago.'
    return ''


def process_job(job_id, auto=False):
    """Research the company and create (or refresh) an email draft in the language of the posting. Safe to call repeatedly.

    auto=True is the waiting-list mode: a job without a verified email address gets no draft (a person can still draft it by hand)."""
    job = JobPosting.objects.get(pk=job_id)
    job.pipeline, job.pipeline_error, job.pipeline_updated = 'running', '', timezone.now()
    job.save(update_fields=['pipeline', 'pipeline_error', 'pipeline_updated'])
    try:
        company, _ = Company.objects.get_or_create(key=ckey(job.company_name), defaults={'name': job.company_name})
        if job.company_id != company.id:
            job.company = company
            job.save(update_fields=['company'])
        if job.image_urls and not job.image_text and llm.ready():
            images.read_images(job)             # contact details printed inside images of the posting
        if company.research_status != 'done':
            research.research_company(company, job)
        if job.status == 'New':
            job.status = 'Researched'
        settings = LeadSettings.get()
        if not settings.ready_for_email:
            raise llm.LLMError('Fill in sender name and company name in Lead Generation > Settings first.')
        if not llm.ready():
            raise llm.LLMError('AI is not configured (set OPENAI_API_KEY or GEMINI_API_KEY in .env).')
        contact, to_email, to_name, warnings = research.choose_recipient(company, job)
        if auto and not to_email:
            job.skip_reason = NO_EMAIL
            job.pipeline = 'idle'
            job.pipeline_updated = timezone.now()
            job.save()
            return job
        if contact and contact.source_label == 'Job posting image':
            warnings.append('The address was read from an image in the posting. Check the spelling before sending.')
        notice = company_notice(company, job)
        if notice:
            warnings.insert(0, notice + ' Make sure a second email is really wanted.')
        lang = emailgen.resolve_language(job)
        subject, body, more = emailgen.generate_email(job, company, to_name, lang)
        job.language, job.skip_reason = lang, ''
        info = {'source': job.source, 'source_label': SOURCE_LABELS.get(job.source, job.source)}
        with transaction.atomic():
            OutreachEmail.objects.filter(job=job, status__in=['Draft', 'Approved']).update(status='Discarded')   # a regenerated email replaces the open one, also an approved one
            OutreachEmail.objects.create(job=job, company=company, contact=contact, to_email=to_email, to_name=to_name, subject=subject, body=body,
                                         language=lang, warnings=warnings + more, model_info=llm.model_info(), **info)
        if job.status in ('New', 'Researched'):
            job.status = 'Drafted'
        job.pipeline = 'idle'
    except llm.LLMError as e:
        job.pipeline, job.pipeline_error = 'failed', str(e)[:480]
    except Exception as e:
        job.pipeline, job.pipeline_error = 'failed', f'Unexpected error ({type(e).__name__})'
    job.pipeline_updated = timezone.now()
    job.save()
    return job


def _worker(job_id):
    close_old_connections()
    try:
        process_job(job_id)
    finally:
        with RUN_LOCK:
            RUNNING.discard(job_id)
        close_old_connections()


def start_process(job_id, background=True):
    """Queue processing of one job. In tests (background=False) it runs inline."""
    with RUN_LOCK:
        if job_id in RUNNING:
            return False
        RUNNING.add(job_id)
    JobPosting.objects.filter(pk=job_id).update(pipeline='queued', pipeline_error='')
    if background:
        threading.Thread(target=_worker, args=(job_id,), daemon=True).start()
    else:
        _worker(job_id)
    return True


# --- waiting list --------------------------------------------------------------------------------------------------
def open_drafts():
    """Drafts that still wait for a person's review. Approved and sent emails no longer count."""
    return OutreachEmail.objects.filter(status='Draft').count()


def eligible_jobs():
    """Jobs the waiting list may work on, best first, with the ones that must wait removed (and the reason saved on them).

    Order: jobs with a verified address first, then jobs of companies whose address is already known, then the rest, newest first.
    Rules: one open email per company, and no new email to a company that was emailed within the last 90 days."""
    jobs = list(JobPosting.objects.filter(status='New', pipeline='idle', emails__isnull=True))
    if not jobs:
        return []
    keys = {ckey(j.company_name) for j in jobs}
    companies = {c.key: c for c in Company.objects.filter(key__in=keys)}
    with_address = set(Contact.objects.exclude(email='').filter(company__key__in=keys).values_list('company__key', flat=True))
    busy = {}
    for e in OutreachEmail.objects.filter(status__in=['Draft', 'Approved'], company__key__in=keys).select_related('job'):
        busy[e.company.key] = f'Waiting: this company already has an open email ("{e.job.title}").'
    since = timezone.now() - timedelta(days=RECENT_DAYS)
    for e in OutreachEmail.objects.filter(status='Sent', sent_at__gte=since, company__key__in=keys).select_related('company'):
        busy.setdefault(e.company.key, f'Skipped for now: this company was emailed on {e.sent_at:%d %b %Y} (less than {RECENT_DAYS} days ago).')

    def tier(j):
        if j.contact_email:
            return 0
        if ckey(j.company_name) in with_address:
            return 1
        return 2 if (j.image_urls and not j.image_text) else 3
    jobs.sort(key=lambda j: (tier(j), -(j.found_at.timestamp() if j.found_at else 0), -j.id))
    out, seen = [], set()
    for j in jobs:
        k = ckey(j.company_name)
        reason = busy.get(k) or ('Waiting: another job of this company is drafted first.' if k in seen else '')
        if reason:
            if j.skip_reason != reason:
                JobPosting.objects.filter(pk=j.pk).update(skip_reason=reason)
            continue
        seen.add(k)
        out.append(j)
    return out


def queue_state():
    """What the waiting list can do right now: dict(slots, waiting, reason). An empty reason means it may work."""
    s = LeadSettings.get()
    slots = max(0, s.max_open_drafts - open_drafts())
    waiting = JobPosting.objects.filter(status='New', pipeline='idle', emails__isnull=True).count()
    reason = ''
    if not s.auto_process:
        reason = 'Automatic drafts are switched off in Lead Settings.'
    elif not s.ready_for_email:
        reason = 'Drafts were not started: fill in your name and company in Lead Settings first.'
    elif not llm.ready():
        reason = 'Drafts were not started: the AI key is missing in .env.'
    elif slots == 0 and waiting:
        reason = f'{waiting} job{"s" if waiting != 1 else ""} wait in the list. New drafts start when you approve or discard some of the {s.max_open_drafts} open drafts.'
    return dict(slots=slots, waiting=waiting, reason=reason, open=open_drafts(), limit=s.max_open_drafts, refilling=STATE['active'])


def _pass():
    """One run of the waiting list: write drafts while there is a free slot, one job at a time."""
    attempts = 0
    while attempts < MAX_ATTEMPTS:
        st = queue_state()
        if st['reason'] or st['slots'] <= 0:
            break
        todo = eligible_jobs()
        if not todo:
            break
        job = todo[0]
        attempts += 1
        if JobPosting.objects.filter(pk=job.pk, pipeline='idle').update(pipeline='queued', pipeline_updated=timezone.now()) != 1:
            continue                            # another process took it
        with RUN_LOCK:
            RUNNING.add(job.pk)
        try:
            process_job(job.pk, auto=True)
        finally:
            with RUN_LOCK:
                RUNNING.discard(job.pk)
    left = eligible_jobs()
    if left:
        st = queue_state()
        note = 'Waiting for a free draft slot.' if st['slots'] <= 0 else 'In the queue, starts shortly.'
        JobPosting.objects.filter(pk__in=[j.pk for j in left]).exclude(skip_reason=note).update(skip_reason=note)


def kick(background=None):
    """Start the waiting list if it has work. Returns how many drafts it can start now. Safe to call often."""
    background = BACKGROUND if background is None else background
    st = queue_state()
    if st['reason'] or st['slots'] <= 0:
        return 0
    n = min(st['slots'], len(eligible_jobs()))
    if not n:
        return 0
    with RUN_LOCK:
        if STATE['active']:
            STATE['again'] = True
            return n
        STATE['active'] = True

    def run():
        close_old_connections()
        try:
            while True:
                with RUN_LOCK:
                    STATE['again'] = False
                _pass()
                with RUN_LOCK:
                    if not STATE['again']:
                        STATE['active'] = False
                        break
        except Exception:
            with RUN_LOCK:
                STATE['active'] = False
        finally:
            close_old_connections()
    if background:
        threading.Thread(target=run, daemon=True).start()
    else:
        run()
    return n


def kick_safe():
    try:
        return kick()
    except Exception:
        return 0


def queue_new_jobs(run=None, background=None):
    """After a search: feed the waiting list. Kept under its old name."""
    return kick(background)


def heartbeat():
    """run_scheduler calls this in every loop so the app can show whether the scheduler is running."""
    LeadSettings.objects.filter(pk=LeadSettings.get().pk).update(scheduler_seen=timezone.now())


def scheduler_status():
    seen = LeadSettings.get().scheduler_seen
    return {'running': bool(seen and timezone.now() - seen < timedelta(minutes=3)), 'seen': seen.isoformat() if seen else ''}


SEARCH_LOCK = threading.Lock()   # one automatic search at a time in this process


def recover_stuck(minutes=20):
    """After a crash or a restart, jobs left as queued/running and searches left as running would wait forever. Put them back."""
    cut = timezone.now() - timedelta(minutes=minutes)
    with RUN_LOCK:
        busy = set(RUNNING)
    stale = JobPosting.objects.filter(pipeline__in=['queued', 'running']).exclude(pk__in=busy)
    stale = stale.filter(models.Q(pipeline_updated__lt=cut) | models.Q(pipeline_updated__isnull=True)) if minutes else stale
    n = stale.update(pipeline='idle')
    SearchRun.objects.filter(status='running', started__lt=cut).update(status='failed', error='Interrupted (the server was restarted)', finished=timezone.now())
    return n


def search_due(s):
    return bool(s.auto_search and not (s.last_auto_run and timezone.now() - s.last_auto_run < timedelta(hours=max(1, s.search_interval_hours))))


def auto_tick(background=False):
    """Called by the scheduler loop. Runs the full search (all sources plus the AI web search when enabled) at the configured
    interval, then keeps the waiting list moving. background=True runs the search in its own thread so that LinkedIn
    publishing in the same loop is never blocked by a long search."""
    recover_stuck()
    s = LeadSettings.get()
    if search_due(s) and SEARCH_LOCK.acquire(blocking=False):
        s.last_auto_run = timezone.now()
        s.save(update_fields=['last_auto_run'])
        days = s.search_days

        def go():
            close_old_connections()
            try:
                print('Lead search started (all sources + AI web search if on).', flush=True)
                run = run_search('auto', days=days)
                stats = run.stats if isinstance(run.stats, dict) else {}
                print(f'Lead search {run.status}: {sum(v.get("new", 0) for v in stats.values())} new jobs.', flush=True)
                kick(background)
            except Exception as e:
                print('leads auto search failed:', type(e).__name__, str(e)[:200], flush=True)
            finally:
                SEARCH_LOCK.release()
                close_old_connections()
        if background:
            threading.Thread(target=go, daemon=True).start()
            return 0
        go()
    return kick(True)
