# -*- coding: utf-8 -*-
"""动作库的文本匹配（A3 共用核心）。

给一段中文描写（或一整句台词），用动作库的 tags 做**最长优先**匹配，
返回动作 id 序列。既供 pkg2vn 转换器使用，也是 B3「一句话预览」本地路径的
同一套规则（WP-B 可以照这份逻辑移植到 JS，或直接调用同一份数据）。

规则：
  1. 把输入按标点切成小段；
  2. 每段里扫描所有动作的 tags，记录命中位置与长度；
  3. 按「长 tag 优先、靠前优先」贪心选取，不重复覆盖同一位置；
  4. 同一动作在一段里只保留一次；
  5. 结果按在原文中出现的先后排序。

无副作用、纯函数，便于单元测试。
"""

from __future__ import annotations

import io
import json
import re

# 句读分隔
SPLIT_RE = re.compile(r'[，。！？；：、\u2026\s]+')

# 引号内容（台词）
QUOTE_RE = re.compile(r'[「『"“"]([^」』"”"]+)[」』"”"]')


class ActionMatcher(object):
    """动作标签匹配器。"""

    def __init__(self, library):
        self.actions = library.get('actions') or []
        self.by_id = {a['id']: a for a in self.actions}
        # (tag, action_id, 额外权重)  —— 长 tag 权重高
        self.index = []
        for action in self.actions:
            weight = _category_weight(action.get('category'))
            # 特异性加成：id 段数多 => 更具体。
            # 注意：**不要**用 tag 数量做惩罚 —— 早先版本用 (4 - tag_count)，
            # 当 tag 多于 4 个时会变成负数，把 tag 丰富的动作系统性压低
            # （例如 gest.think 有 8 个 tag 时权重被扣成负值）。
            id_depth = len(action['id'].split('.')) - 2
            specificity = id_depth * 0.8
            for tag in (action.get('tags') or []):
                if tag:
                    self.index.append((tag, action['id'], weight + specificity))
        # 长 tag 优先
        self.index.sort(key=lambda x: (-len(x[0]), -x[2]))

        # 统计每个 tag 被多少个动作共用（用于共现裁决）
        owners = {}
        for tag, aid, _w in self.index:
            owners.setdefault(tag, set()).add(aid)
        self.tag_owners = owners
        # 共享标签：被 2 个及以上动作使用的 tag
        self.shared_tags = {t for t, ids in owners.items() if len(ids) > 1}

    # ---- 主接口 ----
    def match(self, text, max_actions=4):
        """返回 [{id, tag, at}]，按位置升序。"""
        if not text:
            return []
        segments = [s for s in SPLIT_RE.split(str(text)) if s]
        chosen = []
        for seg in segments:
            hits = self._match_segment(seg)
            chosen.extend(hits)
        # 全局去重（同一动作只留第一次出现）
        seen = set()
        out = []
        for hit in sorted(chosen, key=lambda h: h['at']):
            if hit['id'] in seen:
                continue
            seen.add(hit['id'])
            out.append(hit)
            if len(out) >= max_actions:
                break
        return out

    def ids(self, text, max_actions=4):
        return [h['id'] for h in self.match(text, max_actions)]

    def best(self, text):
        """只取最匹配的一个动作 id（用于节点级默认动作）。"""
        got = self.match(text, max_actions=1)
        return got[0]['id'] if got else None

    # ---- 段落内匹配 ----
    def _match_segment(self, seg):
        """先给每个动作算「本段命中总覆盖长度」，按 覆盖长度*权重 排序后贪心占位。

        这样「害羞地转过身去」里 turn_away 命中「害羞」+「转身」（4 字）
        会胜过 shy.basic 只命中「害羞」（2 字）。
        """
        # 1) 收集每个动作在本段的所有 tag 命中位置
        per_action = {}
        for tag, aid, weight in self.index:
            start = seg.find(tag)
            while start != -1:
                per_action.setdefault(aid, []).append(
                    (start, start + len(tag), tag, weight))
                start = seg.find(tag, start + 1)

        # 2) 打分：覆盖总长度 * 权重，长 tag 额外加成
        scored = []
        for aid, spans in per_action.items():
            spans.sort()
            # 去重叠，取互不覆盖的集合以算真实覆盖长度
            picked = []
            last_end = -1
            for sp in spans:
                if sp[0] >= last_end:
                    picked.append(sp)
                    last_end = sp[1]
            covered = sum(e - s for s, e, _t, _w in picked)
            if not covered:
                continue
            weight = picked[0][3]

            # ---- 共享标签共现裁决 ----
            # 若该动作命中的标签里有「被多个动作共用」的，且该动作在**本句**
            # 只命中了这一个标签、没有其他**非共享**标签佐证，则视为弱证据，
            # 大幅降权。这样「狐疑地瞟了我一眼」里 side_glance（另有"狐疑"？
            # 不对 —— 用"斜眼/侧头"等）胜过仅靠共享"瞟"命中的 peek_back。
            supported = self._support_score(aid, seg, picked)
            score = covered * (1 + weight * 0.25) * supported
            scored.append({'id': aid, 'score': score, 'supported': supported,
                           'spans': picked, 'at': picked[0][0]})

        # 3) 按分数降序贪心占位（避免两个动作抢同一段文字）
        scored.sort(key=lambda x: (-x['score'], x['at']))
        taken = [False] * len(seg)
        hits = []
        for item in scored:
            free = [sp for sp in item['spans']
                    if not any(taken[sp[0]:sp[1]])]
            if not free:
                continue
            for s0, e0, _t, _w in free:
                for i in range(s0, e0):
                    taken[i] = True
            hits.append({'id': item['id'], 'tag': free[0][2],
                         'at': free[0][0], 'weight': item['score']})
        return hits


    def _support_score(self, aid, seg, picked):
        """共享标签的支撑度：1.0 = 有独立证据，0.45 = 只靠共享标签。"""
        action = self.by_id.get(aid) or {}
        tags = [t for t in (action.get('tags') or []) if t]
        hit_tags = [sp[2] for sp in picked]
        independent = [t for t in hit_tags if t not in self.shared_tags]
        if independent:
            return 1.0
        # 只命中了共享标签：看这个动作是否还有别的标签也在句中出现
        extra = 0
        for t in tags:
            if t in hit_tags:
                continue
            if seg.find(t) >= 0:
                extra += 1
        if extra:
            return 1.0
        return 0.45


def _category_weight(category):
    """情绪/姿态类更具体，优先于纯表情。"""
    return {
        'stage': 5, 'emo': 4, 'pose': 4, 'gest': 3, 'react': 3,
        'look': 2, 'idle': 1, 'expr': 0,
    }.get(category, 0)


def extract_say_and_action_text(text):
    """把一句话拆成 (台词, 动作描写)。

    引号里的内容当台词；引号外当动作描写。
    没有引号时全部当动作描写，台词为空。
    """
    if not text:
        return '', ''
    quoted = QUOTE_RE.findall(text)
    say = ' '.join(q.strip() for q in quoted if q.strip())
    rest = QUOTE_RE.sub(' ', text)
    rest = re.sub(r'\s+', ' ', rest).strip()
    return say, rest


def load_library(path):
    with io.open(path, 'r', encoding='utf-8') as f:
        return json.load(f)


def default_library_path():
    import gal_paths  # M45
    return gal_paths.ACTIONS_LIB
