"""Brand assets (reference images per project) and image formats (aspect ratios)."""
import io, random, re, shutil, uuid
from django.conf import settings
from PIL import Image, ImageOps

# ratio -> (size OpenAI is asked for, final size after the center crop)
RATIOS = {'1:1': ('1024x1024', (1024, 1024)), '4:5': ('1024x1536', (1024, 1280)), '1.91:1': ('1536x1024', (1200, 627)), '16:9': ('1536x1024', (1280, 720))}
LABELS = {'1:1': 'Square 1:1', '4:5': 'Portrait 4:5', '1.91:1': 'Landscape 1.91:1', '16:9': 'Landscape 16:9'}
GEMINI = {'1:1': '1:1', '4:5': '4:5', '1.91:1': '16:9', '16:9': '16:9'}
MAX_ASSETS, MAX_BYTES, REF_COUNT = 12, 6 * 1024 * 1024, 4
ASSET_DIR = settings.BASE_DIR / 'data' / 'brand'


def ratio_of(value):
    return value if value in RATIOS else '1:1'


def to_ratio(raw, ratio):
    """Center crop to the chosen format and resize. Unreadable data is returned unchanged."""
    try:
        img = Image.open(io.BytesIO(raw))
        img.load()
    except Exception:
        return raw
    w, h = RATIOS[ratio_of(ratio)][1]
    img = ImageOps.fit(img.convert('RGB'), (w, h), Image.LANCZOS, centering=(0.5, 0.5))
    out = io.BytesIO()
    img.save(out, 'PNG')
    return out.getvalue()


def safe_zone(ratio):
    """Sentence for the prompt: the generated picture is cropped, so keep everything important away from the cut edges."""
    return {'1:1': '', '4:5': 'The picture is cropped to portrait 4:5 afterwards: keep headline, text and key elements in the middle 80% of the height.',
            '1.91:1': 'The picture is cropped to a wide landscape 1.91:1 strip afterwards: keep headline, text and key elements in the middle 65% of the height, nothing important near the top or bottom edge.',
            '16:9': 'The picture is cropped to landscape 16:9 afterwards: keep headline, text and key elements in the middle 75% of the height.'}[ratio_of(ratio)]


def folder(project_id):
    return ASSET_DIR / re.sub(r'[^0-9a-fA-F-]', '', str(project_id))


def add_asset(project_id, upload, existing):
    if len(existing) >= MAX_ASSETS:
        raise ValueError(f'At most {MAX_ASSETS} reference images per project. Delete one first.')
    data = upload.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError('Image is larger than 6 MB.')
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception:
        raise ValueError('This file is not a valid image (use PNG, JPG or WebP).')
    img = ImageOps.exif_transpose(img)
    img.thumbnail((1600, 1600))
    aid = str(uuid.uuid4())
    folder(project_id).mkdir(parents=True, exist_ok=True)
    img.convert('RGB').save(folder(project_id) / f'{aid}.jpg', 'JPEG', quality=90)
    name = re.sub(r'[^\w .-]', '', str(getattr(upload, 'name', '') or 'image'), flags=re.U).strip()[:60] or 'image'
    return dict(id=aid, name=name, w=img.width, h=img.height)


def asset_path(project_id, aid):
    p = folder(project_id) / (re.sub(r'[^0-9a-fA-F-]', '', str(aid)) + '.jpg')
    return p if p.is_file() else None


def remove_asset(project_id, aid):
    p = asset_path(project_id, aid)
    if p:
        p.unlink(missing_ok=True)


def remove_all(project_id):
    shutil.rmtree(folder(project_id), ignore_errors=True)


def tone_of(path):
    """'dark' or 'light' by the average brightness of the picture."""
    img = Image.open(path).convert('L')
    img.thumbnail((64, 64))
    px = list(img.getdata())
    return 'dark' if sum(px) / len(px) < 128 else 'light'


def tones(project_id, assets):
    return {a['id']: tone_of(p) for a in assets if (p := asset_path(project_id, a['id']))}


def plan_themes(project_id, assets, choice, count):
    """Theme per new post: 'dark' or 'light' when chosen; 'auto' alternates dark and light (random start) when the project has both kinds of references."""
    if choice in ('dark', 'light'):
        return [choice] * count
    if choice == 'none' or len(set(tones(project_id, assets).values())) < 2:
        return [''] * count
    start = random.randint(0, 1)
    return [('dark', 'light')[(start + i) % 2] for i in range(count)]


FOOT_MARGIN = {'1:1': 6, '4:5': 13, '1.91:1': 17, '16:9': 13}   # percent of the generated picture height kept free at the bottom (the crop removes the edges)


def reference_images(project_id, assets, ratio, theme=''):
    """Up to REF_COUNT uploaded images as JPEG bytes (long side 1024): only the chosen theme (dark/light) when there is one,
    closest to the chosen format first, and in random order among equally close ones so no upload is favoured."""
    tw, th = RATIOS[ratio_of(ratio)][1]
    target = tw / th
    pool = list(assets)
    if theme in ('dark', 'light'):
        t = tones(project_id, pool)
        same = [a for a in pool if t.get(a['id']) == theme]
        pool = same or pool
    random.shuffle(pool)
    ranked = sorted(pool, key=lambda a: round(abs((a['w'] / a['h']) - target), 2))[:REF_COUNT]
    out = []
    for a in ranked:
        p = asset_path(project_id, a['id'])
        if not p:
            continue
        img = Image.open(p)
        img.thumbnail((1024, 1024))
        buf = io.BytesIO()
        img.convert('RGB').save(buf, 'JPEG', quality=88)
        out.append(buf.getvalue())
    return out


def multipart(fields, files):
    """Tiny multipart/form-data encoder: fields {name: str}, files [(name, filename, content_type, bytes)]."""
    b = uuid.uuid4().hex
    parts = []
    for k, v in fields.items():
        parts.append(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    for k, fn, ct, data in files:
        parts.append(f'--{b}\r\nContent-Disposition: form-data; name="{k}"; filename="{fn}"\r\nContent-Type: {ct}\r\n\r\n'.encode() + data + b'\r\n')
    parts.append(f'--{b}--\r\n'.encode())
    return b''.join(parts), f'multipart/form-data; boundary={b}'
