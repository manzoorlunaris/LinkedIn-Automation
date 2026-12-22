from django.urls import re_path

from . import views as v

urlpatterns = [
    re_path(r'^api/leads/overview/?$', v.overview),
    re_path(r'^api/leads/focus-areas/?$', v.focus_areas),
    re_path(r'^api/leads/focus-areas/(?P<id>\d+)/?$', v.focus_area),
    re_path(r'^api/leads/jobs/?$', v.jobs),
    re_path(r'^api/leads/jobs/bulk/?$', v.jobs_bulk),
    re_path(r'^api/leads/scheduler/?$', v.scheduler_state),
    re_path(r'^api/leads/mailbox/check/?$', v.mailbox_check),
    re_path(r'^api/leads/mailbox/connect/?$', v.mailbox_connect),
    re_path(r'^api/leads/mailbox/disconnect/?$', v.mailbox_disconnect),
    re_path(r'^api/leads/mailbox/?$', v.mailbox_status),
    re_path(r'^api/leads/jobs/(?P<id>\d+)/?$', v.job),
    re_path(r'^api/leads/jobs/(?P<id>\d+)/process/?$', v.job_process),
    re_path(r'^api/leads/jobs/(?P<id>\d+)/status/?$', v.job_status),
    re_path(r'^api/leads/search/?$', v.search),
    re_path(r'^api/leads/runs/?$', v.runs),
    re_path(r'^api/leads/sources/check/?$', v.sources_check),
    re_path(r'^api/leads/companies/?$', v.companies),
    re_path(r'^api/leads/companies/(?P<id>\d+)/?$', v.company),
    re_path(r'^api/leads/companies/(?P<id>\d+)/research/?$', v.company_research),
    re_path(r'^api/leads/companies/(?P<id>\d+)/contacts/?$', v.contact_add),
    re_path(r'^api/leads/emails/?$', v.emails),
    re_path(r'^api/leads/emails/(?P<id>\d+)/?$', v.email_update),
    re_path(r'^api/leads/emails/(?P<id>\d+)/transition/?$', v.email_transition),
    re_path(r'^api/leads/emails/(?P<id>\d+)/regenerate/?$', v.email_regenerate),
    re_path(r'^api/leads/emails/(?P<id>\d+)/mailbox/?$', v.email_to_mailbox),
    re_path(r'^api/leads/settings/?$', v.settings_view),
]
