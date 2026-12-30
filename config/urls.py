from django.urls import re_path
from django.conf import settings
from backend import views
urlpatterns = [
    re_path(r'^api/projects/?$', views.projects),
    re_path(r'^api/projects/(?P<id>[^/]+)/?$', views.project),
    re_path(r'^api/projects/(?P<id>[^/]+)/generate/?$', views.generate),
    re_path(r'^api/projects/(?P<id>[^/]+)/assets/?$', views.assets),
    re_path(r'^api/projects/(?P<id>[^/]+)/assets/(?P<aid>[0-9a-fA-F-]{36})/file$', views.asset_file),
    re_path(r'^api/projects/(?P<id>[^/]+)/assets/(?P<aid>[0-9a-fA-F-]{36})/?$', views.asset),
    re_path(r'^api/drafts/?$', views.drafts),
    re_path(r'^api/drafts/(?P<id>[^/]+)/?$', views.draft),
    re_path(r'^api/drafts/(?P<id>[^/]+)/image/?$', views.image),
    re_path(r'^api/drafts/(?P<id>[^/]+)/transition/?$', views.transition),
    re_path(r'^api/drafts/(?P<id>[^/]+)/resolve/?$', views.resolve),
    re_path(r'^api/drafts/(?P<id>[^/]+)/regenerate/?$', views.regenerate),
    re_path(r'^api/ai/config/?$', views.ai_config),
    # Generated images: authenticated and per-project, independent of DEBUG (replaces static() media serving).
    re_path(r'^images/(?P<id>[0-9a-fA-F-]{36})\.png$', views.image_file),
]
from backend import linkedin as li, pages, cadence
urlpatterns += [
    re_path(r'^api/session/?$',li.session), re_path(r'^api/login/?$',li.sign_in), re_path(r'^api/register/?$',li.register), re_path(r'^api/logout/?$',li.sign_out),
    re_path(r'^api/projects/(?P<id>[^/]+)/page/?$',pages.connection),
    re_path(r'^api/projects/(?P<id>[^/]+)/cadence/?$',cadence.configure),
    re_path(r'^api/drafts/(?P<id>[^/]+)/publish/?$',pages.publish),
]
from backend import oauth
urlpatterns += [
    re_path(r'^api/linkedin/oauth/config/?$',oauth.config),
    re_path(r'^api/linkedin/oauth/start/?$',oauth.start),
    re_path(r'^api/linkedin/callback/?$',oauth.callback),
    re_path(r'^api/linkedin/organizations/?$',oauth.organizations),
    re_path(r'^api/linkedin/manual/?$',oauth.manual),
]
from leads.urls import urlpatterns as lead_urls
urlpatterns += lead_urls
