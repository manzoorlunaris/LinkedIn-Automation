import secrets
from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import validate_email
import secrets,time
from datetime import timedelta
from django.contrib.auth import authenticate,login,logout
from django.middleware.csrf import get_token
from django.http import HttpResponseRedirect
from django.utils import timezone
from django.conf import settings
from django.db import transaction
from rest_framework.decorators import api_view,permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.exceptions import ValidationError,NotFound
from poster.models import LinkedInAccount
from poster.services import linkedin_client as lc
from .models import Draft
from pathlib import Path

@api_view(['GET'])
@permission_classes([AllowAny])
def session(request):
    return Response({'authenticated':request.user.is_authenticated,'csrf':get_token(request._request),
                     'username':request.user.get_username() if request.user.is_authenticated else '',
                     'staff':bool(request.user.is_authenticated and request.user.is_staff),
                     'registration':settings.ALLOW_REGISTRATION,'invite_code_required':bool(settings.REGISTRATION_CODE)})

# Login must enforce CSRF even before a session is authenticated.
from django.views.decorators.csrf import csrf_protect
from django.http import JsonResponse
import json
@csrf_protect
def sign_in(request):
    if request.method!='POST': return JsonResponse({'detail':'POST required'},status=405)
    try: data=json.loads(request.body)
    except ValueError: return JsonResponse({'detail':'Invalid JSON'},status=400)
    name=str(data.get('username') or '').strip()
    if '@' in name:  # sign in with email as well as username
        match=User.objects.filter(email__iexact=name).first()
        if match: name=match.get_username()
    user=authenticate(request,username=name,password=data.get('password'))
    if not user: return JsonResponse({'detail':'Invalid credentials'},status=401)
    login(request,user)
    return JsonResponse({'authenticated':True,'csrf':get_token(request)})

@csrf_protect
def register(request):
    """Self-service sign-up. New users are regular editors (not managers); a manager approves their drafts."""
    if request.method!='POST': return JsonResponse({'detail':'POST required'},status=405)
    if not settings.ALLOW_REGISTRATION: return JsonResponse({'detail':'Registration is disabled. Ask an administrator for an account.'},status=403)
    try: data=json.loads(request.body)
    except ValueError: return JsonResponse({'detail':'Invalid JSON'},status=400)
    username,email=str(data.get('username') or '').strip(),str(data.get('email') or '').strip().lower()
    password,password2=str(data.get('password') or ''),str(data.get('password2') or '')
    if settings.REGISTRATION_CODE and not secrets.compare_digest(str(data.get('code') or ''),settings.REGISTRATION_CODE):
        return JsonResponse({'detail':'Invalid invite code.'},status=403)
    errors=[]
    try: User.username_validator(username)
    except DjangoValidationError: errors.append('Username may contain letters, digits and @ . + - _ only.')
    if not 3<=len(username)<=150: errors.append('Username must be 3-150 characters.')
    try: validate_email(email)
    except DjangoValidationError: errors.append('Enter a valid email address.')
    if password!=password2: errors.append('Passwords do not match.')
    if User.objects.filter(username__iexact=username).exists(): errors.append('This username is already taken.')
    if email and User.objects.filter(email__iexact=email).exists(): errors.append('An account with this email already exists. Sign in instead.')
    try: validate_password(password,User(username=username,email=email))
    except DjangoValidationError as e: errors.extend(e.messages)
    if errors: return JsonResponse({'detail':' '.join(errors)},status=400)
    user=User.objects.create_user(username=username,email=email,password=password)
    login(request,user,backend='django.contrib.auth.backends.ModelBackend')
    return JsonResponse({'authenticated':True,'csrf':get_token(request)},status=201)

@api_view(['POST'])
def sign_out(request):
    logout(request._request); return Response({'ok':True})

def owned(request,id):
    try: return LinkedInAccount.objects.get(pk=id,owner=request.user)
    except (LinkedInAccount.DoesNotExist,ValueError): raise NotFound('Account not found')

def public(a):
    return {'id':a.id,'name':a.display_name,'connected':a.is_connected and bool(a.linkedin_urn),'expired':a.token_expired,'urn':a.linkedin_urn}

@api_view(['GET','POST'])
def accounts(request):
    if request.method=='GET': return Response([public(a) for a in LinkedInAccount.objects.filter(owner=request.user)])
    data=request.data
    vals=[str(data.get(k,'')).strip() for k in ('name','client_id','client_secret')]
    if not all(vals) or len(vals[0])>150 or len(vals[1])>255: raise ValidationError('Provide name, client ID and secret.')
    a=LinkedInAccount(owner=request.user,display_name=vals[0],topic='Project content',linkedin_client_id=vals[1]); a.linkedin_client_secret=vals[2]; a.save()
    return Response(public(a),status=201)

@api_view(['POST'])
def connect(request,id):
    a=owned(request,id); state=secrets.token_urlsafe(32)
    request.session['linkedin_oauth']={'state':state,'account':a.id,'created':time.time()}
    return Response({'url':lc.build_authorization_url(state,a.linkedin_client_id)})

@api_view(['GET'])
def callback(request):
    pending=request.session.pop('linkedin_oauth',None)
    state=request.query_params.get('state','')
    if not pending or not secrets.compare_digest(state,pending['state']) or time.time()-pending['created']>600: return Response({'detail':'Invalid or expired OAuth state'},status=400)
    a=owned(request,pending['account'])
    if request.query_params.get('error') or not request.query_params.get('code'): return HttpResponseRedirect('/?linkedin=denied')
    try:
        token=lc.exchange_code_for_token(request.query_params['code'],a.linkedin_client_id,a.linkedin_client_secret)
        urn=lc.LinkedInClient(token['access_token']).get_user_urn()
        if not urn: raise ValueError('Missing user identity')
        a.access_token=token['access_token']; a.refresh_token=token.get('refresh_token',''); a.token_expires_at=timezone.now()+timedelta(seconds=token.get('expires_in',3600)); a.linkedin_urn=urn; a.save()
    except Exception: return HttpResponseRedirect('/?linkedin=failed')
    return HttpResponseRedirect('/?linkedin=connected')

@api_view(['POST'])
def disconnect(request,id):
    a=owned(request,id); a.access_token=''; a.refresh_token=''; a.token_expires_at=None; a.linkedin_urn=None; a.save(); return Response(public(a))

@api_view(['POST'])
def publish(request,id):
    a=owned(request,request.data.get('account_id'))
    if not a.is_connected or not a.linkedin_urn: raise ValidationError('Connect a LinkedIn personal profile first.')
    # Atomic claim prevents repeated clicks from posting the same approved draft.
    with transaction.atomic():
        try: d=Draft.objects.select_for_update().get(pk=id)
        except (Draft.DoesNotExist,ValueError): raise NotFound('Draft not found')
        data=d.payload.copy()
        if data.get('status') not in ('Approved','Scheduled'): raise ValidationError('Only approved drafts can be published.')
        if not data.get('text') or len(data['text'])>2999: raise ValidationError('Post must be 1–2999 characters.')
        previous=data['status']; data['status']='Publishing'
        if not Draft.objects.filter(pk=id,payload=d.payload).update(payload=data): raise ValidationError('Draft changed. Refresh and retry.')
    try:
        token=lc.ensure_fresh_token(a)
        if a.token_expired: raise ValueError('Token expired. Reconnect the account.')
        client=lc.LinkedInClient(token)
        if client.get_user_urn()!=a.linkedin_urn: raise ValueError('LinkedIn identity mismatch.')
        image=None
        if data.get('image_url'): image=(settings.MEDIA_ROOT / (str(d.pk)+'.png')).read_bytes()
        ok,result=client.publish_post(data['text'],image)
        if not ok: raise ValueError(result)
    except Exception:
        # Fail closed: a network timeout may mean LinkedIn accepted the request.
        data.update(status='Publishing',publish_error='Publishing outcome uncertain. Check LinkedIn before resolving manually.',updated=timezone.now().isoformat())
        Draft.objects.filter(pk=id).update(payload=data)
        return Response({'detail':data['publish_error']},status=502)
    data.update(status='Published',linkedin_post_urn=result,linkedin_account_id=a.id,scheduled_at=None,updated=timezone.now().isoformat())
    Draft.objects.filter(pk=id).update(payload=data); return Response(data)
