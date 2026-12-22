"""Lead generation: job postings found through free public sources, company research and outreach email drafts (in the language of the posting).

Everything here is shared by all signed-in users (one workspace). Emails are never sent by the app: they are drafts
that a person reviews, approves, copies or opens in their own mail program.
"""
from django.conf import settings
from django.db import models
from django.utils import timezone

COUNTRIES = [('DE', 'Germany'), ('AT', 'Austria'), ('CH', 'Switzerland')]
JOB_STATUSES = ['New', 'Researched', 'Drafted', 'Contacted', 'Skipped']
EMAIL_STATUSES = ['Draft', 'Approved', 'Sent', 'Discarded']

SOURCE_LABELS = {
    'bundesagentur': 'Bundesagentur für Arbeit (Jobsuche API)',
    'arbeitnow': 'Arbeitnow (public job board API)',
    'eures': 'EURES (EU job mobility portal)',
    'websearch': 'Web search (AI, Google Jobs / Indeed / StepStone / career pages)',
}


class LeadSettings(models.Model):
    """Single row (pk=1): who we are, what we offer, and how automatic the pipeline is."""
    sender_name = models.CharField(max_length=120, blank=True)
    sender_role = models.CharField(max_length=120, blank=True)
    company_name = models.CharField(max_length=150, blank=True)
    company_website = models.CharField(max_length=300, blank=True)
    phone = models.CharField(max_length=60, blank=True)
    calendar_url = models.CharField(max_length=300, blank=True)
    offer = models.TextField(default=(
        'We provide dedicated external developers (Full Stack, Backend, Frontend, DevOps) who work as a permanent '
        'extension of the client\'s team. Instead of a long and expensive search for a full-time employee, the client '
        'gets a skilled developer who can start within days, with flexible monthly terms and no recruiting effort.'))
    proof_points = models.TextField(blank=True, help_text='Optional real facts about us. Only these may be used as references in emails.')
    auto_search = models.BooleanField(default=False)   # the Start / Stop button of the automatic search
    scheduler_seen = models.DateTimeField(null=True, blank=True)   # heartbeat of run_scheduler
    search_interval_hours = models.PositiveIntegerField(default=24)
    search_days = models.PositiveIntegerField(default=14)
    use_web_search = models.BooleanField(default=True)
    auto_process = models.BooleanField(default=True)   # research the company and write the draft for new jobs found by auto search
    max_open_drafts = models.PositiveIntegerField(default=15)   # drafts waiting for review at the same time; the rest wait in a list
    last_auto_run = models.DateTimeField(null=True, blank=True)

    @classmethod
    def get(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    @property
    def ready_for_email(self):
        return bool(self.sender_name.strip() and self.company_name.strip())


class FocusArea(models.Model):
    name = models.CharField(max_length=100, unique=True)
    keywords = models.TextField(help_text='Comma or line separated job title keywords')
    exclude = models.TextField(blank=True, help_text='Titles containing any of these are ignored')
    countries = models.CharField(max_length=20, default='DE,AT,CH')
    enabled = models.BooleanField(default=True)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']

    @staticmethod
    def split(text):
        parts = [p.strip() for chunk in str(text or '').replace('\n', ',').split(',') for p in [chunk]]
        return list(dict.fromkeys(p for p in parts if p))

    @property
    def keyword_list(self):
        return self.split(self.keywords)

    @property
    def exclude_list(self):
        return self.split(self.exclude)

    @property
    def country_list(self):
        return [c for c in self.countries.split(',') if c in dict(COUNTRIES)]


class Company(models.Model):
    name = models.CharField(max_length=250)
    key = models.CharField(max_length=250, unique=True)       # normalized name used to merge postings of one employer
    website = models.CharField(max_length=300, blank=True)
    summary = models.TextField(blank=True)
    offering = models.TextField(blank=True)                   # products and services
    projects = models.TextField(blank=True)                   # what they are currently working on
    needs = models.TextField(blank=True)                      # what kind of technical help they probably need
    tech_stack = models.JSONField(default=list)
    source_urls = models.JSONField(default=list)              # pages the research is based on
    research_status = models.CharField(max_length=10, default='pending')   # pending | running | done | failed
    research_quality = models.CharField(max_length=20, blank=True)         # website | posting_only
    research_error = models.CharField(max_length=500, blank=True)
    researched_at = models.DateTimeField(null=True, blank=True)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']


class Contact(models.Model):
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name='contacts')
    name = models.CharField(max_length=150, blank=True)
    role = models.CharField(max_length=150, blank=True)
    email = models.CharField(max_length=254, blank=True)
    phone = models.CharField(max_length=60, blank=True)
    kind = models.CharField(max_length=10, default='person')   # person | generic
    source_url = models.CharField(max_length=500, blank=True)
    source_label = models.CharField(max_length=80, blank=True)  # Impressum, Kontakt page, Job posting ...
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['id']


class JobPosting(models.Model):
    company = models.ForeignKey(Company, null=True, blank=True, on_delete=models.SET_NULL, related_name='jobs')
    focus_area = models.ForeignKey(FocusArea, null=True, blank=True, on_delete=models.SET_NULL, related_name='jobs')
    source = models.CharField(max_length=20)
    source_id = models.CharField(max_length=200)
    dedupe_key = models.CharField(max_length=64, unique=True)
    company_name = models.CharField(max_length=250)
    title = models.CharField(max_length=300)
    description = models.TextField(blank=True)
    url = models.CharField(max_length=800, blank=True)
    location = models.CharField(max_length=250, blank=True)
    country = models.CharField(max_length=2, blank=True)
    posted_at = models.DateTimeField(null=True, blank=True)
    found_at = models.DateTimeField(default=timezone.now)
    company_website = models.CharField(max_length=300, blank=True)   # only if the source itself gave one
    contact_email = models.CharField(max_length=254, blank=True)     # contact given inside the posting
    contact_name = models.CharField(max_length=150, blank=True)
    contact_source = models.CharField(max_length=40, blank=True)       # '' (posting text) | 'Job posting image'
    image_urls = models.JSONField(default=list)                         # images found in the posting (may contain contact details)
    image_text = models.TextField(blank=True)                           # text read from those images by the AI
    status = models.CharField(max_length=12, default='New')
    status_note = models.CharField(max_length=200, blank=True)
    pipeline = models.CharField(max_length=8, default='idle')        # idle | queued | running | failed
    pipeline_error = models.CharField(max_length=500, blank=True)
    pipeline_updated = models.DateTimeField(null=True, blank=True)
    language = models.CharField(max_length=5, blank=True)              # language of the posting (de, en, fr, it); the email uses it
    skip_reason = models.CharField(max_length=300, blank=True)         # why no draft was written automatically (waiting list, same company ...)

    class Meta:
        ordering = ['-found_at', '-id']
        unique_together = [('source', 'source_id')]


class OutreachEmail(models.Model):
    job = models.ForeignKey(JobPosting, on_delete=models.CASCADE, related_name='emails')
    company = models.ForeignKey(Company, null=True, on_delete=models.SET_NULL, related_name='emails')
    contact = models.ForeignKey(Contact, null=True, blank=True, on_delete=models.SET_NULL, related_name='emails')
    to_email = models.CharField(max_length=254, blank=True)
    to_name = models.CharField(max_length=150, blank=True)
    subject = models.CharField(max_length=200)
    body = models.TextField()
    status = models.CharField(max_length=10, default='Draft')
    source = models.CharField(max_length=20, blank=True)
    source_label = models.CharField(max_length=120, blank=True)
    model_info = models.CharField(max_length=120, blank=True)
    language = models.CharField(max_length=5, blank=True)
    mailbox_address = models.CharField(max_length=254, blank=True)   # the mailbox the copy went to: users with the same address share this state
    mailbox_saved_at = models.DateTimeField(null=True, blank=True)   # when a copy was put into the mailbox Drafts folder
    warnings = models.JSONField(default=list)
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created', '-id']


class SearchRun(models.Model):
    started = models.DateTimeField(default=timezone.now)
    finished = models.DateTimeField(null=True, blank=True)
    trigger = models.CharField(max_length=10, default='manual')   # manual | auto
    status = models.CharField(max_length=10, default='running')   # running | done | failed
    stats = models.JSONField(default=dict)                         # per source: found, new, error
    error = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ['-started', '-id']


class MailboxAccount(models.Model):
    """The mailbox one user connected (one row per user, never shared). The password is stored encrypted and never sent to the browser."""
    user = models.OneToOneField(settings.AUTH_USER_MODEL, null=True, on_delete=models.CASCADE, related_name='lead_mailbox')
    address = models.CharField(max_length=254, blank=True)
    password_enc = models.TextField(blank=True)
    host = models.CharField(max_length=120, blank=True)
    connected_at = models.DateTimeField(null=True, blank=True)

    @classmethod
    def get(cls, user):
        obj, _ = cls.objects.get_or_create(user=user)
        return obj
