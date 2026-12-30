import uuid
from types import SimpleNamespace
from functools import wraps
from rest_framework.decorators import api_view
from rest_framework.response import Response
from . import services as s
from .serializers import ImageSerializer, ProjectSerializer, GenerateSerializer, EditSerializer, TransitionSerializer

def endpoint(methods):
    def decorate(fn):
        @api_view(methods)
        @wraps(fn)
        def wrapped(*args, **kwargs):
            try: return fn(*args, **kwargs)
            except s.HTTPException as e: return Response({'detail': e.detail}, status=e.status)
        return wrapped
    return decorate

def validated(serializer, request):
    obj = serializer(data=request.data)
    obj.is_valid(raise_exception=True)
    return obj.validated_data

@endpoint(['GET','POST'])
def projects(request):
    if request.method == 'GET': return Response([s.project_dict(p,request.user) for p in s.visible_projects(request.user).order_by('-created')])
    data = s.normalize_colors(dict(validated(ProjectSerializer, request))); account_type = data.pop('account_type')
    p = dict(data, id=str(uuid.uuid4()), created=s.now())
    obj = s.Project.objects.create(pk=p['id'], payload=p, owner=request.user, account_type=account_type)
    return Response(s.project_dict(obj,request.user), status=201)

@endpoint(['GET','PUT','DELETE'])
def project(request, id):
    obj = s.project_for(request.user, id)
    if request.method == 'DELETE':
        if not s.can_delete_project(request.user, obj): return Response({'detail': 'Only the project owner (or a manager for shared projects) can delete it.'}, status=403)
        s.delete_project(obj); return Response(status=204)
    if request.method == 'PUT':
        data = s.normalize_colors(dict(validated(ProjectSerializer, request))); data.pop('account_type')
        if 'colors' not in request.data and 'color' in request.data: data['colors'] = [data['color']]  # older clients send one color
        obj.payload = dict(obj.payload, **data); obj.save(update_fields=['payload'])
    return Response(s.project_dict(obj,request.user))

@endpoint(['GET'])
def drafts(request):
    pid = request.query_params.get('project_id')
    ids = {str(i) for i in s.visible_projects(request.user).values_list('pk', flat=True)}
    return Response([d for d in s.records('drafts') if d['project_id'] in ids and (not pid or d['project_id'] == pid)])

@endpoint(['POST'])
def generate(request,id):
    s.project_for(request.user, id)
    return Response(s.generate(id, SimpleNamespace(**validated(GenerateSerializer, request))), status=201)

@endpoint(['GET','PUT','DELETE'])
def draft(request,id):
    s.draft_for(request.user, id)
    if request.method == 'GET': return Response(s.get('drafts',id))
    if request.method == 'DELETE': s.delete_draft(id); return Response(status=204)
    return Response(s.edit(id, SimpleNamespace(**validated(EditSerializer, request))))

@endpoint(['POST','DELETE'])
def image(request,id):
    s.draft_for(request.user, id)
    if request.method == 'DELETE': return Response(s.remove_image(id))
    v = validated(ImageSerializer, request)
    return Response(s.make_image(id, v.get('image_prompt'), v.get('ratio'), v.get('theme')))

@endpoint(['POST'])
def regenerate(request,id):
    s.draft_for(request.user, id)
    return Response(s.regenerate(id))

@endpoint(['POST'])
def transition(request,id):
    s.draft_for(request.user, id)
    data=validated(TransitionSerializer, request)
    if data['status']=='Approved' and not request.user.is_staff: return Response({'detail':'Manager approval required'},status=403)
    return Response(s.transition(id, SimpleNamespace(**data), request.user))


@endpoint(['POST'])
def resolve(request,id):
    s.draft_for(request.user, id)
    outcome=str(request.data.get('outcome') or '')
    if outcome not in ('published','not_published'): return Response({'detail':'Choose published or not_published.'},status=400)
    return Response(s.resolve_uncertain(id,outcome))

@endpoint(['GET'])
def ai_config(request):
    """Active AI providers/models for the Settings page (no keys)."""
    return Response(s.ai_status())


def image_file(request, id):
    """Serve a draft's generated image to signed-in users who can see its project (works with DEBUG on or off)."""
    from django.conf import settings
    from django.http import FileResponse, Http404
    if not request.user.is_authenticated: raise Http404
    try: d = s.draft_for(request.user, id)
    except s.HTTPException: raise Http404
    path = settings.MEDIA_ROOT / f'{d.pk}.png'
    if not d.payload.get('image_url') or not path.is_file(): raise Http404
    name = ''.join(ch for ch in str(d.payload.get('title') or 'linkedin-image') if ch.isalnum() or ch in ' _-').strip()[:60] or 'linkedin-image'
    response = FileResponse(open(path, 'rb'), content_type='image/png', as_attachment=request.GET.get('download') == '1', filename=name + '.png')
    response['Cache-Control'] = 'private, no-cache'
    return response


@endpoint(['POST'])
def assets(request, id):
    """Upload one brand reference image (a design of the brand) for this project."""
    from . import brand
    obj = s.project_for(request.user, id)
    f = request.FILES.get('file')
    if not f: return Response({'detail': 'Choose an image file.'}, status=400)
    items = list(obj.payload.get('assets') or [])
    try: items.append(brand.add_asset(str(obj.pk), f, items))
    except ValueError as e: return Response({'detail': str(e)}, status=400)
    obj.payload = dict(obj.payload, assets=items); obj.save(update_fields=['payload'])
    return Response(s.project_dict(obj, request.user), status=201)

@endpoint(['DELETE'])
def asset(request, id, aid):
    from . import brand
    obj = s.project_for(request.user, id)
    items = [a for a in (obj.payload.get('assets') or []) if a['id'] != aid]
    brand.remove_asset(str(obj.pk), aid)
    obj.payload = dict(obj.payload, assets=items); obj.save(update_fields=['payload'])
    return Response(s.project_dict(obj, request.user))

def asset_file(request, id, aid):
    from django.http import FileResponse, Http404
    from . import brand
    if not request.user.is_authenticated: raise Http404
    try: obj = s.project_for(request.user, id)
    except s.HTTPException: raise Http404
    if aid not in {a['id'] for a in (obj.payload.get('assets') or [])}: raise Http404
    path = brand.asset_path(str(obj.pk), aid)
    if not path: raise Http404
    response = FileResponse(open(path, 'rb'), content_type='image/jpeg')
    response['Cache-Control'] = 'private, max-age=3600'
    return response
