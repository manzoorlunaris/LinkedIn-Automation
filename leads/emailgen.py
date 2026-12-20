"""Outreach email drafts in the language of the job posting (German, English, French or Italian). Drafts only: nothing is ever sent by the app."""
import re

from . import llm
from .matching import LANGUAGES, detect_language
from .models import LeadSettings

DASHES = '\u2014\u2013\u2012\u2015\u2212'
PLACEHOLDER_RX = re.compile(r'\[[^\]]{1,60}\]|\{[^}]{1,60}\}|<[^>]{1,60}>|\bXXX+\b|\blorem ipsum\b', re.I)
EMOJI_RX = re.compile('[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F]')
BANNED = ['Ich hoffe, diese E-Mail erreicht Sie gut', 'ich hoffe, es geht Ihnen gut', 'in der heutigen schnelllebigen', 'Fachkräftemangel', 'revolutionär',
          'game-changer', 'nahtlos', 'maßgeschneidert', 'ganzheitlich', 'Synergien', 'in der heutigen digitalen Welt', 'I hope this email finds you well',
          "in today's fast-paced", 'cutting-edge', 'seamless', 'j\'espère que ce message vous trouve bien']

LANG = {
    'de': dict(greet='Guten Tag', greet_named='Guten Tag {name},', closing='Freundliche Grüße', address='the formal "Sie" form', call='ein kurzes Gespräch von etwa 15 Minuten',
               booking='Termin', subject='Entwickler für {company}', rx=r'^(Guten Tag|Sehr geehrte|Hallo|Guten Morgen|Grüezi)',
               note='Never use Herr or Frau unless it is in the input.'),
    'en': dict(greet='Hello', greet_named='Hello {name},', closing='Best regards', address='a polite, professional but natural tone', call='a short call of about 15 minutes',
               booking='Book a call', subject='A developer for {company}', rx=r'^(Hello|Hi|Dear|Good (morning|afternoon))',
               note='Never use Mr or Ms unless it is in the input.'),
    'fr': dict(greet='Bonjour', greet_named='Bonjour {name},', closing='Cordialement', address='the formal "vous" form', call='un court échange d\'environ 15 minutes',
               booking='Rendez-vous', subject='Un développeur pour {company}', rx=r'^(Bonjour|Madame|Monsieur|Bonsoir)',
               note='Never use Monsieur or Madame unless it is in the input.'),
    'it': dict(greet='Buongiorno', greet_named='Buongiorno {name},', closing='Cordiali saluti', address='the formal "Lei" form', call='una breve telefonata di circa 15 minuti',
               booking='Appuntamento', subject='Uno sviluppatore per {company}', rx=r'^(Buongiorno|Gentile|Buonasera|Salve)',
               note='Never use Signor or Signora unless it is in the input.'),
}
CLOSINGS = ['Freundliche Grüße', 'Mit freundlichen Grüßen', 'Beste Grüße', 'Viele Grüße', 'Herzliche Grüße', 'Best regards', 'Kind regards', 'Regards', 'Sincerely',
            'Cordialement', 'Bien cordialement', 'Cordiali saluti', 'Distinti saluti']


def resolve_language(job):
    """Language of the posting. Unsure (very short text) falls back to German, the language of the three target countries."""
    return detect_language(job.title, job.description, job.image_text if job.image_text != '(no text found)' else '') or 'de'


def sanitize(text):
    """Remove long dashes, markdown, emoji and leftover placeholders. Hyphens inside words stay."""
    t = str(text or '').replace('\r\n', '\n')
    t = re.sub(r'\s*[' + DASHES + r']\s*', ', ', t)          # long dashes become a comma
    t = re.sub(r'(?<=\s)-(?=\s)', ',', t)                    # spaced hyphen used as a dash
    t = re.sub(r',\s*,', ',', t)
    t = re.sub(r',\s*([.!?])', r'\1', t)
    t = re.sub(r'(?m)^\s*[*\u2022]\s+', '', t)
    t = t.replace('**', '').replace('__', '').replace('`', '')
    t = re.sub(r'(?m)^#+\s*', '', t)
    t = EMOJI_RX.sub('', t)
    t = re.sub(r'[ \t]+\n', '\n', t)
    t = re.sub(r'\n{3,}', '\n\n', t)
    t = re.sub(r'[ \t]{2,}', ' ', t)
    return t.strip()


sanitize_german = sanitize     # old name, still used by tests


def problems(subject, body, settings, to_name='', lang='de'):
    """List of reasons an AI draft should be regenerated."""
    out = []
    full = subject + '\n' + body
    if any(ch in full for ch in DASHES):
        out.append('contains long dashes')
    if PLACEHOLDER_RX.search(full):
        out.append('contains a placeholder')
    if re.search(r'https?://|www\.', body):
        out.append('contains a URL')
    words = len(body.split())
    if words < 70 or words > 260:
        out.append(f'length {words} words')
    if not re.match(LANG[lang]['rx'], body.strip()):
        out.append(f'no {LANGUAGES[lang]} greeting')
    seen = detect_language(body)
    if seen and seen != lang:
        out.append(f'not written in {LANGUAGES[lang]}')
    return out


def instructions(settings, lang='de'):
    c, name = LANG[lang], LANGUAGES[lang]
    return (
        f'You write one first-contact B2B email in {name} for a small software service company. Return a JSON object with keys "subject" and "body". '
        f'Write the whole email, subject and signature words included, in {name} only.\n'
        f'Voice: a real person writing to another professional. Natural, direct, polite, concrete. Use {c["address"]}. No marketing language, '
        'no flattery, no exclamation marks, no emojis, no bullet lists, no markdown.\n'
        'Hard rules:\n'
        '- NEVER use long dashes or any dash as punctuation. Use commas, periods or new sentences. Hyphens inside compound words are fine.\n'
        '- Length of the body: 110 to 170 words, 3 short paragraphs, then a closing and the signature.\n'
        '- First sentence: refer to one concrete thing from the job posting or the company research (the role, the technology, a product). '
        'Use only facts from the input. Never invent facts, numbers, customers, projects or references about the recipient or about us.\n'
        '- Core message: the company is looking for a developer. We can provide a dedicated external developer who works as a permanent part of their team, '
        'can start quickly, and removes the effort and time of a full-time hire. Use our offer text from the input in your own words.\n'
        '- Facts about us may only come from "sender". If "proof_points" is empty, give no references or numbers about us.\n'
        '- Mention the open position naturally (title only, no link). Do not claim we saw them hiring anywhere else.\n'
        f'- End with one small ask: {c["call"]}. If "calendar_url" exists mention that it is in the signature, never write the URL in the text.\n'
        f'- Greeting: if "recipient_name" is given use "{c["greet_named"].format(name="First Last")}", otherwise "{c["greet"]},". {c["note"]}\n'
        f'- Signature: "{c["closing"]}" on its own line, then sender name, role (if any), company, phone (if any). Nothing else.\n'
        '- No placeholders in brackets. The subject is under 70 characters, specific, no clickbait, no "Re:".\n'
        '- Vary sentence length. Avoid stock phrases.')


def signature(settings, lang='de'):
    c = LANG[lang]
    lines = [c['closing'], settings.sender_name]
    if settings.sender_role:
        lines.append(settings.sender_role)
    lines.append(settings.company_name)
    if settings.phone:
        lines.append(settings.phone)
    if settings.company_website:
        lines.append(re.sub(r'^https?://', '', settings.company_website).rstrip('/'))
    if settings.calendar_url:
        lines.append(c['booking'] + ': ' + settings.calendar_url)
    return '\n'.join(lines)


def strip_signature(body):
    """The model writes a short signature; replace it with our exact one so no detail is ever invented."""
    m = re.search(r'(?im)^\s*(' + '|'.join(re.escape(x) for x in CLOSINGS) + r')\b.*', body, re.S)
    return body[:m.start()].rstrip() if m else body.rstrip()


def build_payload(job, company, to_name, settings):
    return {
        'recipient_name': to_name,
        'job': {'title': job.title, 'location': job.location, 'description': job.description[:3500]},
        'company': {'name': company.name, 'summary': company.summary, 'offering': company.offering, 'projects': company.projects,
                    'needs': company.needs, 'tech_stack': company.tech_stack},
        'sender': {'name': settings.sender_name, 'role': settings.sender_role, 'company': settings.company_name},
        'our_offer': settings.offer, 'proof_points': settings.proof_points, 'calendar_url': bool(settings.calendar_url),
    }


def generate_email(job, company, to_name='', lang=None):
    """Returns (subject, body, warnings). The language follows the posting unless given. Raises llm.LLMError when AI is unavailable or fails twice."""
    lang = lang if lang in LANG else resolve_language(job)
    settings = LeadSettings.get()
    payload = build_payload(job, company, to_name, settings)
    warnings, last = [], None
    for attempt in range(2):
        extra = '' if attempt == 0 else f'\nThe previous draft was rejected: {"; ".join(last)}. Fix this.'
        data = llm.complete_json(instructions(settings, lang) + extra, payload)
        subject = sanitize(' '.join(str(data.get('subject') or '').split()))[:150]
        body = strip_signature(sanitize(data.get('body') or ''))
        last = problems(subject, body, settings, to_name, lang)
        if subject and body and not last:
            break
    else:
        warnings.append('Quality check found issues: ' + '; '.join(last) + '. Please read carefully before using.')
    low = body.lower()
    if any(b.lower() in low for b in BANNED):
        warnings.append('Contains a stock phrase. Consider editing.')
    full = body + '\n\n' + signature(settings, lang)
    return subject or LANG[lang]['subject'].format(company=company.name), sanitize(full), warnings
