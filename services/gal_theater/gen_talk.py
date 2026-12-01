# -*- coding: utf-8 -*-
"""M41 free talk inside a story: at the end of a section in a GAL story, an input box pops up, the player types freely, and she responds live according to the situation of that section.

A story node may carry talk: {goal: what she cares about / wants in this part, hint: hint for the player, turns: max number of turns}
(written by the outline during one-line generation; nodes without it fall back to the synopsis when the frontend opens "free talk").

Endpoint: POST /theater-gen/talk
  {title, heroine, player, node:{title, setting, time, weather, mood, summary, talk}, lines:[{who, text}],
   message, affection, turn, use_memory}
  -> {ok, beats:[{who: heroine|null, text, emotion, action?, cg?}], affection: -2..2, flag?, done, note}
Her response is handed to the frontend to perform: expressions / actions / CGs all go through the same director rules; affection changes are recorded in this scene's runtime and used by later affection routing.
"""
from __future__ import annotations

import json

from gen_story import StepFailed, clean_cg, _sid

TALK_TOKENS = 8192   # 推理模型：预算小了正文会被吃空（同 M22）
MAX_LINES = 14


class TalkMixin(object):

    def talk(self, payload):
        p = payload if isinstance(payload, dict) else {}
        message = str(p.get('message') or '').strip()[:300]
        if not message:
            return 400, {'ok': False, 'reason': 'message_required'}
        reason = self._ready_for_model()
        if reason:
            return 409, {'ok': False, 'reason': reason}
        node = p.get('node') if isinstance(p.get('node'), dict) else {}
        names = self.authoring_names()
        heroine = str(p.get('heroine') or names.get('catgirl_name') or '她')[:20]
        player = str(p.get('player') or names.get('player_name') or '我')[:20]
        talk = node.get('talk') if isinstance(node.get('talk'), dict) else {}
        scene = '，'.join(str(node.get(k) or '')[:30] for k in ('setting', 'time', 'weather', 'mood') if node.get(k))
        lines = []
        for x in (p.get('lines') or [])[-MAX_LINES:]:
            if isinstance(x, dict) and x.get('text'):
                lines.append('%s：%s' % (str(x.get('who') or '旁白')[:12], str(x['text'])[:200]))
        try:
            aff = int(p.get('affection') or 0)
        except (TypeError, ValueError):
            aff = 0
        matcher, actions = self._action_catalogue()
        sys_talk = (
            '你在演一部视觉小说（GAL）里的女主角 %s，玩家是 %s。现在剧情停在下面这一节，玩家刚刚自己说了一句话（或做了一个动作，括号里是动作）。\n'
            '用 %s 的身份、按这一节的处境回应：口语、有画面感、像 GAL 台词；可以穿插一两句旁白描写她的动作和神态（who=null）。\n'
            '回应 1-4 句，heroine 每句必须有 emotion（只能是：%s）。action 可选，只能用动作库 id。\n'
            'heroine 的 text 只写她说出口的话；表情、动作、神态描写要么单独写成旁白 who=null，要么放进全角括号（），不要写在台词里。\n'
            '不要替玩家说话，不要跳出这一节（不换地点、不提前结局）；这一节她在意的事要通过回应体现出来。\n'
            '玩家说的话会影响她的心情：affection 给 -2..2（冒犯 / 敷衍为负，体贴 / 说中她的心事为正，普通为 0）；'
            '如果玩家做了一件值得记住的事，flag 写一个短英文标记，否则留空。\n'
            '如果她的动作是立绘做不到的（牵手、拥抱、递东西、蹲下、靠在肩上……），在那一句加 cg：'
            '{"kind":"event","show":"中文画面描述","because":"中文前因（玩家刚才那句）","hold":2}，没有就写 null。\n'
            '这一节聊到差不多了（话题自然收住）就把 done 设为 true。\n'
            '再给玩家 3 条接下来可以说的话（suggested_inputs，每条 6-20 字，第一人称，口语，三条方向不同；动作写在 *...* 里）。\n'
            '玩家写在 *...* 或括号里的是动作，不是说出口的话。\n'
            '只输出 JSON：{"beats":[{"who":"heroine|null","text":"","emotion":"","action":"","cg":null}],"affection":0,"flag":"","done":false,"suggested_inputs":["","",""]}'
        ) % (heroine, player, heroine, ', '.join(self.STORY_EMOTIONS))
        base = '剧本：%s\n这一节：%s（%s）\n这一节发生的事：%s\n她在意的事：%s\n现在的好感：%d\n第 %d 轮自由对话\n\n刚才的对话：\n%s\n\n玩家：%s\n\n动作库：%s' % (
            str(p.get('title') or '小剧场')[:30], str(node.get('title') or '')[:30], scene or '未注明',
            str(node.get('summary') or '')[:160], str(talk.get('goal') or node.get('summary') or '')[:160],
            aff, int(p.get('turn') or 1), '\n'.join(lines) or '（无）', message, actions or '（无）')
        memory_text = ''
        if p.get('use_memory', True) is not False:
            memory_text = self.story_memory(message, max_chars=600)[0]
        user = base + ('\n\n她的记忆（可以自然提起，不要照抄）：\n' + memory_text if memory_text else '')
        try:
            try:
                data = self._json_call(sys_talk, user, 'story_talk', TALK_TOKENS, None, retries=1)
            except StepFailed as e:
                if e.reason != 'model_censored' or not memory_text:
                    raise
                self.log('story_talk censored with memory; retrying without memory')
                data = self._json_call(sys_talk, base, 'story_talk', TALK_TOKENS, None, retries=1)
        except StepFailed as e:
            return 502, {'ok': False, 'reason': 'model_failed', 'detail': e.reason}
        except Exception as e:
            self.log('talk failed: %s' % type(e).__name__)
            return 502, {'ok': False, 'reason': 'model_failed'}
        data = data if isinstance(data, dict) else {}
        by_action = matcher.by_id if matcher is not None else {}
        beats, cg_used = [], False
        for i, b in enumerate((data.get('beats') or [])[:4]):
            if not isinstance(b, dict):
                continue
            text = str(b.get('text') or '').strip()[:240]
            if not text:
                continue
            who = 'heroine' if b.get('who') in ('heroine', heroine) else None
            out = {'who': who, 'text': text}
            if who:
                emo = b.get('emotion')
                out['emotion'] = emo if emo in self.STORY_EMOTIONS else 'neutral'
            act = str(b.get('action') or '')
            if act and act in by_action:
                out['action'] = act
            if b.get('cg') and not cg_used:
                cg, _ = clean_cg(b.get('cg'), 1, False)   # 前因是玩家刚才那句，不算节点第一句
                if cg:
                    cg['hold'] = max(1, min(cg['hold'], 4 - i))
                    out['cg'] = cg
                    cg_used = True
            beats.append(out)
        if not beats:
            return 502, {'ok': False, 'reason': 'model_empty_reply'}
        try:
            delta = max(-2, min(2, int(data.get('affection') or 0)))
        except (TypeError, ValueError):
            delta = 0
        flag = _sid(data.get('flag'), '')[:24] if data.get('flag') else ''
        return 200, {'ok': True, 'beats': beats, 'affection': delta, 'flag': flag,
                     'done': bool(data.get('done')), 'memory': bool(memory_text),
                     'suggested_inputs': [str(x).strip()[:40] for x in (data.get('suggested_inputs') or []) if str(x).strip()][:3]}
