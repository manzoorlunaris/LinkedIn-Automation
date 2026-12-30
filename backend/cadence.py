from datetime import datetime, timedelta, time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from django.utils import timezone
from rest_framework.decorators import api_view
from rest_framework.response import Response
from .models import Project,Draft
from .pages import publish_draft
from .services import generate, project_for, HTTPException
from types import SimpleNamespace
import re

def next_slot(cfg, now):
    tz=ZoneInfo(cfg['timezone']); local=now.astimezone(tz); anchor=datetime.fromisoformat(cfg['anchor']).date()
    for i in range(370):
        day=local.date()+timedelta(days=i)
        if day<anchor or (day-anchor).days%cfg['interval']: continue
        for t in cfg['times']:
            dt=datetime.combine(day,time.fromisoformat(t),tzinfo=tz)
            if dt>local: return dt.isoformat()
    raise ValueError('No future slot')

@api_view(['GET','PUT'])
def configure(request,id):
    try:p=project_for(request.user,id)
    except HTTPException:return Response({'detail':'Project not found'},status=404)
    if request.method=='GET':return Response(p.payload.get('cadence',{}))
    try:
        d=request.data; interval=int(d['interval']); times=sorted(set(str(d['times']).replace(' ','').split(','))); tz=str(d['timezone']); ZoneInfo(tz)
        if not 1<=interval<=30 or not 1<=len(times)<=6 or any(not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d',t) for t in times):raise ValueError()
        cfg={'interval':interval,'times':times,'timezone':tz,'enabled':d.get('enabled') is True,'generate':d.get('generate') is True,'image':d.get('image') is True,'anchor':timezone.now().astimezone(ZoneInfo(tz)).date().isoformat()};cfg['next_run']=next_slot(cfg,timezone.now())
    except (ValueError,KeyError,TypeError,ZoneInfoNotFoundError):return Response({'detail':'Use interval 1–30 days, 1–6 HH:MM times and valid IANA timezone.'},status=400)
    p.payload['cadence']=cfg;p.save(update_fields=['payload']);return Response(cfg)

def tick():
    now=timezone.now()
    for p in Project.objects.all():
        old=p.payload; cfg=old.get('cadence',{}).copy()
        if not cfg.get('enabled') or datetime.fromisoformat(cfg['next_run'])>now:continue
        # Claim one slot; missed slots are not replayed in bursts.
        cfg['next_run']=next_slot(cfg,now); new=dict(old,cadence=cfg)
        if not Project.objects.filter(pk=p.pk,payload=old).update(payload=new):continue
        ds=Draft.objects.filter(project=p).order_by('created'); candidate=next((d for d in ds if d.payload.get('status')=='Approved'),None)
        try:
            if candidate:publish_draft(candidate.pk)
            elif cfg.get('generate'):generate(str(p.pk),SimpleNamespace(topic='',cta='',count=1,image=cfg.get('image',False)))
        except Exception as e:
            print('Cadence slot failed:',p.pk,type(e).__name__,flush=True)
            if candidate:  # show the reason on the draft, so it does not fail silently every slot
                fresh=Draft.objects.filter(pk=candidate.pk).values_list('payload',flat=True).first() or {}
                msg='Not published: '+str(e)[:250]
                if fresh.get('status')=='Approved' and fresh.get('publish_error')!=msg: Draft.objects.filter(pk=candidate.pk,payload=fresh).update(payload=dict(fresh,publish_error=msg))
    for d in Draft.objects.filter(payload__status='Scheduled'):
        data=d.payload
        if data.get('status')=='Scheduled' and data.get('scheduled_at') and datetime.fromisoformat(data['scheduled_at'])<=now:
            try:publish_draft(d.pk)
            except Exception as e:
                print('Scheduled post not sent:',d.pk,type(e).__name__,flush=True)
                # Surface pre-publish problems (expired token, missing permission) on the still-scheduled draft.
                fresh=Draft.objects.filter(pk=d.pk).values_list('payload',flat=True).first() or {}
                msg='Not published: '+str(e)[:250]
                if fresh.get('status')=='Scheduled' and fresh.get('publish_error')!=msg:
                    Draft.objects.filter(pk=d.pk,payload=fresh).update(payload=dict(fresh,publish_error=msg))
