import re, os, time, uuid
import requests
from django.conf import settings
from django.utils import timezone
from django.db import transaction
from rest_framework.decorators import api_view
from rest_framework.response import Response
from poster.services.encryption import encrypt_value, decrypt_value
from poster.services import linkedin_client as lc
from .models import Project, Draft, PageConnection
from . import connections as conn
from .services import HTTPException, project_for, draft_for, can_manage_connection, conn_for

class PageError(Exception):
    def __init__(self, message, definitive=False):
        super().__init__(message); self.definitive = definitive  # definitive = LinkedIn certainly did not create the post

def headers(token):
    return {'Authorization':'Bearer '+token,'LinkedIn-Version':os.getenv('LINKEDIN_VERSION','202608'),'X-Restli-Protocol-Version':'2.0.0','Content-Type':'application/json'}

def call(method,path,token,**kwargs):
    r=requests.request(method,'https://api.linkedin.com/rest/'+path,headers=headers(token),timeout=30,**kwargs)
    if not r.ok: raise PageError(f'LinkedIn HTTP {r.status_code}: check API approval, token, page role and API version.', definitive=400<=r.status_code<500)
    return r

def public(c, project=None):
    if project is None: project = c.project
    return conn.public(c, project)

@api_view(['GET','PUT','POST','DELETE'])
def connection(request,id):
    try: p=project_for(request.user,id)
    except HTTPException: return Response({'detail':'Project not found'},status=404)
    c=conn_for(p,request.user)
    if request.method=='GET': return Response(public(c,p))
    if not can_manage_connection(request.user,p): return Response({'detail':'Only the project owner can change its LinkedIn connection.'},status=403)
    if request.method=='DELETE':
        if c: c.delete()
        return Response(public(None,p))
    if request.method=='PUT':
        # Advanced manual setup: company pages only. Personal profiles connect through OAuth.
        if p.account_type!='company': return Response({'detail':'Personal profiles connect through LinkedIn sign-in.'},status=400)
        org=str(request.data.get('organization_id','')).strip().removeprefix('urn:li:organization:')
        token=str(request.data.get('token','')).strip()
        name=str(request.data.get('name','')).strip()
        if not re.fullmatch(r'[1-9][0-9]{0,19}',org) or not name or len(name)>150 or (not token and (not c or c.organization_id!=org)):
            return Response({'detail':'Enter page name, numeric organization ID and member access token.'},status=400)
        try: encrypted=encrypt_value(token) if token else c.token
        except Exception: return Response({'detail':'Configure valid FERNET_KEY first.'},status=400)
        manual=dict(auth_method='manual',account_type='company',member_id='',picture_url='',scopes='',token_expires_at=None,last_verified_at=None,connected_at=timezone.now())
        if token or not c or c.auth_method!='manual': manual['refresh_token']=''
        c,_=PageConnection.objects.update_or_create(project=p,user=request.user,defaults={'name':name,'organization_id':org,'url':str(request.data.get('url',''))[:500],'token':encrypted,'verified':False,'revision':str(uuid.uuid4()),**manual})
        return Response(public(c,p))
    if not c or not c.token: return Response({'detail':'Connect a LinkedIn account first.'},status=400)
    if c.account_type!=p.account_type: return Response({'detail':'Connection type does not match this project.'},status=400)
    try:
        token=conn.access_token(c)
        if c.account_type=='personal':
            info=lc.LinkedInClient(token).get_userinfo()
            if not info or info.get('sub')!=c.member_id: raise PageError('LinkedIn profile could not be verified. Reconnect the account.')
            c.name=info.get('name') or c.name
        else:
            # Verify organization identity. Read access does not prove posting authorization.
            result=call('GET','organizations/'+c.organization_id,token).json()
            c.name=result.get('localizedName') or c.name
        c.verified=True; c.last_verified_at=timezone.now(); c.save(update_fields=['verified','name','last_verified_at'])
        return Response(public(c,p))
    except Exception as e: return Response({'detail':str(e) if isinstance(e,(PageError,conn.ConnectionError_)) else 'Connection verification failed.'},status=400)

def _record(c, message):
    c.last_publish_status=message[:300]; c.last_publish_at=timezone.now(); c.save(update_fields=['last_publish_status','last_publish_at'])

def destination(d,user=None):
    """Return (connection, token) for the draft's own project, or raise PageError. Never crosses projects or types."""
    project=d.project; c=conn_for(d.project_id,user)
    label='LinkedIn profile' if project.account_type=='personal' else 'LinkedIn company page'
    if not c or c.account_type!=project.account_type: raise PageError(f'Connect this project\'s {label} first.')
    st=conn.status(c,project.account_type)
    if st=='expired': raise PageError('LinkedIn token expired. Reconnect the account.')
    if st=='missing_permissions': raise PageError(f'The connected {label} lacks the {conn.PUBLISH_SCOPE[project.account_type]} permission. Copy the post and publish manually, or reconnect once LinkedIn approves access.')
    if st!='connected': raise PageError(f'Verify the project {label} first.')
    try: token=conn.access_token(c)
    except conn.ConnectionError_ as e: raise PageError(str(e))
    return c, token

def publish_draft(id,user=None):
    try: d0=Draft.objects.select_related('project').get(pk=id)
    except (Draft.DoesNotExist, ValueError): raise PageError('Draft not found.')
    if d0.payload.get('status') not in ('Approved','Scheduled'): raise PageError('Only approved drafts may publish.')
    c,token=destination(d0,user)
    with transaction.atomic():
        d=Draft.objects.select_for_update().get(pk=id); old=d.payload; data=old.copy()
        if old.get('status') not in ('Approved','Scheduled'): raise PageError('Only approved drafts may publish.')
        limit=2999 if c.account_type=='personal' else 3000  # the Share on LinkedIn client sends at most 2999 characters
        if not old.get('text') or len(old['text'])>limit: raise PageError(f'Post must contain 1–{limit} characters.')
        if old.get('page_revision')!=c.revision: raise PageError('Reapprove this draft for the currently connected LinkedIn destination.')
        author=c.author_urn
        data.update(status='Publishing',updated=timezone.now().isoformat())
        if not Draft.objects.filter(pk=id,payload=old).update(payload=data): raise PageError('Draft changed.')
    image=(settings.MEDIA_ROOT/(str(id)+'.png')) if data.get('image_url') else None
    try:
        if c.account_type=='personal':
            # Reuses the previously working Share on LinkedIn (w_member_social) client.
            client=lc.LinkedInClient(token)
            member=client.get_user_urn()
            if not member: raise PageError('LinkedIn did not confirm the profile (token expired or revoked, or LinkedIn unavailable). Reconnect or retry.', definitive=True)
            if member!=c.member_id: raise PageError('LinkedIn identity mismatch. Reconnect the profile.', definitive=True)
            try: image_bytes=image.read_bytes() if image else None
            except OSError: raise PageError('Draft image file missing. Remove or regenerate the image.', definitive=True)
            ok,result=client.publish_post(data['text'],image_bytes)
            if not ok: raise PageError('LinkedIn rejected the post: '+str(result)[:200], definitive=True)
            post_urn=result
        else:
            body={'author':author,'commentary':data['text'],'visibility':'PUBLIC','distribution':{'feedDistribution':'MAIN_FEED','targetEntities':[],'thirdPartyDistributionChannels':[]},'lifecycleState':'PUBLISHED','isReshareDisabledByAuthor':False}
            if image:
                try:
                    image_bytes=image.read_bytes()
                    v=call('POST','images?action=initializeUpload',token,json={'initializeUploadRequest':{'owner':author}}).json()['value']
                    r=requests.put(v['uploadUrl'],data=image_bytes,headers={'Authorization':'Bearer '+token,'Content-Type':'application/octet-stream'},timeout=60); r.raise_for_status()
                    from urllib.parse import quote
                    for _ in range(15):
                        state=call('GET','images/'+quote(v['image'],safe=''),token).json().get('status')
                        if state=='AVAILABLE': break
                        if state in ('PROCESSING_FAILED','UPLOAD_FAILED'): raise PageError('Image processing failed.')
                        time.sleep(2)
                    else: raise PageError('Image not ready.')
                except Exception as e:  # the post itself was never sent
                    raise PageError(str(e) if isinstance(e,PageError) else 'Image upload failed.', definitive=True)
                body['content']={'media':{'id':v['image'],'title':data['title'][:200]}}
            r=call('POST','posts',token,json=body)
            post_urn=r.headers.get('x-restli-id','')
        data.update(status='Published',linkedin_post_urn=post_urn,linkedin_author=author,scheduled_at=None,updated=timezone.now().isoformat())
        data.pop('publish_error',None)
    except PageError as e:
        if not e.definitive: return _uncertain(id,data,c)
        # LinkedIn certainly did not create the post: return it to Approved so it can be fixed or published manually.
        data.update(status='Approved',scheduled_at=None,publish_error='Publishing failed: '+str(e),updated=timezone.now().isoformat())
        Draft.objects.filter(pk=id).update(payload=data); _record(c,data['publish_error']); raise PageError(data['publish_error'])
    except Exception:
        return _uncertain(id,data,c)
    Draft.objects.filter(pk=id).update(payload=data); _record(c,'Published '+post_urn); return data

def _uncertain(id,data,c):
    # Fail closed: a network timeout may mean LinkedIn accepted the request.
    data.update(status='Publishing',publish_error='Publishing failed or outcome uncertain. Check LinkedIn before retrying.',updated=timezone.now().isoformat()); Draft.objects.filter(pk=id).update(payload=data)
    _record(c,data['publish_error']); raise PageError(data['publish_error'])

@api_view(['POST'])
def publish(request,id):
    try: draft_for(request.user,id)
    except HTTPException as e: return Response({'detail':e.detail},status=e.status)
    try: return Response(publish_draft(id,request.user))
    except (PageError,Draft.DoesNotExist) as e: return Response({'detail':str(e)},status=409)
