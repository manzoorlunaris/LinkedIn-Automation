"""Safe outbound HTTP and HTML helpers for company research.

Company websites come from job postings or AI output, so they are untrusted. Requests only go to public
http(s) hosts, redirects are re-checked, and responses are size limited.
"""
import ipaddress
import os
import re
import socket
from html import unescape
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import requests

USER_AGENT = os.getenv('LEADS_USER_AGENT', '').strip() or 'ContentOS-LeadResearch/1.0 (business research)'
MAX_BYTES = 1_500_000
FREE_MAIL = {'gmail.com', 'googlemail.com', 'gmx.de', 'gmx.net', 'gmx.at', 'gmx.ch', 'web.de', 'outlook.com', 'hotmail.com', 'hotmail.de',
             'yahoo.com', 'yahoo.de', 'icloud.com', 'me.com', 't-online.de', 'freenet.de', 'live.com', 'live.de', 'aol.com', 'proton.me',
             'protonmail.com', 'bluewin.ch', 'a1.net', 'chello.at', 'aon.at'}
# Domains that are never an employer's own website.
NOT_EMPLOYER_DOMAINS = {'arbeitsagentur.de', 'stepstone.de', 'stepstone.at', 'indeed.com', 'linkedin.com', 'xing.com', 'kununu.com', 'glassdoor.com',
                        'monster.de', 'jobware.de', 'meinestadt.de', 'join.com', 'jobs.ch', 'jobscout24.ch', 'karriere.at', 'ams.at', 'arbeit.swiss',
                        'europa.eu', 'arbeitnow.com', 'facebook.com', 'instagram.com', 'twitter.com', 'x.com', 'youtube.com', 'wikipedia.org',
                        'northdata.de', 'firmenwissen.de', 'handelsregister.de', 'google.com', 'bing.com', 'greenhouse.io', 'lever.co',
                        'personio.de', 'personio.com', 'recruitee.com', 'workable.com', 'smartrecruiters.com', 'softgarden.io', 'teamtailor.com',
                        'jobvite.com', 'successfactors.com', 'myworkdayjobs.com', 'bamboohr.com', 'ashbyhq.com', 'rexx-systems.com', 'onlyfy.jobs'}


class UnsafeURL(ValueError):
    pass


def registered_domain(host):
    host = (host or '').lower().strip('.')
    if host.startswith('www.'):
        host = host[4:]
    return host


def is_blocked_employer_domain(host):
    host = registered_domain(host)
    return any(host == d or host.endswith('.' + d) for d in NOT_EMPLOYER_DOMAINS | FREE_MAIL)


def check_public_url(url):
    """Raise UnsafeURL unless url is http(s) on a public address (blocks localhost, private and link-local ranges)."""
    parts = urlsplit(str(url or '').strip())
    if parts.scheme not in ('http', 'https') or not parts.hostname:
        raise UnsafeURL('Only http and https URLs are allowed.')
    if parts.port not in (None, 80, 443):
        raise UnsafeURL('Unusual port.')
    try:
        infos = socket.getaddrinfo(parts.hostname, parts.port or (443 if parts.scheme == 'https' else 80), type=socket.SOCK_STREAM)
    except OSError:
        raise UnsafeURL('Host does not resolve.')
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split('%')[0])
        if not ip.is_global:
            raise UnsafeURL('Address is not public.')
    return parts


def safe_get(url, timeout=12, max_redirects=3):
    """GET an HTML page. Returns (final_url, text). Redirects are followed manually and re-validated."""
    current = str(url).strip()
    for _ in range(max_redirects + 1):
        check_public_url(current)
        r = requests.get(current, headers={'User-Agent': USER_AGENT, 'Accept': 'text/html,application/xhtml+xml'}, timeout=timeout,
                         allow_redirects=False, stream=True)
        try:
            if r.is_redirect or r.status_code in (301, 302, 303, 307, 308):
                current = urljoin(current, r.headers.get('Location', ''))
                continue
            if r.status_code >= 400:
                raise UnsafeURL(f'HTTP {r.status_code}')
            ctype = r.headers.get('Content-Type', '')
            if ctype and 'html' not in ctype and 'xml' not in ctype and 'text' not in ctype:
                raise UnsafeURL('Not a web page.')
            raw = b''
            for chunk in r.iter_content(65536):
                raw += chunk
                if len(raw) > MAX_BYTES:
                    break
            return current, raw[:MAX_BYTES].decode(r.encoding or 'utf-8', 'replace')
        finally:
            r.close()
    raise UnsafeURL('Too many redirects.')


_robots = {}


def robots_allows(url):
    """Courtesy check of robots.txt. If it cannot be read, the page is allowed."""
    parts = urlsplit(url)
    origin = f'{parts.scheme}://{parts.netloc}'
    if origin not in _robots:
        rp = RobotFileParser()
        try:
            _, text = safe_get(origin + '/robots.txt', timeout=6, max_redirects=2)
            rp.parse(text.splitlines())
        except Exception:
            rp = None
        _robots[origin] = rp
    rp = _robots[origin]
    return True if rp is None else rp.can_fetch(USER_AGENT, url)


EMAIL_RE = re.compile(r'[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}')
PHONE_RE = re.compile(r'(?:\+|00)\d{2}[\d\s/().\-]{6,18}\d|\b0\d{2,5}[\s/\-]?\d{3,9}(?:[\s\-]?\d{1,5})?\b')


def deobfuscate(text):
    text = re.sub(r'\s*[\[(]\s*(?:at|AT)\s*[\])]\s*', '@', text)
    text = re.sub(r'\s*[\[(]\s*(?:dot|DOT|punkt)\s*[\])]\s*', '.', text)
    return text.replace('&#64;', '@')


def find_emails(text):
    found = []
    for m in EMAIL_RE.findall(deobfuscate(text or '')):
        e = m.strip('.,;:').lower()
        if e not in found and not e.endswith(('.png', '.jpg', '.jpeg', '.gif', '.svg', '.webp')) and 'example.' not in e and 'sentry' not in e:
            found.append(e)
    return found


class Page:
    def __init__(self):
        self.title = ''
        self.description = ''
        self.text = ''
        self.links = []     # (absolute url, link text)
        self.emails = []    # from mailto: links
        self.images = []    # absolute image URLs (with alt text), in page order


class _Parser(HTMLParser):
    SKIP = {'script', 'style', 'noscript', 'svg', 'template', 'iframe'}
    BLOCK = {'p', 'div', 'br', 'li', 'tr', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'section', 'article', 'footer', 'header', 'address', 'td', 'ul', 'ol'}

    def __init__(self, base):
        super().__init__(convert_charrefs=True)
        self.base, self.page, self.skip, self.parts, self.in_title = base, Page(), 0, [], False
        self.href, self.link_text = None, []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in self.SKIP:
            self.skip += 1
        elif tag == 'title':
            self.in_title = True
        elif tag == 'meta' and (a.get('name') or a.get('property') or '').lower() in ('description', 'og:description') and a.get('content'):
            self.page.description = self.page.description or unescape(a['content']).strip()
        elif tag == 'img':
            src = (a.get('src') or a.get('data-src') or '').strip()
            if src and not src.lower().startswith('data:'):
                self.page.images.append((urljoin(self.base, src), a.get('alt', ''), a.get('width', ''), a.get('height', '')))
        elif tag == 'a' and a.get('href'):
            href = a['href'].strip()
            if href.lower().startswith('mailto:'):
                self.page.emails += find_emails(href[7:].split('?')[0])
            elif not href.lower().startswith(('javascript:', 'tel:', '#', 'data:')):
                self.href, self.link_text = urljoin(self.base, href), []
        if tag in self.BLOCK:
            self.parts.append('\n')

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        elif tag == 'title':
            self.in_title = False
        elif tag == 'a' and self.href:
            self.page.links.append((self.href, ' '.join(''.join(self.link_text).split())))
            self.href = None
        if tag in self.BLOCK:
            self.parts.append('\n')

    def handle_data(self, data):
        if self.skip:
            return
        if self.in_title:
            self.page.title += data
        else:
            self.parts.append(data)
            if self.href:
                self.link_text.append(data)


def parse_html(html, base_url=''):
    p = _Parser(base_url)
    try:
        p.feed(html or '')
        p.close()
    except Exception:
        pass
    page = p.page
    text = ''.join(p.parts)
    text = re.sub(r'[ \t\r\f\v\u00a0]+', ' ', text)
    text = re.sub(r'\n\s*\n+', '\n', text)
    page.text = '\n'.join(line.strip() for line in text.split('\n') if line.strip())
    page.title = ' '.join(page.title.split())
    page.emails = list(dict.fromkeys(page.emails))
    page.images = list(dict.fromkeys(page.images))
    return page


def html_to_text(html):
    return parse_html(html).text


SKIP_IMG = ('logo', 'icon', 'sprite', 'avatar', 'pixel', 'tracking', 'spacer', 'favicon', 'badge', 'flag')
IMG_TYPES = {'image/png': 'png', 'image/jpeg': 'jpg', 'image/webp': 'webp', 'image/gif': 'gif'}
MAX_IMAGE_BYTES = 4_000_000


def pick_images(images, limit=4):
    """Choose images of a posting that may carry contact text. Skips logos, icons, tracking pixels and SVG."""
    out = []
    for url, alt, w, h in images:
        low = url.lower().split('?')[0]
        if low.endswith(('.svg', '.ico')) or any(k in low for k in SKIP_IMG) or urlsplit(url).scheme not in ('http', 'https'):
            continue
        try:
            if (w and int(str(w).rstrip('px')) < 150) or (h and int(str(h).rstrip('px')) < 80):
                continue
        except ValueError:
            pass
        if url not in out:
            out.append(url)
    return out[:limit]


def safe_get_image(url, timeout=12, max_redirects=3):
    """Download one image safely. Returns (mime, bytes). Same SSRF protection as safe_get."""
    current = str(url).strip()
    for _ in range(max_redirects + 1):
        check_public_url(current)
        r = requests.get(current, headers={'User-Agent': USER_AGENT, 'Accept': 'image/*'}, timeout=timeout, allow_redirects=False, stream=True)
        try:
            if r.is_redirect or r.status_code in (301, 302, 303, 307, 308):
                current = urljoin(current, r.headers.get('Location', ''))
                continue
            if r.status_code >= 400:
                raise UnsafeURL(f'HTTP {r.status_code}')
            mime = r.headers.get('Content-Type', '').split(';')[0].strip().lower()
            if mime not in IMG_TYPES:
                raise UnsafeURL('Not a supported image.')
            raw = b''
            for chunk in r.iter_content(65536):
                raw += chunk
                if len(raw) > MAX_IMAGE_BYTES:
                    raise UnsafeURL('Image too large.')
            return mime, raw
        finally:
            r.close()
    raise UnsafeURL('Too many redirects.')
