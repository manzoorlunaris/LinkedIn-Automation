"""Company research: find the real website, read a few public pages, extract contacts, summarize with AI.

Rules that keep emails accurate:
- An email address is only used if it appears literally in a fetched page or in the job posting.
- Names of decision makers come only from the Impressum/team pages text, never from AI memory.
"""
import re
from urllib.parse import urlsplit

from django.utils import timezone

from . import llm, netutil
from .matching import company_token, detect_tech, fold
from .models import Company, Contact

PAGE_HINTS = [('impressum', 'Impressum'), ('imprint', 'Impressum'), ('kontakt', 'Kontakt page'), ('contact', 'Contact page'),
              ('ueber-uns', 'About page'), ('über-uns', 'About page'), ('about', 'About page'), ('unternehmen', 'About page'),
              ('team', 'Team page'), ('karriere', 'Career page'), ('jobs', 'Career page'), ('career', 'Career page'),
              ('produkte', 'Products page'), ('products', 'Products page'), ('loesungen', 'Products page'), ('lösungen', 'Products page'),
              ('leistungen', 'Products page'), ('services', 'Products page'), ('solutions', 'Products page')]
MAX_PAGES = 6
TITLES = r'(?:Dr\.?|Prof\.?|Dipl\.?-?[A-Za-z]*\.?|Ing\.?|Mag\.?|M\.?\s?Sc\.?|B\.?\s?Sc\.?)'
ROLE_RX = r'(Gesch(?:ä|ae)ftsf(?:ü|ue)hrer(?:in)?|Gesch(?:ä|ae)ftsleitung|Inhaber(?:in)?|Vorstand|Vorstandsvorsitzende[r]?|CEO|CTO|Managing Director|Gr(?:ü|ue)nder(?:in)?|Founder|Gesch(?:ä|ae)ftsf(?:ü|ue)hrender Gesellschafter(?:in)?|Prokurist(?:in)?|Leiter(?:in)? IT|Head of (?:IT|Engineering|Development))'
NAME_RX = r'((?:' + TITLES + r'\s+)*[A-ZÄÖÜ][a-zäöüß]+(?:[-\s][A-ZÄÖÜ][a-zäöüß]+){1,2})'


def website_from_email(email):
    host = str(email or '').rsplit('@', 1)[-1].lower()
    if not host or '.' not in host or netutil.is_blocked_employer_domain(host):
        return ''
    return 'https://' + host


def host_matches_company(url, name):
    token = company_token(name)
    host = netutil.registered_domain(urlsplit(url).hostname or '')
    return bool(token) and token.replace(' ', '') in host.replace('-', '')


def find_website(company, job):
    """Returns (url, how). Order: source gave it, application email domain, AI web search (checked against the company name)."""
    if job.company_website:
        return job.company_website, 'job source'
    for e in [job.contact_email]:
        w = website_from_email(e)
        if w:
            return w, 'application email domain'
    for e in netutil.find_emails(job.description):
        w = website_from_email(e)
        if w and host_matches_company(w, company.name):
            return w, 'email in job text'
    for u in re.findall(r'https?://[^\s<>"\')]+', job.description or ''):
        host = urlsplit(u).hostname or ''
        if host and not netutil.is_blocked_employer_domain(host) and host_matches_company(u, company.name):
            return f'https://{host}', 'link in job text'
    if llm.ready():
        try:
            data = llm.complete_json(
                'Find the official website of this company using web search. Return JSON {"website": "https://..."}. '
                'Return {"website": ""} if you are not sure. Never return job boards, social networks or directories.',
                {'company': company.name, 'location': job.location, 'country': job.country, 'job_title': job.title}, web_search=True)
            url = str(data.get('website') or '').strip()
            host = urlsplit(url).hostname or ''
            if host and not netutil.is_blocked_employer_domain(host):
                return f'https://{host}', 'web search'
        except llm.LLMError:
            pass
    return '', ''


def pick_pages(home_url, links):
    host = netutil.registered_domain(urlsplit(home_url).hostname)
    chosen, seen_labels = [], set()
    for hint, label in PAGE_HINTS:
        for url, text in links:
            parts = urlsplit(url)
            if netutil.registered_domain(parts.hostname) != host:
                continue
            hay = fold(parts.path + ' ' + text)
            if hint in hay and (url, label) not in chosen and len(chosen) < MAX_PAGES - 1 and (label not in seen_labels or label in ('Impressum', 'Contact page')):
                chosen.append((url, label))
                seen_labels.add(label)
                break
    return chosen


def extract_people(text):
    """Find 'Role: Name' or 'Name, Role' patterns in Impressum-like text."""
    people = []
    for m in re.finditer(ROLE_RX + r'[:\s,–-]+(?:ist|sind|:)?\s*' + NAME_RX, text):
        people.append((m.group(2).strip(), m.group(1).strip()))
    for m in re.finditer(NAME_RX + r'\s*[,(–-]\s*' + ROLE_RX, text):
        people.append((m.group(1).strip(), m.group(2).strip()))
    seen, out = set(), []
    bad = {'impressum', 'kontakt', 'telefon', 'adresse', 'datenschutz', 'vertreten', 'handelsregister', 'registergericht', 'umsatzsteuer'}
    for name, role in people:
        clean = re.sub(r'^(' + TITLES + r'\s+)+', '', name).strip()
        words = clean.split()
        if len(words) < 2 or len(words) > 3 or any(w.lower() in bad for w in words) or clean.lower() in seen:
            continue
        seen.add(clean.lower())
        out.append((name, role))
    return out[:5]


def extract_phones(text):
    out = []
    for m in netutil.PHONE_RE.findall(text or ''):
        p = ' '.join(m.split())
        if 8 <= len(re.sub(r'\D', '', p)) <= 15 and p not in out:
            out.append(p)
    return out[:3]


def person_email_match(email, name):
    local = email.split('@')[0].lower().replace('-', '.').replace('_', '.')
    parts = [fold(w) for w in re.sub(r'^(' + TITLES + r'\s+)+', '', name).split()]
    parts = [p for p in parts if p]
    if len(parts) < 2:
        return False
    first, last = parts[0], parts[-1]
    return last in local and (first in local or first[0] in local.split('.')[0][:1] or local.startswith(first[0]))


GENERIC_LOCALS = ('info', 'kontakt', 'contact', 'office', 'mail', 'hello', 'hallo', 'post', 'zentrale', 'buero', 'büro', 'sekretariat')
HR_LOCALS = ('jobs', 'karriere', 'career', 'careers', 'bewerbung', 'bewerbungen', 'recruiting', 'hr', 'personal')


def classify_email(email):
    local = email.split('@')[0].lower()
    if local in GENERIC_LOCALS:
        return 'generic'
    if local in HR_LOCALS:
        return 'hr'
    if local.startswith(('noreply', 'no-reply', 'datenschutz', 'privacy', 'abuse', 'webmaster', 'support', 'presse', 'press', 'rechnung', 'billing')):
        return 'ignore'
    return 'person'


SUMMARY_PROMPT = (
    'You research a company for a B2B sales team. Use ONLY the text in "pages" and "job" below. Do not use outside knowledge and do not guess. '
    'Write all values in English. Return one JSON object with keys: '
    '"summary" (2-3 sentences: what the company does), "offering" (products and services, short), "projects" (current projects or initiatives '
    'visible in the text, else empty string), "needs" (what technical help the company probably needs, based on the job posting), '
    '"tech_stack" (list of technologies explicitly mentioned), "decision_makers" (list of {"name","role"} only if the name appears literally in the text). '
    'Use empty strings or empty lists when the text does not say.')


def research_company(company, job):
    """Fills Company and Contact rows. Never raises for ordinary failures: it records research_error instead."""
    company.research_status, company.research_error = 'running', ''
    company.save(update_fields=['research_status', 'research_error'])
    pages, texts, emails_seen = [], [], {}
    try:
        site, how = find_website(company, job)
        if site:
            company.website = site
        else:
            company.research_error = 'No website found automatically.'
        fetched = []
        if site:
            try:
                final, html = netutil.safe_get(site)
                home = netutil.parse_html(html, final)
                fetched.append((final, 'Homepage', home))
                for url, label in pick_pages(final, home.links):
                    if not netutil.robots_allows(url):
                        continue
                    try:
                        u, h = netutil.safe_get(url)
                        fetched.append((u, label, netutil.parse_html(h, u)))
                    except netutil.UnsafeURL:
                        continue
            except netutil.UnsafeURL as e:
                company.research_error = f'Website could not be read ({e}).'
            except Exception as e:  # a broken site must not stop the pipeline
                company.research_error = f'Website could not be read ({type(e).__name__}).'
        site_host = netutil.registered_domain(urlsplit(company.website).hostname) if company.website else ''
        for url, label, page in fetched:
            pages.append(url)
            texts.append({'url': url, 'type': label, 'text': page.text[:4500]})
            for e in set(page.emails) | set(netutil.find_emails(page.text)):
                emails_seen.setdefault(e, (url, label))
        company.source_urls = pages
        company.research_quality = 'website' if fetched else 'posting_only'
        impressum_text = '\n'.join(t['text'] for t in texts if t['type'] in ('Impressum', 'Contact page', 'Team page', 'About page'))

        people = extract_people(impressum_text)
        # AI summary grounded on fetched text and the posting
        ai_people = []
        data = {}
        if llm.ready():
            try:
                data = llm.complete_json(SUMMARY_PROMPT, {'company': company.name, 'job': {'title': job.title, 'location': job.location, 'description': job.description[:5000]},
                                                          'pages': texts})
            except llm.LLMError as e:
                company.research_error = (company.research_error + ' AI summary failed: ' + str(e))[:500].strip()
        else:
            company.research_error = (company.research_error + ' AI is not configured, summary skipped.').strip()
        company.summary = str(data.get('summary') or '')[:1500]
        company.offering = str(data.get('offering') or '')[:1500]
        company.projects = str(data.get('projects') or '')[:1500]
        company.needs = str(data.get('needs') or '')[:1000]
        tech = [str(t)[:40] for t in (data.get('tech_stack') or []) if isinstance(t, str)]
        company.tech_stack = list(dict.fromkeys(tech + detect_tech(job.description, ' '.join(t['text'] for t in texts))))[:25]
        blob = fold(impressum_text)
        for p in (data.get('decision_makers') or []):
            if isinstance(p, dict) and p.get('name') and fold(p['name']) in blob and p['name'] not in [x[0] for x in people]:
                people.append((str(p['name'])[:150], str(p.get('role') or '')[:150]))

        company.contacts.all().delete()
        phones = extract_phones(impressum_text)
        used_emails = set()
        # 1. contact given inside the job posting
        if job.contact_email and classify_email(job.contact_email) != 'ignore':
            Contact.objects.create(company=company, name=job.contact_name, role='Contact in job posting', email=job.contact_email,
                                   kind='person' if classify_email(job.contact_email) == 'person' else 'generic', source_url=job.url,
                                   source_label=job.contact_source or 'Job posting')
            used_emails.add(job.contact_email)
        # 2. people with matching personal address, otherwise name only
        for name, role in people:
            match = next((e for e in emails_seen if e not in used_emails and person_email_match(e, name)), '')
            url, label = emails_seen.get(match, (pages[0] if pages else '', 'Impressum'))
            Contact.objects.create(company=company, name=name, role=role, email=match, kind='person', source_url=url, source_label=label,
                                   phone=phones[0] if phones else '')
            if match:
                used_emails.add(match)
        # 3. remaining addresses found on the website of the company itself
        for e, (url, label) in emails_seen.items():
            if e in used_emails or (site_host and not e.split('@')[1].endswith(site_host)):
                continue
            kind = classify_email(e)
            if kind == 'ignore':
                continue
            Contact.objects.create(company=company, email=e, kind='person' if kind == 'person' else 'generic', source_url=url, source_label=label,
                                   role={'hr': 'HR / applications', 'generic': 'General contact'}.get(kind, ''))
            used_emails.add(e)
        company.research_status = 'done'
        company.researched_at = timezone.now()
    except Exception as e:  # last resort so the job shows a clear failure instead of a stuck state
        company.research_status = 'failed'
        company.research_error = f'Research failed ({type(e).__name__}).'
    company.save()
    return company


def choose_recipient(company, job):
    """Best contact for the email: returns (contact_or_None, to_email, to_name, warnings). Only verified addresses are used."""
    warnings = []
    contacts = list(company.contacts.all())
    posting = [c for c in contacts if c.source_label.startswith('Job posting') and c.email]
    persons = [c for c in contacts if c.kind == 'person' and c.email and not c.source_label.startswith('Job posting')]
    hr_or_generic = [c for c in contacts if c.email and c.kind == 'generic']
    if posting:
        c = posting[0]
        return c, c.email, c.name, warnings
    if persons:
        c = persons[0]
        return c, c.email, c.name, warnings
    named = [c for c in contacts if c.name and not c.email]
    if hr_or_generic:
        c = hr_or_generic[0]
        warnings.append('Only a general company address was found. Check that it is the right place before sending.')
        return c, c.email, '', warnings
    warnings.append('No verified email address was found. Add the address by hand before sending.')
    return (named[0] if named else None), '', named[0].name if named else '', warnings
