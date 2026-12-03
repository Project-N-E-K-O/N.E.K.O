# -*- coding: utf-8 -*-
"""Image quality for the curtain: one art style, mood-based lighting, character references, quality checks.

  (1) STYLE_BASE is shared by every image (clean cel shading, crisp line art, limited palette,
      one soft key light, matte surfaces) plus NEGATIVE; the scene mood picks one STYLE_MOOD set.
  (2) The text model's prompt is slimmed to its core (place, a few props, light) and words that
      push image models towards blur and glare ("highly detailed", "glossy", ...) are dropped.
  (3) An illustration showing a character with a reference sheet under CAST_DIR/<id>/ is rendered
      with /images/edits and that sheet as the reference.
  (4) When the text model gives no illustration prompt, one is built locally.
  (5) After rendering: sharpness, highlight ratio and colour separation are measured; a failing
      image is re-rendered once in a plainer style and the better of the two is kept.
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import urllib.error
import urllib.request
import uuid

import gal_paths

CAST_DIR = gal_paths.CAST_IMG

STYLE_BASE = ('anime visual novel art, clean cel shading, crisp clean lineart, sharp focus, '
              'limited harmonious color palette with clearly separated color areas, '
              'soft single key light, matte surfaces, gentle contrast, uncluttered composition')
NEGATIVE = ('no blur, no haze, no bloom, no lens flare, no glare, no glossy reflections, no wet shiny floor, '
            'no blown-out highlights, no muddy or blended colors, no noise, no text, no watermark, no signature')
# Mood -> light / palette (one key light and one palette each: no multi-light setups).
STYLE_MOOD = {
    'warm':    'warm afternoon light from one window, soft beige and peach tones',
    'dusk':    'golden hour sunlight from the side, warm orange and soft violet tones',
    'night':   'calm night, one warm indoor lamp as the only light, deep blue and warm amber tones',
    'rain':    'overcast diffuse light, cool grey-blue tones, light rain seen through the window',
    'sad':     'dim overcast light, desaturated cool tones',
    'sweet':   'soft morning light, pastel pink and cream tones',
    'tense':   'cool side light, strong but clean shadows, teal and grey tones',
    'memory':  'soft nostalgic light, light sepia tones, faded pastel colors',
    'dream':   'soft diffuse light, pale lavender and white tones',
    'default': 'soft daylight, natural balanced colors',
}
# Plainer set used for the single re-render (flatter light, fewer colours).
SAFE_RETRY = ('flat even lighting, simple background shapes, fewer objects, large clean color areas, '
              'very crisp lineart')
# Words that push images towards blur / glare / muddy colours; removed from prompts.
BAD_WORDS = re.compile(r'\b(highly detailed|hyper[- ]?detailed|intricate( details)?|ultra[- ]?detailed|8k|4k|'
                       r'photorealistic|glossy|reflections?|reflective|volumetric( lighting)?|god ?rays|bloom|'
                       r'lens flare|glowing|sparkling|shimmering|bokeh|depth of field|cinematic lighting|'
                       r'dramatic lighting|neon|wet (floor|ground|pavement)|puddles?)\b,?', re.I)


def mood_key(text):
    t = str(text or '')
    if re_any(t, '回忆', '从前', '小时候', '过去'):
        return 'memory'
    if re_any(t, '梦'):
        return 'dream'
    if re_any(t, '紧张', '危机', '恐', '不安', '追'):
        return 'tense'
    if re_any(t, '伤感', '悲伤', '难过', '离别', '寂寞'):
        return 'sad'
    if re_any(t, '甜蜜', '告白', '心动', '约会'):
        return 'sweet'
    if re_any(t, '雨'):
        return 'rain'
    if re_any(t, '夜', '晚上', '深夜', '23:', '22:', '21:'):
        return 'night'
    if re_any(t, '黄昏', '傍晚', '夕阳', '放学'):
        return 'dusk'
    if re_any(t, '温暖', '日常', '午后', '温馨'):
        return 'warm'
    return 'default'


def re_any(t, *ws):
    return any(w in t for w in ws)


def slim(prompt, keep=55):
    """Drop blur / glare words and keep about the first ``keep`` words (place, props, light)."""
    p = BAD_WORDS.sub('', str(prompt or ''))
    p = re.sub(r'\s*,\s*,+', ', ', p)
    p = re.sub(r'(,\s*)?(empty scene|no people|no characters|no text|no watermark)(,\s*)?', ', ', p, flags=re.I)
    words = p.split()
    if len(words) > keep:
        p = ' '.join(words[:keep]).rstrip(',')
    return p.strip(' ,')


def build_bg_prompt(core, scene_text):
    mk = mood_key(scene_text)
    return ('%s. %s. %s. Background only, empty scene with no people, eye-level wide shot, '
            'the right half of the frame kept simple. %s.' % (slim(core), STYLE_MOOD[mk], STYLE_BASE, NEGATIVE)), mk


def build_cg_prompt(body, kind, scene_text, has_ref):
    mk = mood_key(scene_text)
    who = ('The girl must be exactly the same character as in the reference image (same face, hair, cat ears, '
           'outfit and colors). ' if has_ref else '')
    framing = {
        'event': 'medium shot, both characters clearly visible, clear body language',
        'item': 'close-up of the object, the object fills most of the frame, simple background',
        'memory': 'soft flashback feeling',
        'ending': 'one clean key visual, wide framing',
        'cutin': 'extreme close-up of a small detail, tight crop, simple background',
    }.get(kind, 'medium shot')
    return ('%s%s. %s. %s. %s. The boy (player) only shows hands, shoulder or back, never his face. %s.'
            % (who, slim(body, 70), framing, STYLE_MOOD[mk], STYLE_BASE, NEGATIVE)), mk


def local_cg_body(scene, show, kind):
    """Local illustration prompt for when the text model gives none (the shot text is passed as is)."""
    return 'Scene: %s. What happens: %s.' % (scene or 'indoors', show)


# ---------------------------------------------------------------- quality check
def score_image(raw):
    """Return {sharp, highlight, colors, ok, why}.

    Thresholds were measured on generated backgrounds: sharpness < 1000 looks blurry,
    highlights > 1.5% look glaring, saturation edge strength < 14 means colours have
    merged (clean images score 18-36).
    """
    try:
        from PIL import Image, ImageFilter, ImageStat
    except Exception:
        return {'ok': True, 'why': 'no_pil'}
    im = Image.open(io.BytesIO(raw)).convert('RGB').resize((768, 512))
    g = im.convert('L')
    sharp = ImageStat.Stat(g.filter(ImageFilter.FIND_EDGES)).var[0]
    hist = g.histogram()
    highlight = sum(hist[246:]) / float(768 * 512)
    # Colour separation: edge strength of the saturation channel (high when colour areas are clean).
    sat = im.convert('HSV').split()[1]
    colors = round(ImageStat.Stat(sat.filter(ImageFilter.FIND_EDGES)).mean[0], 1)
    why = []
    if sharp < 1000:
        why.append('发糊')
    if highlight > 0.015:
        why.append('高光过多')
    # Low-saturation images (rain / night / memories) naturally score low; only judge colourful ones.
    mean_sat = ImageStat.Stat(sat).mean[0]
    if colors < 14 and mean_sat > 70:
        why.append('颜色融成一片')
    return {'sharp': round(sharp), 'highlight': round(highlight * 100, 2), 'colors': colors, 'sat': round(mean_sat),
            'ok': not why, 'why': '、'.join(why)}


def better(a, b):
    """Which of two image scores is better (passing first, then higher sharpness, then fewer highlights)."""
    if a['ok'] != b['ok']:
        return a if a['ok'] else b
    sa = a.get('sharp', 0) - a.get('highlight', 0) * 300
    sb = b.get('sharp', 0) - b.get('highlight', 0) * 300
    return a if sa >= sb else b


# ---------------------------------------------------------------- character references
def _plain_cid(cid):
    """True for a bare directory name under CAST_DIR (no separators, no '..')."""
    return (isinstance(cid, str) and cid not in ('', '.', '..') and os.path.basename(cid) == cid
            and not any(sep in cid for sep in ('/', '\\')))


def cast_ref(cast_id):
    """Reference sheet of one character (turnaround preferred), or None."""
    if not _plain_cid(cast_id):
        return None
    for fn in ('turnaround.png', 'fullbody.png'):
        p = os.path.join(CAST_DIR, cast_id, fn)
        if os.path.exists(p):
            return p
    return None


def image_edit_call(cfg, prompt, ref_path, size):
    """OpenAI-compatible /images/edits: render with a character reference image."""
    with open(ref_path, 'rb') as f:
        ref = f.read()
    bnd = uuid.uuid4().hex

    def part(name, val):
        return ('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' % (bnd, name, val)).encode('utf-8')
    body = part('model', cfg['model']) + part('prompt', prompt) + part('size', size) + part('n', '1')
    body += ('--%s\r\nContent-Disposition: form-data; name="image[]"; filename="ref.png"\r\n'
             'Content-Type: image/png\r\n\r\n' % bnd).encode() + ref + b'\r\n' + ('--%s--\r\n' % bnd).encode()
    req = urllib.request.Request(cfg['base'] + '/images/edits', data=body, method='POST',
                                 headers={'Authorization': 'Bearer ' + cfg['key'], 'User-Agent': 'NEKO-Theater/1.0',
                                          'Content-Type': 'multipart/form-data; boundary=' + bnd})
    data = None
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                data = json.loads(r.read().decode('utf-8', 'replace'))
            break
        except urllib.error.HTTPError as e:
            detail = ''
            try:
                detail = e.read().decode('utf-8', 'replace')[:200].replace(cfg['key'], '***')
            except Exception:
                pass
            raise RuntimeError('image_http_%s %s' % (e.code, detail))
        except Exception:   # dropped connection / timeout from the image service: retry once
            if attempt:
                raise
    if data is None:
        raise RuntimeError('image_no_response')
    item = (data.get('data') or [None])[0] or {}
    if item.get('b64_json'):
        return base64.b64decode(item['b64_json'])
    if item.get('url'):
        with urllib.request.urlopen(item['url'], timeout=120) as r2:
            return r2.read()
    raise RuntimeError('image_bad_response')


def read_card(cid):
    """card.json of one character reference directory, or None."""
    if not _plain_cid(cid):
        return None
    try:
        with open(os.path.join(CAST_DIR, cid, 'card.json'), 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return None


def ref_for_names(text):
    """(reference image, name) of the carded character named in the shot / line, or (None, None)."""
    if not os.path.isdir(CAST_DIR):
        return None, None
    t = str(text or '')
    for cid in sorted(os.listdir(CAST_DIR)):
        card = read_card(cid) or {}
        names = [card.get('name')] + list(card.get('aliases') or [])
        if any(n and n in t for n in names):
            for fn in ('turnaround.png', 'fullbody.png', 'face.png'):
                p = os.path.join(CAST_DIR, cid, fn)
                if os.path.exists(p):
                    return p, card.get('name') or cid
    return None, None
