# -*- coding: utf-8 -*-
"""M5 story graph generation: one sentence -> a long script with branches / side routes / multiple endings, grounded in character memories.

Mixed into gen_service.GenService (StoryGenMixin); not run standalone.

Flow (each step is one model call; when no model is available the whole thing uses local templates):
  (1) plan     -- read the current catgirl's memory summary (gen_memory, read-only, redacted) -> have the model first list "usable memory hooks",
                then give the story graph outline: nodes, which connects to which, which choice leads where, which are side routes, how many endings,
                and for each node which memory to use, what to foreshadow, and where to pay it off.
  (2) write    -- write dialogue node by node from the outline (4-6 nodes batched per call to limit total calls).
  (3) sanitize -- validate the whole graph: dangling jumps, self-loops, unreachable nodes, ending count, choice count; repair uniformly.

Length determines scale, not sentence length:
  short   3-5 nodes, 1 choice point, 2 endings                                   ~ 2 calls
  medium  6-9 nodes, 2-3 choice points, 1 side route, 3 endings                  ~ 3 calls
  long    10-15 nodes, 4+ choice points, 2 side routes, 4 endings (incl. a true ending gated by affection) ~ 4-5 calls

Expansion (without rewriting the whole script):
  expand  {story, node_id, mode}  mode = branch  (add a new choice and branch after the node)
                                         chapter (insert an optional chapter after the node, returning to the original route afterwards)
                                         ending  (add a new ending branch to the node)
                                         deepen  (write the node longer and richer, keeping its entries/exits unchanged)
"""

from __future__ import annotations

import json
import re

LENGTHS = {
    # per_batch：每次写台词的调用最多写几个节点（越少越不容易被输出上限截断）
    'short': {'nodes': '3-5', 'choices': '1', 'side': 0, 'endings': 2, 'beats': '5-8', 'per_batch': 4},
    'medium': {'nodes': '6-9', 'choices': '2-3', 'side': 1, 'endings': 3, 'beats': '6-10', 'per_batch': 3},
    'long': {'nodes': '10-15', 'choices': '4-5', 'side': 2, 'endings': 4, 'beats': '6-12', 'per_batch': 3},
}
# M22：step-3.5-flash 这类推理模型会把输出预算的大部分花在 reasoning 上，
# 正文只占一小部分。实测短篇大纲给 2500 时正文直接被截成空、给 4000 仍被截，
# 8192 才稳定写完（2026-11-25）。输出上限就取服务的 max_output_tokens。
PLAN_TOKENS = {'short': 8192, 'medium': 8192, 'long': 8192}
WRITE_TOKENS = 8192
# M22：扩写/改写也是同一个推理模型，预算同理
EXPAND_TOKENS = 8192
# M41：自由对话——大纲里挑 1-3 个节点在末尾留给玩家自己说话（前端弹输入框，她按 talk.goal 现场回应）
TALK_RULE = ('自由对话：挑 2-3 个情感关键的非结局节点写 talk，这一节台词演完后玩家可以自己打字跟她聊；'
             'talk.goal 写这一段她心里在意 / 想要什么（她回应时的方向），talk.hint 写给玩家的一句提示（例如「问问她为什么不开心」），'
             'talk.turns 写最多聊几轮（2-4）。其余节点不要写 talk。\n')
RETRIES = 2          # 每一步失败后最多再试几次
MAX_CALLS = 14       # 单次生成的调用上限（额度保护）


class StepFailed(Exception):
    def __init__(self, step, reason):
        super().__init__('%s: %s' % (step, reason))
        self.step = step
        self.reason = reason


def repair_json(text):
    """Best-effort repair of truncated or noisy JSON into something parseable: strip code fences, cut to the last complete object, close brackets.
    Returns (obj, repaired: bool); raises ValueError if it cannot be parsed at all."""
    t = (text or '').strip()
    if t.startswith('```'):
        t = t.strip('`')
        t = t[t.find('{'):] if '{' in t else t
    try:
        return json.loads(t), False
    except ValueError:
        pass
    start = t.find('{')
    if start < 0:
        raise ValueError('no_json')
    t = t[start:]
    # 逐字符扫描，记录每个「对象 / 数组闭合」后的位置与当时的括号栈
    stack, in_str, esc, cut_points = [], False, False, []
    for i, ch in enumerate(t):
        if in_str:
            if esc:
                esc = False
            elif ch == '\\':
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in '{[':
            stack.append(ch)
        elif ch in '}]':
            if stack:
                stack.pop()
            cut_points.append((i + 1, list(stack)))
    for pos, st in reversed(cut_points):
        frag = t[:pos].rstrip().rstrip(',')
        closing = ''.join('}' if c == '{' else ']' for c in reversed(st))
        try:
            return json.loads(frag + closing), True
        except ValueError:
            continue
    raise ValueError('unrepairable_json')
ENDING_TYPES = ('true', 'good', 'normal', 'bad')
ID_RE = re.compile(r'[^A-Za-z0-9_]')


# M11：GAL 插图（CG）规则。插图存在的意义是「立绘做不到」或「必须让玩家看清」的那一刻，
# 必须有前因（上一句把它引出来）和后果（插图期间的台词在说这件事）。
CG_KINDS = ('event', 'item', 'memory', 'ending', 'cutin')
CG_RULES = (
    'cg（插图）是这部 GAL 的画面重点，要写足：\n'
    '  · 每个节点至少 1 张：节点的高潮 / 转折那一句出 event 或 memory 整幅插图；\n'
    '  · 每个节点再加 1-2 个 cutin 特写或 item 道具特写：值得看清的细节（攥紧的手、勾住衣角的手指、她低头时的睫毛、'
    '屏幕上的一行字、递过来的东西、落在肩上的花瓣）；\n'
    '  · 结局节点最后一两句必须有 ending 结局一枚绘；\n'
    '  · 每个节点最多 2 张整幅插图 + 2 个特写，两张图之间至少隔 2 句。\n'
    '  event 事件CG：立绘做不到的身体动作或两人互动——牵手、拥抱、递伞、并肩走、背影、蹲下、坐下、跑过来、靠在肩上、'
    '写字、捧着东西、两人肢体接触；台词或旁白写到这些就出 event，不要让立绘硬演。CG 停留期间她的表情变化会自动做成同一张图的差分。\n'
    '  item 道具特写：剧情关键物品——信、照片、手机上的消息、礼物、伏笔里的东西；前面要先提到它。\n'
    '  memory 回忆插图：台词进入回忆时画回忆里的具体场面。\n'
    '  ending 结局一枚绘：结局的定格画面。\n'
    '  cutin 特写插入：画面一角的小框，立绘不退场，hold 只用 1-2。\n'
    '  show：中文一句话写画面里有什么（谁、在做什么、什么东西、在哪里），必须和这一句说的事一致。\n'
    '  because：中文一句话写为什么此刻出图，引用上一句或前面的伏笔。\n'
    '  hold：插图停留几句（1-4），这几句要接着在说图里的事。节点第一句不能出图（没有前因），结局一枚绘除外。\n'
)


# M35：模型常写的列表外情绪 → 导演层认识的最接近的一个（同 vn-director 的中文近义词表）
EMOTION_NEAR = {
    'nervous': 'flustered', 'anxious': 'flustered', 'worried': 'afraid', 'scared': 'afraid', 'fear': 'afraid',
    'panic': 'flustered', 'relieved': 'tender', 'relief': 'tender', 'cry_relief': 'tearful', 'crying': 'tearful',
    'cry': 'tearful', 'teary': 'tearful', 'nostalgia': 'lonely', 'nostalgic': 'lonely', 'wistful': 'lonely',
    'melancholy': 'sad', 'upset': 'sad', 'hurt': 'pained', 'disappointed': 'sad', 'guilty': 'sad', 'sorry': 'sad',
    'joy': 'happy', 'joyful': 'happy', 'cheerful': 'happy', 'excited': 'sparkle', 'excitement': 'sparkle',
    'hopeful': 'sparkle', 'grateful': 'tender', 'warm': 'tender', 'gentle': 'tender', 'soft': 'tender', 'love': 'tender',
    'loving': 'tender', 'affectionate': 'tender', 'calm': 'neutral', 'serious': 'determined', 'resolute': 'determined',
    'resolve': 'determined', 'proud': 'smug', 'teasing': 'smug', 'playful': 'smug', 'mischievous': 'smug',
    'annoyed': 'pout', 'sulky': 'pout', 'jealous': 'pout', 'mad': 'angry', 'frustrated': 'angry',
    'blush': 'shy', 'blushing': 'shy', 'bashful': 'shy', 'confused': 'thinking', 'curious': 'thinking',
    'pensive': 'thinking', 'shocked': 'surprised', 'shock': 'surprised', 'amazed': 'surprised', 'tired': 'sleepy',
    'embarrassing': 'embarrassed', 'awkwardness': 'awkward', 'speechless': 'speechless', 'giggle': 'laugh', 'laughing': 'laugh',
}


def clean_cg(cg, beat_index, is_ending):
    """Validate one CG; returns (None, reason) if invalid."""
    if not isinstance(cg, dict):
        return None, None
    kind = cg.get('kind')
    show = str(cg.get('show') or '').strip()[:120]
    because = str(cg.get('because') or '').strip()[:120]
    if kind not in CG_KINDS:
        return None, '插图类型「%s」无效' % kind
    if not show or not because:
        return None, '插图缺少画面或出图理由'
    if kind == 'ending' and not is_ending:
        kind = 'event'
    if beat_index == 0 and kind != 'ending':
        return None, '插图放在节点第一句，没有前因'
    try:
        hold = int(cg.get('hold') or 2)
    except (TypeError, ValueError):
        hold = 2
    out = {'kind': kind, 'show': show, 'because': because, 'hold': max(1, min(4, hold))}
    for k in ('url', 'prompt'):   # M12：后台单独重生成 / 改过提示词的插图
        if cg.get(k):
            out[k] = str(cg.get(k))[:1500]
    return out, None


def _sid(v, fallback):
    s = ID_RE.sub('', str(v or ''))[:24]
    return s or fallback


class StoryGenMixin(object):
    """Requires the host to provide: _call_real_model / _action_matcher / authoring_names / root / log /
    SCRIPT_EMOTIONS / _model_config / _profile_captured / capture_user_profile / fake_model / allow_model_calls."""

    STORY_EMOTIONS = ('neutral', 'happy', 'laugh', 'surprised', 'shy', 'sad', 'pout',
                      'speechless', 'flustered', 'sparkle', 'afraid', 'tearful', 'determined',
                      'tender', 'smug', 'lonely', 'angry', 'embarrassed', 'pained', 'sleepy',
                      'dizzy', 'awkward', 'thinking')

    # ------------------------------------------------------------------ 记忆
    def story_memory(self, text, max_chars=1600):
        """Memory summary of the current catgirl (read-only, privacy-filtered). Returns (memory_text, relationship_text, sources).
        The body only goes into prompts, never into logs or responses."""
        try:
            import gen_memory
            name = gen_memory.read_current_catgirl(self.root)
            built = gen_memory.build_memory_brief(name, text, root=self.root, max_chars=max_chars)
            return (built.get('memory_text') or '', built.get('relationship_text') or '',
                    list(built.get('sources') or []))
        except Exception as e:
            self.log('story memory skipped: %s' % type(e).__name__)
            return '', '', []

    def _ready_for_model(self):
        if self.fake_model or not self.allow_model_calls:
            return 'model_calls_disabled'
        if self._model_config is None and not self._profile_captured:
            self.capture_user_profile()
        if self._model_config is None:
            return 'model_not_configured'
        return None

    def _json_call(self, system, user, operation, max_tokens, budget=None, retries=RETRIES):
        """Call the model and get JSON back. Retries on failure (network, truncation, bad JSON); on truncation the second attempt raises the output limit.
        budget: {'calls': n, 'log': [...]}, used to count calls and record each step."""
        last = 'unknown'
        tokens = max_tokens
        for attempt in range(retries + 1):
            if budget is not None:
                if budget['calls'] >= MAX_CALLS:
                    raise StepFailed(operation, 'call_budget_exceeded')
                budget['calls'] += 1
            try:
                reply = self._call_real_model(
                    [{'role': 'system', 'content': system}, {'role': 'user', 'content': user}],
                    operation=operation, max_tokens=tokens,
                    response_format={'type': 'json_object'},
                    thinking={'type': 'disabled'})
            except Exception as e:
                last = str(e)[:60] or type(e).__name__
                self.log('%s attempt %d failed: %s' % (operation, attempt + 1, last))
                if budget is not None:
                    budget['log'].append({'step': operation, 'attempt': attempt + 1, 'ok': False, 'reason': last})
                # M22：451 是上游内容审核（censorship_blocked），原样重发同一段提示词只会
                # 再被拦两次、白等一倍时间。立刻上抛，由调用方决定怎么降级（例如去掉记忆重来）。
                if '451' in last or 'censorship' in last.lower():
                    raise StepFailed(operation, 'model_censored')
                continue
            content = getattr(reply, 'content', reply) or ''
            truncated = getattr(reply, 'finish_reason', None) == 'length'
            try:
                data, repaired = repair_json(content)
            except ValueError as e:
                last = 'truncated' if truncated else str(e)
                self.log('%s attempt %d bad json (%s)' % (operation, attempt + 1, last))
                if budget is not None:
                    budget['log'].append({'step': operation, 'attempt': attempt + 1, 'ok': False, 'reason': last})
                if truncated:
                    tokens = min(int(tokens * 1.6), self.max_output_tokens)
                continue
            if budget is not None:
                budget['log'].append({'step': operation, 'attempt': attempt + 1, 'ok': True,
                                      'repaired': repaired or truncated})
                if budget.get('progress'):
                    budget['progress'](operation)
            return data
        raise StepFailed(operation, last)

    def _action_catalogue(self):
        matcher = self._action_matcher()
        if matcher is None:
            return matcher, ''
        return matcher, ', '.join('%s(%s)' % (a['id'], a.get('name')) for a in matcher.actions)

    # ------------------------------------------------------------------ 生成
    def story(self, payload):
        """POST /theater-gen/story  {text, length?, use_memory?, use_ai?}

        Returns {ok, source: ai|template, story, plan_notes, memory_used, calls, repairs}
        """
        payload = payload or {}
        text = str(payload.get('text') or '').strip()
        if not text:
            return 400, {'ok': False, 'reason': 'text_required'}
        if len(text) > 4000:
            return 400, {'ok': False, 'reason': 'text_too_long'}
        length = str(payload.get('length') or 'medium')
        if length not in LENGTHS:
            return 400, {'ok': False, 'reason': 'length_invalid'}
        use_memory = payload.get('use_memory', True) is not False

        reason = None
        if payload.get('use_ai'):
            reason = self._ready_for_model()
            if not reason:
                detail = None
                try:
                    result = self._story_with_model(text, length, use_memory, talk=payload.get('talk') is True)
                    if result['story'].get('nodes'):
                        result.update({'ok': True, 'source': 'ai'})
                        return 200, result
                    reason = 'model_empty_story'
                    detail = result.get('steps')
                except StepFailed as e:
                    self.log('story failed at %s: %s' % (e.step, e.reason))
                    reason = 'model_failed'
                    detail = {'step': e.step, 'reason': e.reason}
                except Exception as e:
                    self.log('story fallback to template: %s' % type(e).__name__)
                    reason = 'model_failed'
                    detail = {'step': 'internal', 'reason': type(e).__name__}
                tpl, score = self._pick_template(text)
                if tpl:
                    return 200, {'ok': True, 'source': 'template', 'story': tpl, 'matched': score > 0,
                                 'fallback_reason': reason, 'fallback_detail': detail, 'calls': 0,
                                 'repairs': [], 'plan_notes': [], 'memory_used': []}
        else:
            reason = 'ai_not_requested'

        tpl, score = self._pick_template(text)
        if not tpl:
            return 503, {'ok': False, 'reason': 'no_templates'}
        return 200, {'ok': True, 'source': 'template', 'story': tpl, 'matched': score > 0,
                     'fallback_reason': reason, 'calls': 0, 'repairs': [], 'plan_notes': [],
                     'memory_used': []}

    def _story_with_model(self, text, length, use_memory, talk=False):
        L = LENGTHS[length]
        names = self.authoring_names()
        heroine = names.get('catgirl_name') or '她'
        player = names.get('player_name') or '我'
        memory_text, relationship_text, sources = ('', '', [])
        if use_memory:
            memory_text, relationship_text, sources = self.story_memory(text)
        matcher, actions = self._action_catalogue()
        budget = {'calls': 0, 'log': [], 'progress': getattr(self, '_story_progress_cb', None)}

        # ---- ① 大纲 ----
        sys_plan = (
            '你是视觉小说（GAL）的剧情策划。根据用户的一句话，策划一张有分支的剧情图。\n'
            '主角：heroine=%s（女主，唯一有立绘）；player=%s（玩家，只有台词）。最多再加 1 个配角（只有名牌）。\n'
            '规模：%s 个节点；%s 个选项点；%d 条可选支线（optional=true，走完回到主线）；%d 个结局'
            '（类型从 true/good/normal/bad 里选，long 必须有 true，且 true 结局只能通过好感路由 route 到达）。\n'
            '记忆是本作的核心：先从「人物记忆」里挑出 2-5 条能用的记忆钩子（只写短语，不要照抄隐私细节），'
            '然后让它们成为分支的理由和伏笔——比如某个选项之所以存在，是因为她记得某件事；'
            '前面埋下的伏笔要在后面的节点或结局里回收。没有可用记忆时就按用户的话设计。\n'
            '选项要导向真正不同的结果，不要只是换一句台词。选项可以带 effects：affection（-2..+3）或 flag（短英文）。\n'
            '节点 id 用短英文。每个节点写清楚：title、setting（地点）、time、weather、mood'
            '（日常/温暖/伤感/甜蜜/紧张/回忆/安静/寂寞）、summary（这一节发生什么，一句话）、memory（用到的记忆钩子，可空）、'
            'foreshadow（埋的伏笔或回收的伏笔，可空），以及 next 或 choices 或 route 或 ending 之一。\n'
            '%s'
            '只输出 JSON：{"title":"","hooks":["记忆钩子"],"cast":[...],"start":"id","nodes":[{"id":"","title":"",'
            '"setting":"","time":"","weather":"","mood":"","summary":"","memory":"","foreshadow":"","optional":false,'
            '"talk":{"goal":"","hint":"","turns":3},'
            '"next":"","choices":[{"text":"","goto":"","effects":{"affection":1,"flag":""},"optional":false,"memory":""}],'
            '"route":[{"if":{"affection":">=3"},"goto":""},{"goto":""}],"ending":{"type":"good","title":""}}]}'
        ) % (heroine, player, L['nodes'], L['choices'], L['side'], L['endings'], TALK_RULE if talk else '')
        if not talk:
            sys_plan = sys_plan.replace('"talk":{"goal":"","hint":"","turns":3},', '')
        user_plan = '用户的一句话：%s\n\n人物记忆（%s 的）：\n%s\n\n关系：\n%s' % (
            text, heroine, memory_text or '（无）', relationship_text or '（无）')
        # M22：记忆里可能有上游审核不接受的内容，带记忆的请求会整条被 451 拒绝。
        # 遇到就自动去掉记忆重来一次——剧本照写，只是不带记忆钩子。
        memory_dropped = False
        try:
            plan = self._json_call(sys_plan, user_plan, 'story_plan',
                                   PLAN_TOKENS.get(length, 4000), budget)
        except StepFailed as e:
            if e.reason != 'model_censored' or not (memory_text or relationship_text):
                raise
            self.log('story_plan censored with memory; retrying without memory')
            memory_text, relationship_text, sources = '', '', []
            memory_dropped = True
            user_plan = '用户的一句话：%s\n\n人物记忆（%s 的）：\n（无）\n\n关系：\n（无）' % (text, heroine)
            plan = self._json_call(sys_plan, user_plan, 'story_plan',
                                   PLAN_TOKENS.get(length, 4000), budget)
        skeleton = self.sanitize_story(plan, matcher, require_beats=False)[0]
        if not skeleton['nodes']:
            return {'story': skeleton, 'calls': budget['calls'], 'repairs': ['大纲为空'], 'plan_notes': [],
                    'memory_used': [], 'memory_dropped': memory_dropped, 'steps': budget['log']}

        # ---- ② 逐批写台词 ----
        node_list = skeleton['nodes']
        size = max(1, L['per_batch'])
        outline = json.dumps([{k: n.get(k) for k in ('id', 'title', 'summary', 'memory', 'foreshadow',
                                                      'mood', 'next', 'choices', 'route', 'ending', 'optional')
                               if n.get(k)} for n in node_list], ensure_ascii=False)
        written = {}
        queue = [node_list[i:i + size] for i in range(0, len(node_list), size)]
        if budget.get('progress'):
            budget['progress']('plan_done', total=len(node_list))
        failed_nodes = []
        while queue:
            part = queue.pop(0)
            sys_write = (
                '你是视觉小说（GAL）编剧。按大纲为指定节点写台词，每个节点 %s 句。\n'
                '角色：heroine=%s；player=%s；没有说话人的叙述写成旁白 who=null。\n'
                '每句 heroine 台词必须给 emotion，只能是：%s。\n'
                'heroine 的 text 只写她说出口的话；表情、动作、神态描写要么单独写成旁白 who=null，要么放进全角括号（），不要写在台词里。\n'
                'action 可选，只能从动作库选 id。每个节点最多一句 peak=true（情绪最高点，通常是该节点的转折或回收伏笔的那句）。\n'
                '要用到大纲里的记忆钩子和伏笔：台词里自然地提起，而不是直接复述。台词口语化、有画面感，像真正的 GAL。\n'
                '不要改动节点的出口（choices / next / route / ending）。\n'
                '%s'
                '只输出 JSON：{"nodes":[{"id":"","beats":[{"who":"heroine|player|null|配角id","text":"","emotion":"","action":"","peak":false,'
                '"cg":null}]}]}，需要插图的那句把 cg 写成 {"kind":"event|memory|ending|cutin|item","show":"","because":"","hold":2}；'
                '再检查一遍：每个节点至少一张 event/memory 整幅插图 + 一个 cutin/item 特写'
            ) % (L['beats'], heroine, player, ', '.join(self.STORY_EMOTIONS), CG_RULES)
            user_write = '整体大纲：%s\n\n请写这些节点：%s\n\n动作库：%s' % (
                outline, ', '.join(n['id'] for n in part), actions or '（无）')
            try:
                data = self._json_call(sys_write, user_write, 'story_write', WRITE_TOKENS, budget,
                                       retries=1 if len(part) > 1 else RETRIES)
                got = 0
                for n in (data.get('nodes') or []):
                    if isinstance(n, dict) and n.get('id') and n.get('beats'):
                        written[_sid(n['id'], '')] = n.get('beats')
                        got += 1
                missing = [n for n in part if n['id'] not in written]
                if missing and got:
                    queue.insert(0, missing)          # 这批里漏写的节点单独再写一次
                elif missing:
                    failed_nodes.extend(n['id'] for n in missing)
            except StepFailed as e:
                if e.reason == 'model_censored':
                    # M22：大纲里的记忆钩子被审核挡了。去掉记忆/伏笔字段重写这一批，
                    # 提示词也跟着去掉「要用记忆钩子」那条要求，否则模型会照着写却无据可依。
                    self.log('story_write censored; retrying without memory fields')
                    bare = json.dumps([{k: n.get(k) for k in ('id', 'title', 'summary', 'mood',
                                                              'next', 'choices', 'route', 'ending', 'optional')
                                        if n.get(k)} for n in part], ensure_ascii=False)
                    sys_write_bare = sys_write.replace(
                        '要用到大纲里的记忆钩子和伏笔：台词里自然地提起，而不是直接复述。', '')
                    try:
                        data = self._json_call(
                            sys_write_bare,
                            '整体大纲：%s\n\n请写这些节点：%s\n\n动作库：%s' % (
                                bare, ', '.join(n['id'] for n in part), actions or '（无）'),
                            'story_write', WRITE_TOKENS, budget, retries=1)
                        for n in (data.get('nodes') or []):
                            if isinstance(n, dict) and n.get('id') and n.get('beats'):
                                written[_sid(n['id'], '')] = n.get('beats')
                        memory_dropped = True
                        still = [n for n in part if n['id'] not in written]
                        if still:
                            failed_nodes.extend(n['id'] for n in still)
                    except StepFailed:
                        if len(part) > 1:
                            queue = [[n] for n in part] + queue
                        else:
                            failed_nodes.append(part[0]['id'])
                elif e.reason == 'call_budget_exceeded':
                    failed_nodes.extend(n['id'] for n in part)
                    for rest in queue:
                        failed_nodes.extend(n['id'] for n in rest)
                    queue = []
                elif len(part) > 1:
                    # 一批写不出来就拆成单个节点再写（输出更短，不容易截断）
                    queue = [[n] for n in part] + queue
                else:
                    failed_nodes.append(part[0]['id'])

        for n in node_list:
            n['beats'] = written.get(n['id']) or []
            if not n['beats'] and n['id'] in failed_nodes:
                # 写不出来的节点用大纲梗概占位，保证剧情图完整、可以继续扩写
                n['beats'] = [{'who': None, 'text': n.get('summary') or n.get('title') or '……'}]
                n['placeholder'] = True
        story, repairs = self.sanitize_story(skeleton, matcher, require_beats=True)
        if failed_nodes:
            repairs.append('%d 个节点没写出台词，先用梗概占位（可在剧情图里点「AI 写长写细」补写）：%s'
                           % (len(failed_nodes), '、'.join(failed_nodes[:6])))
        hooks = [str(h)[:40] for h in (plan.get('hooks') or []) if h][:6]
        notes = ['%s：%s' % (n.get('title') or n['id'], n.get('summary')) for n in story['nodes'] if n.get('summary')]
        if memory_dropped:
            repairs.append('记忆里有内容未通过模型审核，这次没带记忆生成（剧本照写，只是不含记忆钩子）')
            # 没带记忆时模型写的 hooks 是它自己编的，不能当「用到的记忆」返回
            hooks = []
        return {'story': story, 'calls': budget['calls'], 'repairs': repairs, 'plan_notes': notes,
                'memory_used': hooks, 'memory_sources': len(sources), 'steps': budget['log'],
                'memory_dropped': memory_dropped, 'placeholders': failed_nodes}

    # ------------------------------------------------------------------ 异步任务（长篇不阻塞请求）
    def story_start(self, payload):
        """POST /theater-gen/story/start -- same parameters as /story; returns job_id immediately and generates in the background."""
        import threading
        import uuid
        jobs = self.__dict__.setdefault('_story_jobs', {})
        with self.lock:
            busy = [j for j in jobs.values() if j['state'] == 'running']
            if busy:
                return 409, {'ok': False, 'reason': 'story_busy', 'job_id': busy[0]['id']}
            # M55：一次只做一部剧——她在写、或上一部的素材还在备，都先等（两部一起跑会把整机内存吃光）
            if getattr(self, '_her_job', None):
                return 409, {'ok': False, 'reason': 'her_busy'}
            ast = getattr(self, '_assets_st', None)
            if ast and any(j.get('state') in ('queued', 'running') for j in ast['jobs'].values()):
                return 409, {'ok': False, 'reason': 'assets_busy'}
            jid = 'st-' + uuid.uuid4().hex[:10]
            job = {'id': jid, 'state': 'running', 'stage': 'plan', 'done': 0, 'total': 0,
                   'calls': 0, 'result': None, 'started': __import__('time').time()}
            jobs[jid] = job
            for k in [k for k, v in jobs.items() if v['state'] != 'running'][:-5]:
                jobs.pop(k, None)

        def run():
            self._story_progress_cb = lambda op, total=None: (
                job.update({'stage': 'write', 'total': total}) if op == 'plan_done' else None)
            orig_json_call = self._json_call

            def counting(system, user, operation, max_tokens, budget=None, retries=RETRIES):
                job['calls'] += 1
                out = orig_json_call(system, user, operation, max_tokens, budget, retries)
                if operation == 'story_write':
                    try:
                        job['done'] += len(out.get('nodes') or [])
                    except Exception:
                        pass
                return out
            self._json_call = counting
            try:
                status, body = self.story(payload)
                job['result'] = body
                job['state'] = 'done' if status == 200 else 'failed'
            except Exception as e:
                job['result'] = {'ok': False, 'reason': type(e).__name__}
                job['state'] = 'failed'
            finally:
                self._json_call = orig_json_call
                self._story_progress_cb = None
        threading.Thread(target=run, daemon=True).start()
        return 202, {'ok': True, 'job_id': jid}

    def story_status(self, job_id):
        """GET /theater-gen/story/{id}"""
        job = self.__dict__.get('_story_jobs', {}).get(job_id)
        if not job:
            return 404, {'ok': False, 'reason': 'job_not_found'}
        out = {k: job[k] for k in ('id', 'state', 'stage', 'done', 'total', 'calls')}
        out['elapsed'] = round(__import__('time').time() - job['started'], 1)
        if job['state'] != 'running':
            out['result'] = job['result']
        return 200, dict(out, ok=True)

    # ------------------------------------------------------------------ 扩写
    def expand(self, payload):
        """POST /theater-gen/expand  {story, node_id, mode: branch|chapter|ending|deepen, hint?}"""
        payload = payload or {}
        story = payload.get('story')
        node_id = str(payload.get('node_id') or '')
        mode = str(payload.get('mode') or 'branch')
        if mode not in ('branch', 'chapter', 'ending', 'deepen'):
            return 400, {'ok': False, 'reason': 'mode_invalid'}
        if not isinstance(story, dict) or not isinstance(story.get('nodes'), list):
            return 400, {'ok': False, 'reason': 'story_required'}
        nodes = {n.get('id'): n for n in story['nodes'] if isinstance(n, dict)}
        if node_id not in nodes:
            return 404, {'ok': False, 'reason': 'node_not_found'}
        reason = self._ready_for_model()
        if reason:
            return 409, {'ok': False, 'reason': reason}
        matcher, actions = self._action_catalogue()
        names = self.authoring_names()
        heroine = names.get('catgirl_name') or '她'
        player = names.get('player_name') or '我'
        hint = str(payload.get('hint') or '')[:300]
        memory_text, _rel, _src = self.story_memory(hint or json.dumps(nodes[node_id], ensure_ascii=False)[:200], 900)
        task = {
            'branch': '在节点 %s 结尾加一个新的选项，并写出这个选项通向的 1-2 个新节点（最后接回原有的某个节点，或给一个新结局）。' % node_id,
            'chapter': '在节点 %s 之后插入一段可选支线章节（1-2 个节点，optional=true），从 %s 的一个新选项进入，走完回到 %s 原来的后续。' % (node_id, node_id, node_id),
            'ending': '从节点 %s 分出一个新结局（1 个节点，带 ending），通过一个新选项进入。' % node_id,
            'deepen': '把节点 %s 写得更长更细（台词翻倍，补充动作与情绪变化），出口保持不变。' % node_id,
        }[mode]
        sys_exp = (
            '你是视觉小说（GAL）编剧，正在扩写一张已有的剧情图。%s\n'
            '角色：heroine=%s；player=%s。heroine 每句必须有 emotion（%s）。action 只能用动作库 id。\n'
            '新内容要和已有剧情连贯；如果人物记忆里有合适的事，用它作为新分支的理由或伏笔。\n'
            '只输出 JSON：{"update":{"id":"%s","choices":[...]} 或 {"id":"%s","beats":[...]},'
            '"new_nodes":[{"id":"","title":"","setting":"","time":"","weather":"","mood":"","summary":"","memory":"",'
            '"optional":false,"beats":[...],"next":"" 或 "ending":{"type":"","title":""}}]}'
        ) % (task, heroine, player, ', '.join(self.STORY_EMOTIONS), node_id, node_id)
        user_exp = '当前剧情图：%s\n\n用户提示：%s\n\n人物记忆：%s\n\n动作库：%s' % (
            json.dumps(story, ensure_ascii=False)[:9000], hint or '（无）', memory_text or '（无）', actions or '（无）')
        try:
            data = self._json_call(sys_exp, user_exp, 'story_expand', EXPAND_TOKENS, {'calls': 0, 'log': []})
        except StepFailed as e:
            if e.reason == 'model_censored' and memory_text:
                # M22：记忆被审核挡了就丢掉记忆再扩写一次，别让整次扩写失败
                self.log('expand censored with memory; retrying without memory')
                user_exp = '当前剧情图：%s\n\n用户提示：%s\n\n人物记忆：%s\n\n动作库：%s' % (
                    json.dumps(story, ensure_ascii=False)[:9000], hint or '（无）', '（无）', actions or '（无）')
                try:
                    data = self._json_call(sys_exp, user_exp, 'story_expand', EXPAND_TOKENS, {'calls': 0, 'log': []})
                except StepFailed as e2:
                    self.log('expand failed: %s' % e2.reason)
                    return 502, {'ok': False, 'reason': 'model_failed', 'detail': e2.reason}
            else:
                self.log('expand failed: %s' % e.reason)
                return 502, {'ok': False, 'reason': 'model_failed', 'detail': e.reason}
        except Exception as e:
            self.log('expand failed: %s' % type(e).__name__)
            return 502, {'ok': False, 'reason': 'model_failed'}
        merged = json.loads(json.dumps(story))
        by_id = {n['id']: n for n in merged['nodes'] if isinstance(n, dict) and n.get('id')}
        upd = data.get('update') if isinstance(data, dict) else None
        if isinstance(upd, dict):
            tgt = by_id[node_id]
            if mode == 'deepen' and isinstance(upd.get('beats'), list):
                tgt['beats'] = upd['beats']
            if isinstance(upd.get('choices'), list) and mode != 'deepen':
                old = tgt.get('choices') or []
                if not old and tgt.get('next'):
                    old = [{'text': '（继续）', 'goto': tgt.pop('next')}]
                tgt['choices'] = (old + upd['choices'])[:4]
        for n in (data.get('new_nodes') or [])[:4]:
            if isinstance(n, dict) and n.get('id'):
                nid = _sid(n['id'], 'x')
                while nid in by_id:
                    nid += '_n'
                n['id'] = nid
                merged['nodes'].append(n)
                by_id[nid] = n
        fixed, repairs = self.sanitize_story(merged, matcher, require_beats=True)
        return 200, {'ok': True, 'story': fixed, 'repairs': repairs, 'calls': 1}

    # ------------------------------------------------------------------ M12 指令改写（单节点 / 多节点 / 全剧）
    EDIT_FIELDS = ('title', 'setting', 'time', 'weather', 'mood', 'summary', 'beats', 'choices', 'talk')

    def edit(self, payload):
        """POST /theater-gen/edit {story, node_ids:[...] | [] = whole story, instruction, fields?}

        Only nodes in scope are changed; exit targets (goto / next / route / ending) may not point to nonexistent nodes,
        and nodes outside the scope are kept as-is. Returns the whole story graph + which nodes changed."""
        payload = payload or {}
        story = payload.get('story')
        instruction = str(payload.get('instruction') or '').strip()[:600]
        if not instruction:
            return 400, {'ok': False, 'reason': 'instruction_required'}
        if not isinstance(story, dict) or not isinstance(story.get('nodes'), list):
            return 400, {'ok': False, 'reason': 'story_required'}
        nodes = [n for n in story['nodes'] if isinstance(n, dict) and n.get('id')]
        by_id = {n['id']: n for n in nodes}
        scope = [i for i in (payload.get('node_ids') or []) if i in by_id] or [n['id'] for n in nodes]
        if len(scope) > 12:
            return 400, {'ok': False, 'reason': 'scope_too_large', 'detail': '一次最多改 12 个节点'}
        fields = [f for f in (payload.get('fields') or self.EDIT_FIELDS) if f in self.EDIT_FIELDS]
        reason = self._ready_for_model()
        if reason:
            return 409, {'ok': False, 'reason': reason}
        matcher, actions = self._action_catalogue()
        names = self.authoring_names()
        heroine = names.get('catgirl_name') or '她'
        player = names.get('player_name') or '我'
        target = [{k: by_id[i].get(k) for k in ('id',) + self.EDIT_FIELDS if by_id[i].get(k) is not None}
                  for i in scope]
        outline = [{k: n.get(k) for k in ('id', 'title', 'summary', 'next', 'choices', 'route', 'ending') if n.get(k)}
                   for n in nodes]
        sys_edit = (
            '你是视觉小说（GAL）编剧，按用户指令修改剧情图里的指定节点。\n'
            '角色：heroine=%s；player=%s；旁白 who=null。heroine 每句必须有 emotion（%s）。action 只能用动作库 id。\n'
            'heroine 的 text 只写她说出口的话；表情、动作、神态描写要么单独写成旁白 who=null，要么放进全角括号（），不要写在台词里。\n'
            '只能修改这些字段：%s。没被指令涉及的内容尽量保持原样。\n'
            'choices 里的 goto 只能指向已有节点 id：%s。\n'
            '插图写在对应那一句的 cg 字段里，格式固定：'
            '"cg":{"kind":"event|item|memory|ending|cutin","show":"中文画面","because":"中文前因（引用上一句）","hold":2}，'
            'kind 只能是这五个英文值之一。插图必须和上一句有因果，节点第一句不能出图。\n'
            '只输出 JSON：{"nodes":[{"id":"原 id","<改动的字段>":...}],"note":"中文一句话说明改了什么"}'
        ) % (heroine, player, ', '.join(self.STORY_EMOTIONS), ', '.join(fields), ', '.join(by_id))
        user_edit = '指令：%s\n\n要改的节点：%s\n\n全剧大纲（只读）：%s\n\n动作库：%s' % (
            instruction, json.dumps(target, ensure_ascii=False)[:9000],
            json.dumps(outline, ensure_ascii=False)[:4000], actions or '（无）')
        try:
            data = self._json_call(sys_edit, user_edit, 'story_edit', EXPAND_TOKENS, {'calls': 0, 'log': []})
        except StepFailed as e:
            return 502, {'ok': False, 'reason': 'model_failed', 'detail': e.reason}
        except Exception as e:
            self.log('edit failed: %s' % type(e).__name__)
            return 502, {'ok': False, 'reason': 'model_failed'}
        merged = json.loads(json.dumps(story))
        mby = {n['id']: n for n in merged['nodes'] if isinstance(n, dict) and n.get('id')}
        changed = []
        for upd in (data.get('nodes') or []) if isinstance(data, dict) else []:
            if not isinstance(upd, dict) or upd.get('id') not in scope:
                continue
            tgt = mby[upd['id']]
            touched = False
            for f in fields:
                if f not in upd:
                    continue
                if f == 'choices':
                    ch = [c for c in (upd['choices'] or []) if isinstance(c, dict) and c.get('goto') in mby]
                    if ch:
                        tgt['choices'] = ch[:4]
                        touched = True
                    continue
                if f == 'beats' and not (isinstance(upd['beats'], list) and upd['beats']):
                    continue
                tgt[f] = upd[f]
                touched = True
            if touched:
                changed.append(upd['id'])
        fixed, repairs = self.sanitize_story(merged, matcher, require_beats=True)
        return 200, {'ok': True, 'story': fixed, 'changed': changed, 'repairs': repairs,
                     'note': str((data or {}).get('note') or '')[:120], 'calls': 1}

    # ------------------------------------------------------------------ 校验
    def sanitize_story(self, data, matcher=None, require_beats=True):
        """Validate and repair the story graph. Returns (story, repairs)."""
        repairs = []
        if not isinstance(data, dict):
            return {'title': '小剧场', 'cast': [], 'start': None, 'nodes': []}, ['not_object']
        cast = [c for c in (data.get('cast') or []) if isinstance(c, dict) and c.get('id')][:4]
        ids = {c['id'] for c in cast}
        for need, nm, role in (('heroine', '{heroine}', 'heroine'), ('player', '{player}', 'player')):
            if need not in ids:
                cast.append({'id': need, 'name': nm, 'role': role})
                ids.add(need)
        by_action = matcher.by_id if matcher is not None else {}

        def clean_beat(b, where):
            if not isinstance(b, dict):
                return None
            text = str(b.get('text') or '').strip()[:300]
            if not text:
                return None
            who = b.get('who')
            if who in (None, '', 'null', 'narrator', '旁白'):
                who = None
            elif who not in ids:
                repairs.append('%s：说话人「%s」不在角色表，改为旁白' % (where, who))
                text = '%s：「%s」' % (who, text)
                who = None
            out = {'who': who, 'text': text}
            emo = b.get('emotion')
            if who == 'heroine':
                if emo in self.STORY_EMOTIONS:
                    out['emotion'] = emo
                elif emo:
                    # M35：模型常用列表外的近义词（nervous / relieved / nostalgia…）——换成最接近的，不删
                    near = EMOTION_NEAR.get(str(emo).strip().lower().replace('-', '_').replace(' ', '_'))
                    if near:
                        out['emotion'] = near
                    else:
                        repairs.append('%s：未知情绪「%s」已删除' % (where, emo))
            act = b.get('action')
            if act:
                if act in by_action:
                    out['action'] = act
                else:
                    repairs.append('%s：未知动作「%s」已删除' % (where, act))
            if b.get('peak') is True:
                out['peak'] = True
            return out

        raw_nodes = data.get('nodes')
        if isinstance(raw_nodes, dict):
            raw_nodes = [dict(v, id=k) for k, v in raw_nodes.items() if isinstance(v, dict)]
        nodes, seen = [], set()
        for i, n in enumerate((raw_nodes or [])[:30]):
            if not isinstance(n, dict):
                continue
            nid = _sid(n.get('id'), 'n%d' % (i + 1))
            while nid in seen:
                nid += '_%d' % i
            seen.add(nid)
            nd = {'id': nid}
            for k in ('title', 'setting', 'time', 'weather', 'mood'):
                nd[k] = str(n.get(k) or '')[:24]
            for k in ('summary', 'memory', 'foreshadow'):
                if n.get(k):
                    nd[k] = str(n.get(k))[:120]
            # M12：后台单独编辑过的背景（图片地址 / 提示词）保留
            for k in ('bg_url', 'bg_prompt', 'bgm_url'):   # M52：自己上传的配乐
                if n.get(k):
                    nd[k] = str(n.get(k))[:1500]
            if n.get('optional') is True:
                nd['optional'] = True
            tk = n.get('talk') if isinstance(n.get('talk'), dict) else None
            if tk and (tk.get('goal') or tk.get('hint')) and not n.get('ending'):
                try:
                    turns = max(1, min(6, int(tk.get('turns') or 3)))
                except (TypeError, ValueError):
                    turns = 3
                nd['talk'] = {'goal': str(tk.get('goal') or '')[:120], 'hint': str(tk.get('hint') or '')[:60], 'turns': turns}
            if n.get('placeholder') is True:
                nd['placeholder'] = True
            beats = []
            for bi, b in enumerate((n.get('beats') or [])[:30]):
                cb = clean_beat(b, '「%s」第%d句' % (nd['title'] or nid, bi + 1))
                if cb:
                    beats.append(cb)
            peaks = [b for b in beats if b.get('peak')]
            for b in peaks[1:]:
                b.pop('peak', None)
            # M11：插图校验——每节点最多 1 张，必须有前因（不能是第一句）和出图理由
            src_beats = [b for b in (n.get('beats') or [])[:30]
                         if isinstance(b, dict) and str(b.get('text') or '').strip()]
            cg_done = {'full': 0, 'cutin': 0}   # M50：整幅插图、特写插入各最多两张，相邻两张至少隔 2 句
            last_cg_at = -9
            for bi, b in enumerate(beats):
                src = src_beats[bi] if bi < len(src_beats) else {}
                if not src.get('cg'):
                    continue
                cg, why = clean_cg(src.get('cg'), bi, bool(n.get('ending')))
                slot = 'cutin' if cg and cg['kind'] in ('cutin', 'item') else 'full'   # 道具特写也算「特写」
                if cg and cg_done[slot] >= 2:
                    cg, why = None, '同一节点第三张%s' % ('特写插入' if slot == 'cutin' else '整幅插图')
                elif cg and bi - last_cg_at < 2 and cg['kind'] != 'ending':
                    cg, why = None, '和上一张插图挨得太近'
                if cg:
                    b['cg'] = cg
                    cg_done[slot] += 1
                    last_cg_at = bi
                elif why:
                    repairs.append('「%s」第%d句：%s，已去掉' % (nd['title'] or nid, bi + 1, why))
            # M50：模型常常只给特写不给整幅插图——够长的节点补一张：放在高潮句（没有就放中间那句），离已有插图至少 2 句
            if not cg_done['full'] and len(beats) >= 4 and not n.get('placeholder'):
                taken = [i for i, x in enumerate(beats) if x.get('cg')]
                order = [i for i, x in enumerate(beats) if x.get('peak')] +                     sorted(range(1, len(beats)), key=lambda i: abs(i - len(beats) // 2))
                at = next((i for i in order if i >= 1 and all(abs(i - t) >= 2 for t in taken)), None)
                if at is not None:
                    line = str(beats[at].get('text') or '')
                    beats[at]['cg'] = {
                        'kind': 'ending' if n.get('ending') and at >= len(beats) - 2 else 'event',
                        'show': ('%s：%s' % (nd.get('title') or '', line))[:120],
                        'because': ('这一节的%s' % ('高潮' if beats[at].get('peak') else '关键时刻'))[:120],
                        'hold': 2}
                    repairs.append('「%s」第%d句：补了一张整幅插图' % (nd['title'] or nid, at + 1))
            nd['beats'] = beats
            if n.get('next'):
                nd['next'] = _sid(n['next'], '')
            if isinstance(n.get('choices'), list) and n['choices']:
                ch = []
                for c in n['choices'][:4]:
                    if not isinstance(c, dict) or not c.get('goto'):
                        continue
                    o = {'text': str(c.get('text') or '……').strip()[:60], 'goto': _sid(c['goto'], '')}
                    ef = c.get('effects') if isinstance(c.get('effects'), dict) else {}
                    eff = {}
                    try:
                        if ef.get('affection') not in (None, ''):
                            eff['affection'] = max(-5, min(5, int(ef['affection'])))
                    except (TypeError, ValueError):
                        pass
                    if ef.get('flag'):
                        eff['flag'] = _sid(ef['flag'], '')[:24]
                    if eff:
                        o['effects'] = eff
                    if c.get('optional') is True:
                        o['optional'] = True
                    if c.get('memory'):
                        o['memory'] = str(c['memory'])[:80]
                    ch.append(o)
                if ch:
                    nd['choices'] = ch
            if isinstance(n.get('route'), list) and n['route']:
                rt = []
                for r in n['route'][:4]:
                    if isinstance(r, dict) and r.get('goto'):
                        o = {'goto': _sid(r['goto'], '')}
                        cond = r.get('if')
                        if isinstance(cond, dict):
                            if cond.get('flag'):
                                o['if'] = {'flag': _sid(cond['flag'], '')}
                            elif cond.get('affection') is not None and re.match(r'^(>=|<=|>|<|==)?\s*-?\d+$', str(cond['affection']).strip()):
                                o['if'] = {'affection': str(cond['affection']).replace(' ', '')}
                        rt.append(o)
                if rt:
                    nd['route'] = rt
            if isinstance(n.get('ending'), dict):
                t = n['ending'].get('type')
                nd['ending'] = {'type': t if t in ENDING_TYPES else 'normal',
                                'title': str(n['ending'].get('title') or '')[:30]}
            nodes.append(nd)

        by_id = {n['id']: n for n in nodes}
        if require_beats:
            for n in list(nodes):
                if not n['beats']:
                    repairs.append('节点「%s」没有台词，已移除' % (n['title'] or n['id']))
                    nodes.remove(n)
                    by_id.pop(n['id'], None)
        for n in nodes:
            if n.get('next') and (n['next'] not in by_id or n['next'] == n['id']):
                repairs.append('「%s」的后续指向无效，已删除' % (n['title'] or n['id']))
                n.pop('next')
            if n.get('choices'):
                n['choices'] = [c for c in n['choices'] if c['goto'] in by_id and c['goto'] != n['id']]
                if not n['choices']:
                    n.pop('choices')
            if n.get('route'):
                n['route'] = [r for r in n['route'] if r['goto'] in by_id and r['goto'] != n['id']]
                if not n['route']:
                    n.pop('route')
            exits = sum(1 for k in ('next', 'choices', 'route', 'ending') if n.get(k))
            if exits > 1:
                for k in ('route', 'next'):
                    if n.get(k) and (n.get('choices') or n.get('ending')):
                        n.pop(k)
                if n.get('ending') and n.get('choices'):
                    n.pop('ending')
            if not any(n.get(k) for k in ('next', 'choices', 'route', 'ending')):
                n['ending'] = {'type': 'normal', 'title': n.get('title') or ''}
                repairs.append('「%s」没有出口，设为普通结局' % (n['title'] or n['id']))

        start = _sid(data.get('start'), '')
        if start not in by_id:
            start = nodes[0]['id'] if nodes else None
        # 不可达节点：保留但标记（编辑器里会显示成灰色，方便用户接上）
        reach, stack = set(), [start] if start else []
        while stack:
            k = stack.pop()
            if k in reach or k not in by_id:
                continue
            reach.add(k)
            n = by_id[k]
            stack.extend([n.get('next')] if n.get('next') else [])
            stack.extend(c['goto'] for c in n.get('choices') or [])
            stack.extend(r['goto'] for r in n.get('route') or [])
        for n in nodes:
            if n['id'] not in reach:
                n['unreachable'] = True
                repairs.append('节点「%s」从开头走不到（可在编辑器里接上）' % (n['title'] or n['id']))
        story = {'title': str(data.get('title') or '小剧场')[:30], 'cast': cast, 'start': start,
                 'nodes': nodes, 'version': 2}
        return story, repairs
