"""Pure helpers: title matching for focus areas, country detection, staffing agency detection, de-duplication keys."""
import hashlib
import re
import unicodedata

ROLE_WORDS = ('entwickl', 'develop', 'engineer', 'programmier', 'ingenieur', 'architekt', 'architect', 'devops', 'sre', 'softwaretechnik',
              'informatiker', 'coder', 'swe', 'design', 'tester', 'consultant', 'berater', 'scientist')
LEGAL_SUFFIX = re.compile(r'\b(gmbh\s*&\s*co\.?\s*kg|gmbh|mbh|ag|se|kg|ug(?:\s*\(haftungsbeschränkt\))?|e\.?\s?k\.?|e\.?\s?v\.?|ohg|gbr|inc\.?|ltd\.?|llc|sarl|sàrl|s\.a\.|b\.v\.|bv|co\.?|kgaa|partg)\b', re.I)
AGENCY_WORDS = ('personaldienst', 'zeitarbeit', 'personalvermittlung', 'personalberatung', 'personalleasing', 'arbeitnehmerüberlassung', 'recruit',
                'staffing', 'headhunt', 'talent', 'randstad', 'adecco', 'manpower', 'hays', 'gulp', 'amadeus fire', 'akkodis', 'brunel',
                'modis', 'avantgarde experts', 'ratbacher', 'computer futures', 'michael page', 'robert half', 'tempton', 'persona service',
                'orizon', 'dis ag', 'proficiency', 'freelancermap', 'solcom', 'projektwerk', 'interim', 'executive search', 'jobvector',
                'it-personal', 'it personal', 'personal gmbh', 'personal ag', 'konzept personal', 'hr consulting', 'jobs gmbh')
CH_PLACES = ('schweiz', 'switzerland', 'suisse', 'svizzera', 'zürich', 'zurich', 'bern', 'basel', 'genf', 'geneva', 'lausanne', 'luzern', 'lucerne',
             'winterthur', 'st. gallen', 'st gallen', 'zug', 'lugano', 'baar', 'aarau', 'chur', 'thun', 'biel', 'fribourg', 'schaffhausen')
AT_PLACES = ('österreich', 'austria', 'wien', 'vienna', 'graz', 'linz', 'salzburg', 'innsbruck', 'klagenfurt', 'villach', 'wels', 'dornbirn',
             'bregenz', 'st. pölten', 'eisenstadt', 'krems')


def fold(s):
    return unicodedata.normalize('NFKC', str(s or '')).lower()


def squash(s):
    """Lower case without spaces or punctuation, so 'Full-Stack', 'Full Stack' and 'Fullstack' compare equal."""
    return re.sub(r'[^0-9a-zäöüß#+.]+', '', fold(s)).replace('.', '') if s else ''


def title_matches(title, keywords, excludes=()):
    t = squash(title)
    if not t:
        return False
    if any(squash(x) and squash(x) in t for x in excludes):
        return False
    for kw in keywords:
        k = squash(kw)
        if k and k in t:
            if any(w in t for w in ROLE_WORDS) or any(w in k for w in ROLE_WORDS):
                return True
    return False


def detect_country(location, default=''):
    loc = fold(location)
    if re.search(r'\b(ch|switzerland|schweiz)\b', loc) or any(re.search(r'\b' + re.escape(p) + r'\b', loc) for p in CH_PLACES):
        return 'CH'
    if re.search(r'\b(at|austria|österreich)\b', loc) or any(re.search(r'\b' + re.escape(p) + r'\b', loc) for p in AT_PLACES):
        return 'AT'
    return default


def is_agency(company):
    c = fold(company)
    return any(w in c for w in AGENCY_WORDS)


def company_key(name):
    n = fold(name)
    n = LEGAL_SUFFIX.sub(' ', n)
    n = re.sub(r'[^0-9a-zäöüß]+', ' ', n)
    return ' '.join(n.split())[:240]


def company_token(name):
    """First significant word of a company name (used to check that a website belongs to the company)."""
    for w in company_key(name).split():
        if len(w) >= 3:
            return w
    return company_key(name)


def dedupe_key(company, title, location):
    city = re.sub(r'\d+', '', fold(location)).split(',')[0].strip() if location else ''
    raw = '|'.join([company_key(company), squash(re.sub(r'\(.*?\)', '', title)), squash(city)])
    return hashlib.sha1(raw.encode('utf-8')).hexdigest()


TECH_TERMS = [
    ('Python', r'\bpython\b'), ('Django', r'\bdjango\b'), ('Flask', r'\bflask\b'), ('FastAPI', r'\bfastapi\b'), ('Java', r'\bjava\b(?!\s*script)'),
    ('Spring', r'\bspring(?:\s*boot)?\b'), ('Kotlin', r'\bkotlin\b'), ('Scala', r'\bscala\b'), ('Go', r'\bgolang\b|\bgo\s*\(golang\)'), ('Rust', r'\brust\b'),
    ('PHP', r'\bphp\b'), ('Laravel', r'\blaravel\b'), ('Symfony', r'\bsymfony\b'), ('.NET', r'\.net\b|\bdotnet\b|\basp\.net\b'), ('C#', r'\bc#'),
    ('C++', r'\bc\+\+'), ('Ruby', r'\bruby\b|\brails\b'), ('Node.js', r'\bnode\.?js\b'), ('NestJS', r'\bnestjs\b'), ('Express', r'\bexpress(?:\.js)?\b'),
    ('TypeScript', r'\btypescript\b'), ('JavaScript', r'\bjavascript\b'), ('React', r'\breact(?:\.js|js)?\b'), ('Next.js', r'\bnext\.?js\b'),
    ('Angular', r'\bangular(?:js)?\b'), ('Vue', r'\bvue(?:\.js|js)?\b'), ('Svelte', r'\bsvelte\b'), ('HTML/CSS', r'\bhtml5?\b|\bcss3?\b|\bsass\b|\btailwind\b'),
    ('Flutter', r'\bflutter\b'), ('React Native', r'\breact\s*native\b'), ('Swift', r'\bswift(?:ui)?\b'), ('GraphQL', r'\bgraphql\b'),
    ('REST', r'\brest(?:ful)?\b'), ('PostgreSQL', r'\bpostgres(?:ql)?\b'), ('MySQL', r'\bmysql\b|\bmariadb\b'), ('MongoDB', r'\bmongodb\b'),
    ('Redis', r'\bredis\b'), ('Elasticsearch', r'\belastic\s?search\b|\bopensearch\b'), ('Kafka', r'\bkafka\b'), ('RabbitMQ', r'\brabbitmq\b'),
    ('AWS', r'\baws\b|\bamazon web services\b'), ('Azure', r'\bazure\b'), ('GCP', r'\bgcp\b|\bgoogle cloud\b'), ('Docker', r'\bdocker\b'),
    ('Kubernetes', r'\bkubernetes\b|\bk8s\b'), ('Terraform', r'\bterraform\b'), ('Ansible', r'\bansible\b'), ('Linux', r'\blinux\b'),
    ('CI/CD', r'\bci\s*/\s*cd\b|\bjenkins\b|\bgitlab\s*ci\b|\bgithub actions\b|\bargo\s?cd\b'), ('Git', r'\bgit\b'), ('Microservices', r'\bmicroservice'),
    ('Prometheus/Grafana', r'\bprometheus\b|\bgrafana\b'), ('SAP', r'\bsap\b'), ('Salesforce', r'\bsalesforce\b'), ('Shopware', r'\bshopware\b'),
    ('TYPO3', r'\btypo3\b'), ('WordPress', r'\bwordpress\b'), ('Machine Learning', r'\bmachine learning\b|\bmaschinelles lernen\b'),
]


def detect_tech(*texts):
    blob = fold(' \n '.join(t for t in texts if t))
    return [name for name, rx in TECH_TERMS if re.search(rx, blob)]


# --- language of a posting ---------------------------------------------------------------------------------------
LANGUAGES = {'de': 'German', 'en': 'English', 'fr': 'French', 'it': 'Italian'}
_STOP = {
    'de': 'der die das und ist nicht mit für wir sie ein eine einen einer zu von auf im den dem des als auch oder bei sich werden wird sind haben aus nach über '
          'unser unsere ihre ihr deine dein du ich es zur zum um durch bis noch mehr können unserem unseren suchen suchst gesucht aufgaben profil bieten'.split(),
    'en': 'the and of to in is are for with you we our your will be have has as on at an or by from this that their they it not can about who what role team '
          'experience work looking join responsibilities requirements'.split(),
    'fr': 'le la les des du de et un une est sont pour avec vous nous notre votre dans sur par au aux ce cette qui que ou plus être avoir nos vos poste équipe '
          'recherchons expérience profil mission'.split(),
    'it': 'il lo la le gli dei del della delle e un una è sono per con voi noi nostro vostro nel nella su da che più essere avere nostra ricerchiamo esperienza '
          'ruolo squadra profilo'.split(),
}
_STOP = {k: set(v) for k, v in _STOP.items()}


def detect_language(*texts):
    """Best guess of the language of a posting from common function words: 'de', 'en', 'fr', 'it' or '' when unsure."""
    blob = ' '.join(t for t in texts if t)[:6000].lower()
    words = re.findall(r"[a-zàâäçéèêëîïôöùûüßì']+", blob)
    if len(words) < 8:
        return ''
    scores = {k: sum(1 for w in words if w in sw) for k, sw in _STOP.items()}
    best = max(scores, key=scores.get)
    rest = sorted(scores.values())[-2]
    if scores[best] < 3 or scores[best] < rest * 1.3:
        return ''
    return best
