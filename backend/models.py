import uuid
from django.conf import settings
from django.db import models

ACCOUNT_TYPES = [('personal', 'Personal profile'), ('company', 'Company page')]


class Project(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    payload = models.JSONField(default=dict)
    created = models.DateTimeField(auto_now_add=True)
    # Null owner = shared workspace project (the seeded FahrQube/Jurbyte/LunarisFlow projects and
    # anything created before ownership existed). New projects are owned by their creator.
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.CASCADE, related_name='content_projects')
    account_type = models.CharField(max_length=10, choices=ACCOUNT_TYPES, default='company')


class Draft(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name='drafts')
    payload = models.JSONField(default=dict)
    created = models.DateTimeField(auto_now_add=True)


class PageConnection(models.Model):
    """The LinkedIn publishing destination of one project: a company page or a personal profile.

    Tokens are Fernet-encrypted (poster.services.encryption) and never returned by the API.
    """
    project = models.ForeignKey(Project, on_delete=models.CASCADE)
    # Who connected it. On a shared project (no owner) every user has their own connection; nobody sees another user's.
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.CASCADE, related_name='page_connections')
    name = models.CharField(max_length=150)
    organization_id = models.CharField(max_length=20, blank=True)
    url = models.CharField(max_length=500, blank=True)
    token = models.TextField()
    verified = models.BooleanField(default=False)
    revision = models.CharField(max_length=36)
    account_type = models.CharField(max_length=10, choices=ACCOUNT_TYPES, default='company')
    auth_method = models.CharField(max_length=10, default='manual')  # manual | oauth
    member_id = models.CharField(max_length=100, blank=True)
    picture_url = models.CharField(max_length=1000, blank=True)
    refresh_token = models.TextField(blank=True)
    token_expires_at = models.DateTimeField(null=True, blank=True)
    scopes = models.CharField(max_length=500, blank=True)  # granted scopes, space separated; empty = unknown
    connected_at = models.DateTimeField(null=True, blank=True)
    last_verified_at = models.DateTimeField(null=True, blank=True)
    last_publish_status = models.CharField(max_length=300, blank=True)
    last_publish_at = models.DateTimeField(null=True, blank=True)
    # The LinkedIn Developer App used by THIS connection, entered in the frontend. Secret is Fernet-encrypted.
    client_id = models.CharField(max_length=100, blank=True)
    client_secret = models.TextField(blank=True)

    @property
    def author_urn(self):
        if self.account_type == 'personal':
            return 'urn:li:person:' + self.member_id if self.member_id else ''
        return 'urn:li:organization:' + self.organization_id if self.organization_id else ''
