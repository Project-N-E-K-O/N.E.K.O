# -*- coding: utf-8 -*-
"""S1 memory distillation: condense the current catgirl's persona / facts into a short text usable in a brief.

Read-only, never writes; reads only the **current catgirl**; standard library only.

Design notes (see docs/theater-gen-plan-20261122.md section 4, S1):
  - Scope: the relationship + master sections of memory/<current catgirl>/persona.json,
    plus the highest-importance entries from facts.json.
  - Keep only text (plus importance / entity for ranking),
    **dropping embedding / hash / id / timestamps / all internal counters**.
  - Privacy filter: phone numbers, emails, ID numbers, street addresses, etc. are all removed.
  - Length caps: memory_text <= max_chars, relationship_text <= 1500.
  - The catgirl name must come from the "current catgirl" in config/characters.json, and path traversal is rejected.

Single public function:
    build_memory_brief(catgirl_name, description, *, root=None,
                       max_chars=3000, max_facts=12, max_items_per_section=6)
        -> {"memory_text": str, "relationship_text": str, "sources": [...],
            "filtered": int, "truncated": bool}

For probes / unit tests, pass root pointing at a temp directory; the user's real memory is never read.
"""

from __future__ import annotations

import io
import json
import os
import re

# ---------------------------------------------------------------- 常量

RELATIONSHIP_MAX_CHARS = 1500
MAX_NAME_LEN = 64

# 隐私正则：命中即整条丢弃（不做局部脱敏，避免留下半截可识别信息）
PRIVATE_PATTERNS = (
    # 手机号：11 位，前后不接数字
    re.compile(r'(?<!\d)(?:1[3-9]\d{9})(?!\d)'),
    re.compile(r'(?<!\d)1[3-9]\d{1}[-‐\s]\d{4}[-‐\s]\d{4}(?!\d)'),
    # 邮箱
    re.compile(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}'),
    # 身份证（18 位 / 15 位）
    re.compile(r'(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])'
               r'(?:0[1-9]|[12]\d|3[01])\d{3}[0-9Xx](?!\d)'),
    re.compile(r'(?<!\d)[1-9]\d{4}(?:19|20)\d{2}(?:0[1-9]|1[0-2])'
               r'(?:0[1-9]|[12]\d|3[01])\d{3}(?!\d)'),
    # 银行卡 / 长数字串（>=12 位连续数字）
    re.compile(r'(?<!\d)\d{12,}(?!\d)'),
    # 门牌号：xx号xx室、x栋x单元xxx
    re.compile(r'\d+\s*(?:号楼|栋|单元|室|门牌)'),
    # 详细地址关键词
    re.compile(r'(?:身份证号?|护照号?|银行卡号?|家庭住址|详细地址|收货地址)'),
    # IP / 网址
    re.compile(r'\b(?:\d{1,3}\.){3}\d{1,3}\b'),
    re.compile(r'https?://'),
)

# 命名字段黑名单（绝不外传）
DROPPED_KEYS = frozenset({
    'embedding', 'embedding_text_sha256', 'embedding_model_id',
    'hash', 'id', 'source_id', 'version_history', 'merged_from_ids',
    'token_count', 'token_count_text_sha256', 'token_count_tokenizer',
    'last_refine_cluster_hash', 'last_refine_at',
    'created_at', 'event_start_at', 'event_end_at', 'event_when_raw',
    'recent_mentions', 'sub_zero_days', 'sub_zero_last_increment_date',
    'rein_last_signal_at', 'disp_last_signal_at', 'schema_version',
    'signal_processed', 'absorbed', 'last_refine_*',
})


class MemoryUnavailable(Exception):
    def __init__(self, code, detail=None):
        super().__init__(code)
        self.code = code
        self.detail = detail


# ---------------------------------------------------------------- 名字与路径

def safe_name(name):
    """Validate a catgirl name: reject empty, overlong, path traversal, and control characters."""
    if not isinstance(name, str):
        raise MemoryUnavailable('catgirl_name_invalid')
    value = name.strip()
    if not value:
        raise MemoryUnavailable('catgirl_name_invalid')
    if len(value) > MAX_NAME_LEN:
        raise MemoryUnavailable('catgirl_name_invalid', 'name too long')
    for bad in ('/', '\\', '..', '\x00', ':', '*', '?', '"', '<', '>', '|'):
        if bad in value:
            raise MemoryUnavailable('catgirl_name_invalid', 'illegal char %r' % bad)
    if value in ('.', '..'):
        raise MemoryUnavailable('catgirl_name_invalid')
    return value


def read_current_catgirl(root):
    """Read the "current catgirl" from config/characters.json; raise if missing."""
    path = os.path.join(root, 'config', 'characters.json')
    if not os.path.isfile(path):
        raise MemoryUnavailable('characters_config_missing', path)
    try:
        with io.open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except (IOError, OSError, ValueError) as e:
        raise MemoryUnavailable('characters_config_unreadable', str(e))
    name = (data or {}).get('当前猫娘')
    if not name:
        raise MemoryUnavailable('current_catgirl_unavailable')
    return safe_name(name)


def memory_dir(root, catgirl_name):
    """Return the absolute path of memory/<catgirl>/, re-checking that it stays inside the root."""
    name = safe_name(catgirl_name)
    base = os.path.abspath(os.path.join(root, 'memory'))
    target = os.path.abspath(os.path.join(base, name))
    if target != base and not target.startswith(base + os.sep):
        raise MemoryUnavailable('memory_path_escape', target)
    return target


# ---------------------------------------------------------------- 读取

def _load_json(path):
    if not os.path.isfile(path):
        return None
    try:
        with io.open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (IOError, OSError, ValueError):
        return None


def _is_private(text):
    """Treat the text as non-shareable if it matches any privacy regex."""
    for pattern in PRIVATE_PATTERNS:
        if pattern.search(text):
            return True
    return False


def _clean(text):
    if not isinstance(text, str):
        return ''
    value = re.sub(r'\s+', ' ', text).strip()
    return value


def _safe_item(raw, extra_keys=()):
    """Reduce a memory entry to {text, importance?, entity?}, dropping all internal fields."""
    if not isinstance(raw, dict):
        return None
    text = _clean(raw.get('text'))
    if not text:
        return None
    if _is_private(text):
        return None
    item = {'text': text}
    importance = raw.get('importance')
    if isinstance(importance, int) and not isinstance(importance, bool):
        item['importance'] = importance
    entity = _clean(raw.get('entity'))
    if entity:
        item['entity'] = entity
    for key in extra_keys:
        if key in raw and key not in item:
            value = raw.get(key)
            if isinstance(value, (str, int, float)) and not isinstance(value, bool):
                item[key] = value
    return item


def load_persona_sections(catgirl_dir):
    """Read the relationship / master sections of persona.json."""
    data = _load_json(os.path.join(catgirl_dir, 'persona.json')) or {}
    out = {}
    for section in ('relationship', 'master'):
        facts = ((data.get(section) or {}).get('facts') or [])
        items = []
        for raw in facts:
            item = _safe_item(raw)
            if item:
                items.append(item)
        out[section] = items
    return out


def load_facts(catgirl_dir, limit=400):
    """Read facts.json and take the top `limit` entries by importance descending (dropping all embeddings)."""
    data = _load_json(os.path.join(catgirl_dir, 'facts.json'))
    if not isinstance(data, list):
        return []
    items = []
    for raw in data[:limit]:
        item = _safe_item(raw, extra_keys=('tags',))
        if not item:
            continue
        tags = item.pop('tags', None)
        if isinstance(tags, list):
            item['tags'] = [t for t in tags if isinstance(t, str)][:4]
        items.append(item)
    return items


# ---------------------------------------------------------------- 关键词排序

def keywords_of(description):
    """Extract keywords from a description: 2-4 character sliding windows for Chinese, whole words for English/digits."""
    if not description:
        return []
    text = str(description)
    found = []
    for token in re.findall(r'[A-Za-z0-9]+', text):
        if len(token) >= 2:
            found.append(token.lower())
    # 中文：去掉标点后按 2 字滑窗，避免整句当关键词
    han = re.sub(r'[^\u4e00-\u9fff]', ' ', text)
    for run in han.split():
        if len(run) < 2:
            continue
        step = 2 if len(run) <= 8 else 3
        for i in range(0, len(run) - step + 1):
            found.append(run[i:i + step])
    # 去重保序
    seen = set()
    out = []
    for token in found:
        if token in seen:
            continue
        seen.add(token)
        out.append(token)
    return out[:40]


def score_item(item, keywords):
    text = item.get('text') or ''
    entity = item.get('entity') or ''
    tags = ' '.join(item.get('tags') or [])
    haystack = (text + ' ' + entity + ' ' + tags).lower()
    hits = sum(1 for kw in keywords if kw and kw in haystack)
    # importance 作为次要排序键（0-5）
    importance = item.get('importance') or 0
    return (hits, importance)


def rank(items, keywords):
    """Sort by (keyword hits, importance) descending; the stable sort keeps original order on ties."""
    indexed = list(enumerate(items))
    indexed.sort(key=lambda pair: (score_item(pair[1], keywords),
                                   -pair[0]), reverse=True)
    return [item for _, item in indexed]


# ---------------------------------------------------------------- 组装

def _join_capped(items, prefix, max_chars):
    """Append entries to prefix, truncating at entry boundaries once max_chars is exceeded."""
    lines = []
    used = len(prefix)
    for item in items:
        text = item.get('text') if isinstance(item, dict) else str(item)
        line = '· ' + text
        if used + len(line) + 1 > max_chars:
            break
        lines.append(line)
        used += len(line) + 1
    body = prefix + ('\n'.join(lines) if lines else '')
    return body[:max_chars], len(lines)


def build_memory_brief(catgirl_name, description, *, root=None,
                       max_chars=3000, max_facts=12,
                       max_items_per_section=6, facts_limit=400):
    """Distill the current catgirl's usable memories.

    Returns a dict:
        memory_text        memory paragraph for the brief (<= max_chars)
        relationship_text  relationship paragraph for setup.relationship (<= 1500)
        sources            list of source keys (no body text, for acceptance checks)
        filtered           number of entries removed by the privacy filter
        truncated          whether any truncation happened
    """
    if root is None:
        raise MemoryUnavailable('storage_root_required')
    name = safe_name(catgirl_name)
    catgirl_dir = memory_dir(root, name)
    if not os.path.isdir(catgirl_dir):
        raise MemoryUnavailable('memory_dir_missing', catgirl_dir)

    keywords = keywords_of(description)
    persona = load_persona_sections(catgirl_dir)
    facts = load_facts(catgirl_dir, limit=facts_limit)

    raw_relationship = len(persona['relationship'])
    raw_master = len(persona['master'])
    raw_facts = len(facts)

    rel_items = persona['relationship'][:max_items_per_section]
    master_items = persona['master'][:max_items_per_section]
    ranked_facts = rank(facts, keywords)
    # 关键词命中的优先，其次 importance 高的
    fact_items = ranked_facts[:max_facts]

    filtered = _count_private(catgirl_dir)

    # --- relationship 段落 ---
    rel_prefix = '与玩家之间的关系：\n'
    relationship_text, rel_lines = _join_capped(
        rel_items, rel_prefix, RELATIONSHIP_MAX_CHARS)

    # --- memory 段落 ---
    sections = []
    truncated = False

    def add_section(title, items_):
        nonlocal truncated
        if not items_:
            return
        lines = []
        for item in items_:
            lines.append('· ' + item['text'])
        sections.append((title, lines))

    add_section('关于玩家（已知事实）', master_items)
    add_section('与玩家之间的关系', rel_items)
    add_section('与此情此景可能相关的重要记忆', fact_items[:max_facts])

    body_parts = []
    budget = max_chars
    for title, lines in sections:
        header = title + '：\n'
        if budget <= len(header):
            truncated = True
            break
        chunk = header
        for line in lines:
            if len(chunk) + len(line) + 1 > budget:
                truncated = True
                break
            chunk += line + '\n'
        body_parts.append(chunk.rstrip('\n'))
        budget -= len(chunk)

    memory_text = '\n\n'.join(body_parts)
    if len(memory_text) > max_chars:
        memory_text = memory_text[:max_chars]
        truncated = True

    sources = []
    if master_items:
        sources.append('persona.master[%d]' % len(master_items))
    if rel_items:
        sources.append('persona.relationship[%d]' % len(rel_items))
    if fact_items:
        sources.append('facts.top[%d]' % len(fact_items))
    sources.append('keywords[%d]' % len(keywords))

    return {
        'catgirl_name': name,
        'memory_text': memory_text,
        'relationship_text': relationship_text,
        'sources': sources,
        'filtered': filtered,
        'truncated': truncated,
        'counts': {
            'master_raw': raw_master,
            'relationship_raw': raw_relationship,
            'facts_raw': raw_facts,
            'master_used': len(master_items),
            'relationship_used': len(rel_items),
            'facts_used': len(fact_items),
        },
    }


def _count_private(catgirl_dir):
    """Count raw entries removed by the privacy filter (count only, no content)."""
    total = 0
    persona = _load_json(os.path.join(catgirl_dir, 'persona.json')) or {}
    for section in ('relationship', 'master', 'neko'):
        for raw in ((persona.get(section) or {}).get('facts') or []):
            if isinstance(raw, dict):
                text = _clean(raw.get('text'))
                if text and _is_private(text):
                    total += 1
    facts = _load_json(os.path.join(catgirl_dir, 'facts.json'))
    if isinstance(facts, list):
        for raw in facts[:400]:
            if isinstance(raw, dict):
                text = _clean(raw.get('text'))
                if text and _is_private(text):
                    total += 1
    return total


def main(argv=None):
    """Command-line preview (reads only the current catgirl by default; use --root for an isolated test root)."""
    import argparse
    ap = argparse.ArgumentParser(description='提炼当前猫娘的可用记忆')
    ap.add_argument('description', nargs='?', default='', help='用户描述')
    ap.add_argument('--root', default=os.environ.get('NEKO_GAL_USER_ROOT') or '.')
    ap.add_argument('--max-chars', type=int, default=3000)
    ap.add_argument('--quiet', action='store_true')
    args = ap.parse_args(argv)

    try:
        name = read_current_catgirl(args.root)
        result = build_memory_brief(name, args.description, root=args.root,
                                    max_chars=args.max_chars)
    except MemoryUnavailable as e:
        import sys
        sys.stderr.write('{"error": %r, "detail": %r}\n' % (e.code, e.detail))
        return 2

    counts = dict(result['counts'])
    summary = {
        'catgirl_name': result['catgirl_name'],
        'memory_text_len': len(result['memory_text']),
        'relationship_text_len': len(result['relationship_text']),
        'sources': result['sources'],
        'counts': counts,
        'filtered': result['filtered'],
        'truncated': result['truncated'],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    return 0


if __name__ == '__main__':
    import sys
    sys.exit(main())
