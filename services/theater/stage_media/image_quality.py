# -*- coding: utf-8 -*-
"""Image quality for the curtain: one art style, mood-based lighting, quality checks.

  (1) STYLE_BASE is shared by every image (clean cel shading, crisp line art, limited palette,
      one soft key light, matte surfaces) plus NEGATIVE; the scene mood picks one STYLE_MOOD set.
  (2) The text model's prompt is slimmed to its core (place, a few props, light) and words that
      push image models towards blur and glare ("highly detailed", "glossy", ...) are dropped.
  (3) When the text model gives no illustration prompt, one is built locally.
  (4) After rendering: sharpness, highlight ratio and colour separation are measured; a failing
      image is re-rendered once in a plainer style and the better of the two is kept.
"""
from __future__ import annotations

import io
import re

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


# Mood words per mood, checked in this order. Each list holds Simplified Chinese
# (the original rules), Traditional Chinese, Japanese and English words. CJK words
# match as substrings (so Chinese results are unchanged); ASCII words match at a
# word start, case-insensitively ("rain" matches "rainy" but not "train").
MOOD_WORDS = (
    ('memory', ('回忆', '从前', '小时候', '过去', '回憶', '從前', '小時候', '過去', '思い出', '子供の頃',
                'memory', 'memories', 'flashback', 'childhood', 'long ago', 'nostalg')),
    ('dream', ('梦', '夢', 'dream')),
    ('tense', ('紧张', '危机', '恐', '不安', '追', '緊張', '危機', '怖', 'tense', 'danger', 'crisis',
               'fear', 'scared', 'chase', 'anxious')),
    ('sad', ('伤感', '悲伤', '难过', '离别', '寂寞', '傷感', '悲傷', '難過', '離別', '悲し', '寂し', '別れ',
             'sad', 'sorrow', 'farewell', 'lonely', 'grief', 'tears')),
    ('sweet', ('甜蜜', '告白', '心动', '约会', '心動', '約會', 'デート', 'ときめ', 'sweet', 'confess', 'date',
               'romantic', 'heartbeat')),
    ('rain', ('雨', 'rain')),
    ('night', ('夜', '晚上', '深夜', '23:', '22:', '21:', 'night', 'tonight', 'midnight', 'evening')),
    ('dusk', ('黄昏', '傍晚', '夕阳', '放学', '夕陽', '放學', '夕方', '夕暮れ', '放課後', 'dusk', 'sunset',
              'twilight', 'after school')),
    ('warm', ('温暖', '日常', '午后', '温馨', '溫暖', '午後', '溫馨', '暖か', '穏やか', 'warm', 'cozy', 'everyday',
              'afternoon')),
)


def mood_key(text):
    t = str(text or '').lower()
    for mood, words in MOOD_WORDS:
        if re_any(t, *words):
            return mood
    return 'default'


def re_any(t, *ws):
    """True when any word occurs in t (ASCII words only at a word start)."""
    for w in ws:
        if w.isascii() and w[:1].isalpha():
            if re.search(r'\b' + re.escape(w.lower()), t.lower()):
                return True
        elif w in t:
            return True
    return False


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


def build_cg_prompt(body, kind, scene_text):
    mk = mood_key(scene_text)
    framing = {
        'event': 'medium shot, both characters clearly visible, clear body language',
        'item': 'close-up of the object, the object fills most of the frame, simple background',
        'memory': 'soft flashback feeling',
        'ending': 'one clean key visual, wide framing',
        'cutin': 'extreme close-up of a small detail, tight crop, simple background',
    }.get(kind, 'medium shot')
    return ('%s. %s. %s. %s. The player (the viewpoint character) only shows hands, shoulder or back, '
            'never the face. %s.' % (slim(body, 70), framing, STYLE_MOOD[mk], STYLE_BASE, NEGATIVE)), mk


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
        why.append('blurry')
    if highlight > 0.015:
        why.append('too_many_highlights')
    # Low-saturation images (rain / night / memories) naturally score low; only judge colourful ones.
    mean_sat = ImageStat.Stat(sat).mean[0]
    if colors < 14 and mean_sat > 70:
        why.append('colors_merged')
    # English codes joined by commas: a diagnostic string, never user-facing copy.
    return {'sharp': round(sharp), 'highlight': round(highlight * 100, 2), 'colors': colors, 'sat': round(mean_sat),
            'ok': not why, 'why': ','.join(why)}


def better(a, b):
    """Which of two image scores is better (passing first, then higher sharpness, then fewer highlights)."""
    if a['ok'] != b['ok']:
        return a if a['ok'] else b
    sa = a.get('sharp', 0) - a.get('highlight', 0) * 300
    sb = b.get('sharp', 0) - b.get('highlight', 0) * 300
    return a if sa >= sb else b
