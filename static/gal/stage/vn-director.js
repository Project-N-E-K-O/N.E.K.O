/*!
 * vn-director.js — theater "director layer".
 *
 * Input: a script (linear scenes[], or a story graph nodes{} with branches / side
 * routes / endings / affection routing).
 * Output: steps the player can load directly, plus a full shot list where every
 * beat carries a "why it is shot this way" explanation.
 *
 * 1. Story graph (visual-novel mechanics)
 *   node = { id, title, setting, time, weather, mood, beats[],
 *            next?: id,                                  // unconditional continuation
 *            choices?: [{ text, goto, effects?: {affection, flag}, optional?, memory? }],
 *            route?: [{ if?: {affection: '>=3'} | {flag: 'x'}, goto }],   // branch on affection / flags
 *            ending?: { type: 'true'|'good'|'normal'|'bad', title },
 *            optional?: true, memory?: 'character memory used here (short phrase)', foreshadow?: 'planted foreshadowing' }
 *   Runtime: a choice fires hook 'goto', which compiles the target node on demand
 *   (director state carries over); route -> hook 'route'; ending -> hook 'ending'.
 *
 * 2. Shot grammar (SHOT_RULES, first matching rule wins; the explanation is built
 *    from the rule plus the concrete cue that matched)
 *   confession peak -> 0.6s pause ("ma") + 1.4s slow push to ECU + letterbox: no escaping her face
 *   regular peak    -> 0.45s pause + 0.9s push to CU + letterbox
 *   reveal / truth  -> pause + 1.2s slow push one step: the audience leans in to listen
 *   fear            -> character recoils (not a camera pull-back) + 5deg dutch angle + handheld shake
 *   shock           -> 0.18s snap push one step + white flash (at most once per node): a heartbeat skip
 *   anger           -> 0.3s quick push to MCU, centered: pressure
 *   lonely / low    -> pull out to FS, character left, empty space right + slow drift
 *   tender / shy    -> 1.1s slow push to MCU: distance closes unnoticed
 *   determination   -> push to MCU, centered, level: looking straight at you
 *   settle          -> emotion calm while closer than MS -> pull back to MS, room for body acting
 *   hold            -> not moving is a choice; right after a shot change only strong cues
 *                      change it again (anti-jitter)
 *   listener        -> camera holds while player / support characters talk; the heroine reacts
 *                      to their line (question -> thinking head tilt, confession -> shy ...)
 *   memory node -> slow drift on every line; tense node -> handheld shake on every line
 *
 * 3. Hard rules
 *   - At most one "stage-exclusive" op per beat (enter/exit/peek/unpeek/shot/recoil).
 *   - Stage-exclusive ops never share a beat with expression/blink/head tilt (they call
 *     stopTweens and would cut the expression transition).
 *   - "Camera texture" ops (dutch/drift/handheld) may share a beat with a line, but not
 *     with a stage-exclusive op.
 *   - Particles only outdoors; no screen effects on narration or player lines; letterbox
 *     opens at the peak and closes on settle or scene change.
 *
 * Exports: window.DemoVNDirector = { compile, createRuntime, normalize, normalizeStory, parseText, toText,
 *          describe, inferEmotion, sceneEnv, EMOTIONS, EMOTION_LABEL, SHOT_RULES, ... }
 * Pure data functions with no DOM dependency; can be required under Node for unit tests.
 */
(function (root) {
  'use strict';

  // English alternatives match whole words only ("rain" but not "brain"), any case.
  function en(words) { return '(?<![a-z])(?:' + words + ')(?![a-z])'; }
  // Extend a keyword regex with extra CJK alternatives and English words.
  function widen(re, cjk, english) {
    return new RegExp(re.source + (cjk ? '|' + cjk : '') + (english ? '|' + en(english) : ''), 'i');
  }

  // ================================================================== vocabulary
  var EMOTIONS = ['neutral', 'happy', 'laugh', 'surprised', 'shy', 'sad', 'pout',
    'speechless', 'flustered', 'sparkle',
    'afraid', 'tearful', 'determined', 'tender', 'smug', 'lonely', 'angry',
    'embarrassed', 'pained', 'sleepy', 'dizzy', 'awkward', 'thinking'];

  var EMOTION_LABEL = {
    neutral: '平静', happy: '开心', laugh: '大笑', surprised: '惊讶', shy: '害羞',
    sad: '难过', pout: '嘟嘴', speechless: '无语', flustered: '慌张', sparkle: '期待',
    afraid: '害怕', tearful: '含泪', determined: '坚定', tender: '温柔', smug: '得意',
    lonely: '寂寞', angry: '生气', embarrassed: '窘迫', pained: '强忍', sleepy: '犯困',
    dizzy: '头晕', awkward: '尴尬', thinking: '思考'
  };
  var EMOTION_ZH = {};
  Object.keys(EMOTION_LABEL).forEach(function (k) { EMOTION_ZH[EMOTION_LABEL[k]] = k; });
  [['普通', 'neutral'], ['高兴', 'happy'], ['微笑', 'happy'], ['笑', 'laugh'], ['吃惊', 'surprised'],
   ['脸红', 'shy'], ['伤心', 'sad'], ['失落', 'sad'], ['赌气', 'pout'], ['不满', 'pout'],
   ['无奈', 'speechless'], ['着急', 'flustered'], ['星星眼', 'sparkle'], ['感动', 'sparkle'],
   ['恐惧', 'afraid'], ['紧张', 'afraid'], ['哽咽', 'tearful'], ['想哭', 'tearful'],
   ['决心', 'determined'], ['认真', 'determined'], ['柔和', 'tender'], ['坏笑', 'smug'],
   ['调皮', 'smug'], ['孤单', 'lonely'], ['落寞', 'lonely'], ['愤怒', 'angry'], ['气愤', 'angry'],
   ['羞窘', 'embarrassed'], ['心痛', 'pained'], ['痛苦', 'pained'], ['困', 'sleepy'],
   ['晕', 'dizzy'], ['疑惑', 'thinking'], ['困惑', 'thinking']].forEach(function (p) { EMOTION_ZH[p[0]] = p[1]; });

  // Emotion inference when a line has no explicit emotion (in order, first match wins)
  var EMOTION_RULES = [
    [/哈哈|嘿嘿嘿|笑死|好好笑|噗哈/, 'laugh'],
    [/别过来|好可怕|害怕|不要走|别丢下|救命|有人吗/, 'afraid'],
    [/呜|哽咽|眼泪|忍不住哭|别哭/, 'tearful'],
    [/太好了|真的吗[！!]|好期待|好漂亮|好厉害/, 'sparkle'],
    [/[！!]\s*[？?]|[？?]\s*[！!]|欸[？?！!]|诶[？?！!]|什么[？?！!]|吓/, 'surprised'],
    [/可恶|气死|太过分|不可原谅/, 'angry'],
    [/哼|才不|才没有|笨蛋|讨厌/, 'pout'],
    [/嘿嘿|看吧|我就说|被我猜中/, 'smug'],
    [/一个人|没人|只剩|寂寞|孤单/, 'lonely'],
    [/我决定|我会的|一定要|绝对不会放弃/, 'determined'],
    [/没关系的|我在|陪着你|慢慢来/, 'tender'],
    [/唉|对不起|抱歉|难过|没带|再也/, 'sad'],
    [/那个……|其实|喜欢|谢谢你|……嗯/, 'shy'],
    [/怎么办|糟了|快点|来不及/, 'flustered'],
    [/为什么呢|是这样吗|让我想想|嗯——/, 'thinking'],
    [/……$|算了|随便你/, 'speechless'],
    [/呀|吧|呢|哦|啦/, 'happy']
  ];
  // Story text follows the user's language. Each rule above also accepts Traditional
  // Chinese / Japanese forms (only spellings that cannot occur in Simplified Chinese
  // text, so Simplified results are unchanged) and English whole words, case-insensitive.
  var EMOTION_I18N = {
    laugh: ['あはは|ははは|ふふっ', 'ha(?:ha)+|lol|lmao'],
    afraid: ['別過來|別丟下|有人嗎|怖い|こわい|来ないで|助けて|誰か', 'scared|afraid|terrified|help me|stay away|don[\'’]?t leave me|(?:is )?any(?:one|body) there'],
    tearful: ['嗚|眼淚|淚水|別哭|泣い|泣き|泣か|涙|うぅ|ぐすっ', 'sob(?:s|bing|bed)?|crying|tears|don[\'’]?t cry'],
    sparkle: ['真的嗎[！!]|好厲害|すごい|やった|楽しみ|きれい|綺麗', 'amazing|awesome|wonderful|can[\'’]?t wait|so (?:pretty|beautiful|cool)|yay'],
    surprised: ['えっ|ええ[っ！!？?]|なに[？?！!]|なんで[？?！!]|うそ[？?！!]', 'what[?!]|huh[?!]|whoa|no way'],
    angry: ['可惡|氣死|太過分|不可原諒|許さない|ふざけ|ムカつく', 'damn it|how dare|unforgivable|furious'],
    pout: ['才沒有|討厭|ふん[！!。]|バカ|ばか|別に', 'hmph|idiot|dummy|baka'],
    smug: ['我就說|ふふん|ほらね|でしょ[？?]', 'told you|i knew it'],
    lonely: ['一個人|沒人|孤單|ひとり|一人で|寂しい|さみしい', 'alone|lonely|nobody|no one'],
    determined: ['我決定|我會的|絕對不會放棄|決めた|頑張る|がんばる|絶対', 'i[\'’]?ve decided|i will|never give up'],
    tender: ['沒關係的|陪著你|慢慢來|大丈夫(?:だ|よ|です)|そばにいる|ゆっくり', 'it[\'’]?s (?:okay|ok|alright)|i[\'’]?m here|take your time'],
    sad: ['對不起|難過|沒帶|ごめん|悲しい|二度と', 'sorry|sigh|never again'],
    shy: ['其實|喜歡|謝謝你|あの[…、]|実は|好き|ありがとう', 'um+|uh+|actually|thank you|thanks|i like you'],
    flustered: ['怎麼辦|快點|來不及|どうしよう|やばい|急いで|間に合わ', 'oh no|what do i do|hurry|too late'],
    thinking: ['為什麼呢|是這樣嗎|讓我想想|なんでだろう|そうなの[？?]|うーん', 'i wonder|let me think|hm+|is that so'],
    speechless: ['隨便你|もういい|勝手に', 'whatever|forget it|never mind'],
    happy: ['ね[。！!～~]*$|よ[。！!～~]*$', 'glad|happy|great|nice|fun']
  };
  EMOTION_RULES.forEach(function (r) { var x = EMOTION_I18N[r[1]]; if (x) r[0] = widen(r[0], x[0], x[1]); });

  var STRONG = { surprised: 1, afraid: 1, angry: 1, tearful: 1, pained: 1, flustered: 1 };
  var WARM = { shy: 1, tender: 1, sparkle: 1, embarrassed: 1 };
  var LOW = { lonely: 1, sad: 1 };

  var CUES = {
    confess: /喜欢你|爱你|告白|一直都喜欢|和我交往|做我的/,
    reveal: /其实|真相|一直瞒着|骗了你|没告诉你|我知道了|原来是/,
    fear: /害怕|好可怕|别过来|不要走|别丢下|有人吗|什么声音/,
    refuse: /不要|别这样|走开|不行/,
    silence: /^[…。.！!？?\s—]+$/,
    question: /[？?]\s*$/,
    tease: /嘿嘿|笨蛋|才不|逗你|骗你的/,
    farewell: /再见|明天见|我走了|拜拜/,
    promise: /约定|说好了|一言为定|答应我/,
    exclaim: /[！!]/,
    apology: /对不起|抱歉|是我不好/
  };

  // Weather effects depend on where she stands. Open air: rain / snow / petals fall in front of the
  // camera. Covered (under eaves / at a doorway / on a platform): they fall in the background behind her.
  // Indoors: nothing falls and rain is muffled by the walls. Check order: covered -> indoor -> open
  // (words like "downstairs" or "outside the door" mean the person is outdoors).
  var SHELTER_COVERED = /檐|门廊|雨棚|凉亭|亭子|站台|月台|候车|伞下|桥洞|隧道|骑楼|长廊|阳台|窗边|窗前/;
  var SHELTER_DOOR = /门口|门前/;
  var BUILDING = /店|馆|家|车站|楼|房|屋|院|室|社|堂|医院|商场|学校|校舍/;
  var SHELTER_INDOOR = /教室|卧室|房间|房里|工具房|病房|走廊|楼道|图书馆|咖啡|店里|店内|超市|便利店里|办公室|社团|活动室|家里|客厅|厨房|室内|屋里|屋内|车厢|车里|宿舍|医院|诊所|馆内|大厅|礼堂|体育馆|电影院|教堂|神殿|宠物医院|食堂/;
  var SHELTER_OUT = /楼下|门外|屋外|店外|外面|院子|庭院|操场|天台|屋顶|街|路|河|公园|海|山|森林|广场|桥|田|野|摊|参道|鸟居|堤|潮/;
  // Other languages (Traditional Chinese / Japanese / English place words). Consulted only
  // when the Chinese rules above recognise nothing, so Chinese results never change.
  var SHELTER_COVERED_I18N = widen(/簷|門廊|涼亭|站臺|候車|傘下|橋洞|騎樓|長廊|陽台|陽臺|窗邊|軒下|ベランダ|ホーム/,
    '', 'eaves|porch|awning|gazebo|platform|bus stop|under (?:an|the|one|her|his|my) umbrella|tunnel|arcade|balcony|by the window');
  var SHELTER_DOOR_I18N = widen(/門口|門前|玄関/, '', 'doorway|entrance|in front of');
  var BUILDING_I18N = widen(/館|車站|樓|醫院|學校|駅|病院|校舎|部屋/, '',
    'shop|store|caf[eé]|station|school|house|home|hospital|library|building');
  var SHELTER_INDOOR_I18N = widen(/臥室|房間|房裡|樓道|圖書館|図書館|店裡|店內|辦公室|社團|家裡|客廳|廚房|屋裡|屋內|車廂|車裡|醫院|診所|館內|大廳|禮堂|體育館|体育館|電影院|寵物醫院|部屋|寝室|居間|廊下|保健室|病院|教会|喫茶|コンビニ|カフェ|パン屋|本屋|リビング|自宅|実家/, '',
    'classroom|bedroom|room|library|caf[eé]|coffee shop|shop|store|bakery|bookstore|home|house|apartment|hospital|clinic|infirmary|office|kitchen|hall|hallway|corridor|gym|cinema|church|cafeteria|indoors|inside');
  var SHELTER_OUT_I18N = widen(/樓下|門外|操場|天臺|屋頂|公園|廣場|橋|攤|參道|鳥居|屋上|校庭|川辺|河原|浜|砂浜|海辺|外で/, '',
    'outside|outdoors|street|road|alley|river|riverbank|park|beach|sea|seaside|shore|rooftop|roof|bridge|schoolyard|playground|garden|forest|mountain|square|field');
  function shelterOf(where) {
    where = str(where);
    if (!where) return 'indoor';
    if (SHELTER_COVERED.test(where)) return 'covered';
    if (SHELTER_DOOR.test(where) && BUILDING.test(where)) return 'covered';
    if (SHELTER_OUT.test(where)) return 'open';
    if (SHELTER_INDOOR.test(where) || /房$|馆$|室$|店$/.test(where)) return 'indoor';
    if (SHELTER_COVERED_I18N.test(where)) return 'covered';
    if (SHELTER_DOOR_I18N.test(where) && (BUILDING.test(where) || BUILDING_I18N.test(where))) return 'covered';
    if (SHELTER_OUT_I18N.test(where)) return 'open';
    if (SHELTER_INDOOR_I18N.test(where) || /館$/.test(where)) return 'indoor';
    return 'open';
  }
  var SHELTER_LABEL = { open: '露天', covered: '有遮挡', indoor: '室内' };

  var SHOT_ORDER = { W: 0, FS: 1, MS: 2, MCU: 3, CU: 4, ECU: 5 };
  var SHOT_LABEL = { W: '空镜', FS: '全景', MS: '中景', MCU: '近景', CU: '特写', ECU: '大特写' };
  var CLOSER = { FS: 'MS', MS: 'MCU', MCU: 'CU', CU: 'ECU', ECU: 'ECU', W: 'MS' };
  var TRANSITION_MS = { fade_black: 900, fade_white: 900, dissolve: 700, wipe_left: 700, iris: 900, flash_cut: 260 };
  var ENDING_LABEL = { 'true': '真结局', good: '好结局', normal: '普通结局', bad: '坏结局' };

  // ================================================================== helpers
  function str(v) { return (v === null || v === undefined) ? '' : String(v); }
  function has(re, s) { return re.test(str(s)); }
  function normEmotion(e) {
    if (!e) return null;
    var k = str(e).trim();
    if (EMOTIONS.indexOf(k) !== -1) return k;
    return EMOTION_ZH[k] || null;
  }
  function inferEmotion(text) {
    var t = str(text);
    for (var i = 0; i < EMOTION_RULES.length; i++) {
      if (EMOTION_RULES[i][0].test(t)) return EMOTION_RULES[i][1];
    }
    return null;
  }
  function cuesOf(text) {
    var c = {};
    Object.keys(CUES).forEach(function (k) { if (CUES[k].test(str(text))) c[k] = true; });
    return c;
  }
  function clone(o) { return JSON.parse(JSON.stringify(o)); }

  // ================================================================== staging sound effects
  /*
   * Sound effects follow what actually happens on screen, not every line (visual-novel convention:
   * sparse effects, one sound per kind of action):
   *   enter / exit / approach   follow the sprite's enter / exit / push to MCU, aligned to animation keyframes
   *   emotional reaction        only on the beat where the expression *becomes* surprised, shy, eager,
   *                             awkward, angry or sad; each emotion sound plays once per node, with at
   *                             least 3 lines between two emotion sounds
   *   CG / memory / ending      one sound each when a CG appears, a flashback starts, or ending credits show
   *   impact                    when the text mentions a crash, fall or loud bang (same beat as the screen shake)
   *   choices                   choice appear / select (handled by the player)
   * The pause before a peak and the peak line itself get no emotion sound; that moment belongs to the line and silence.
   */
  var EMO_SFX = {
    surprised: 'sfx_surprise', shy: 'sfx_shy', embarrassed: 'sfx_shy', tender: null,
    sparkle: 'sfx_sparkle', laugh: null, happy: null,
    awkward: 'sfx_sweat', speechless: 'sfx_sweat', flustered: 'sfx_sweat',
    angry: 'sfx_angry', pout: 'sfx_angry',
    sad: 'sfx_sad', lonely: 'sfx_sad', tearful: 'sfx_sad'
  };
  var SFX_WHY = {
    sfx_surprise: '表情变成惊讶：上扬的「叮」', sfx_shy: '害羞 / 心动：两下软软的心跳',
    sfx_sparkle: '期待：一串碎铃', sfx_sweat: '尴尬 / 慌张：下滑的「啾」',
    sfx_angry: '生气：短促的「嘭」', sfx_sad: '失落：一个下行的低音'
  };

  // ================================================================== CG illustrations
  /*
   * A CG (single illustration) only appears when the sprite cannot show something, or the player must see it clearly:
   *   event  event CG: holding hands, a hug, handing over an umbrella, side by side, walking away... the
   *          sprite can only stand, so these actions need a picture
   *   item   item close-up: a letter, photo, phone message, gift, a foreshadowed object, so the player
   *          sees the thing the line is about
   *   memory memory CG: when the dialogue enters a memory, show that remembered scene
   *   ending ending still: the closing frame of an ending
   *   cutin  cut-in: a small frame in a corner (fingers hooking a sleeve, a clenched hand, a line on a
   *          screen) while the sprite keeps acting; for details worth seeing but not worth replacing the
   *          whole frame; stays 1-2 lines
   * Every CG needs a `because` (the setup: the previous line or earlier foreshadowing leads to it); the
   * next `hold` lines talk about what it shows (the payoff), then it fades out and the sprite returns.
   * CGs without a setup are dropped during normalization.
   */
  // ================================================================== CG camera moves + actions the sprite cannot do
  /*
   * While a full CG is up, the camera moves over it following the rhythm of those lines (Ken Burns):
   *   first line: opening move by kind; event CG starts wide and pushes slowly, item close-ups push in from
   *     the object, memory CGs drift slowly, ending stills pull out slowly;
   *   each later line: big emotion (peak / confession / surprise / crying) -> push to her face; quiet
   *     narration -> slow pan; the line before the end -> pull back to full view, ready to close.
   * Camera params are only a viewport on the image (zoom + focus point); the image is untouched and there
   * is no conflict with the sprite camera (the sprite has exited while a CG is up).
   */
  var CG_CAM_OPEN = {
    event:  { z: 1.0, x: 50, y: 50, to: { z: 1.08, x: 50, y: 45 }, why: '事件 CG：先给全景，再慢慢推近，让玩家看清发生了什么' },
    item:   { z: 1.18, x: 50, y: 55, to: { z: 1.3, x: 50, y: 52 }, why: '道具特写：从物件处慢慢推近，视线落在东西上' },
    memory: { z: 1.12, x: 46, y: 50, to: { z: 1.12, x: 54, y: 48 }, why: '回忆插图：缓慢漂移，像记忆在晃' },
    ending: { z: 1.2, x: 50, y: 45, to: { z: 1.0, x: 50, y: 50 }, why: '结局一枚绘：缓缓拉远，把整幅画面交给玩家' }
  };
  function cgCamFor(kind, text, emo, idx, total, peak) {
    if (kind === 'cutin') return null;   // corner cut-ins have no camera move
    if (idx === 0) return CG_CAM_OPEN[kind] || CG_CAM_OPEN.event;
    if (idx === total - 1 && total > 2) return { to: { z: 1.0, x: 50, y: 50 }, ms: 2200, why: '插图最后一句：拉回全景，准备收图' };
    if (peak || /喜欢|爱你|对不起|谢谢你|一直|永远/.test(text) || STRONG[emo] || emo === 'tearful' || emo === 'surprised')
      return { to: { z: 1.35, x: 50, y: 36 }, ms: 1400, why: '情绪最满的一句：推近到她的脸' };
    if (emo === 'shy' || emo === 'tender') return { to: { z: 1.2, x: 50, y: 42 }, ms: 2600, why: '柔软的一句：轻轻推近' };
    return { to: { z: 1.12, x: idx % 2 ? 42 : 58, y: 48 }, ms: 3200, why: '叙述句：缓慢横移，画面不停住' };
  }
  // Actions the sprite cannot perform but the line / narration explicitly describes (two-person
  // interaction, full-body moves, leaving): don't fake them; leave them to a CG or the camera.
  var BODY_ONLY = /牵(住|起)?.{0,3}手|拥抱|抱住|抱紧|搂|靠在.{0,4}肩|依偎|背起|公主抱|摔倒|跌倒|扶住|跑(过来|过去|开|走)|转身(就)?(走|跑|离开)|蹲(下|在)|坐(下|在)|躺|跪|踮(起)?脚|弯腰|跳(起来|进)|递(给|过来|到)|接过|撑(着)?伞|戴上|围上|系上|写(字|信|下)|翻(开|书)|捧着|拿起|放下/;
  var CG_KINDS = { event: '事件CG', item: '道具特写', memory: '回忆插图', ending: '结局一枚绘', cutin: '特写插入' };
  function normCg(c) {
    var kind = CG_KINDS[c.kind] ? c.kind : null;
    var show = str(c.show).trim().slice(0, 120);
    var because = str(c.because).trim().slice(0, 120);
    if (!kind || !show || !because) return null;
    var hold = Math.max(1, Math.min(4, Math.round(Number(c.hold) || 2)));
    var out = { kind: kind, show: show, because: because, hold: hold };
    if (c.url) out.url = str(c.url);
    if (c.prompt) out.prompt = str(c.prompt).slice(0, 1500);
    return out;
  }

  // ================================================================== normalization
  /**
   * Any source (template / AI / user text) -> a unified story graph { title, cast, start, order[], nodes{} },
   * repairing invalid content. Linear scripts (scenes[]) are chained in order via `next`.
   */
  function normalizeStory(input, opts) {
    opts = opts || {};
    var repairs = [];
    var names = opts.names || {};
    var src = input || {};
    var cast = [], castIdx = {};
    function addCast(c) { if (!c || !c.id || castIdx[c.id]) return; castIdx[c.id] = c; cast.push(c); }
    (src.cast || []).forEach(function (c) {
      if (!c || !c.id) return;
      addCast({ id: str(c.id), name: str(c.name || c.id), role: c.role || 'support' });
    });
    addCast({ id: 'heroine', name: '{heroine}', role: 'heroine' });
    addCast({ id: 'player', name: '{player}', role: 'player' });

    function resolveWho(w) {
      if (w === null || w === undefined) return null;
      var s = str(w).trim();
      if (!s || s === '旁白' || s === 'narrator' || s === 'null') return null;
      if (castIdx[s]) return s;
      for (var i = 0; i < cast.length; i++) {
        var nm = cast[i].name;
        if (nm === s) return cast[i].id;
        if (nm === '{heroine}' && (s === names.heroine || s === '{heroine}' || s === '她' || s === '女主')) return cast[i].id;
        if (nm === '{player}' && (s === names.player || s === '{player}' || s === '我' || s === '玩家' || s === '主角')) return cast[i].id;
      }
      var id = 'c' + (cast.length + 1);
      addCast({ id: id, name: s, role: 'support' });
      repairs.push('新增配角「' + s + '」（只显示名牌）');
      return id;
    }
    var actionOk = opts.actionExists || function () { return true; };

    function normBeat(b, where) {
      if (!b || typeof b !== 'object') return null;
      var text = str(b.text).trim();
      if (!text) return null;
      var who = resolveWho(b.who);
      var beat = { who: who, text: text.slice(0, 300) };
      if (who && castIdx[who] && castIdx[who].role === 'heroine') {
        var e = normEmotion(b.emotion);
        if (b.emotion && !e) repairs.push(where + '：未知情绪「' + b.emotion + '」改为自动推断');
        beat.emotion = e || inferEmotion(text) || null;
      }
      if (b.action) {
        if (actionOk(str(b.action))) beat.action = str(b.action);
        else repairs.push(where + '：动作库里没有「' + b.action + '」，已忽略');
      }
      if (b.peak) beat.peak = true;
      // CG: requires kind, picture and reason; the first line cannot show one (no setup), except ending stills
      if (b.cg && typeof b.cg === 'object') {
        var cg = normCg(b.cg);
        if (cg) beat.cg = cg;
        else repairs.push(where + '：插图缺少类型 / 画面 / 出图理由，已去掉');
      }
      if (Array.isArray(b.choice) && b.choice.length) {
        beat.choice = b.choice.slice(0, 3).map(function (o, i) {
          var reply = (o && o.reply || []).map(function (r, j) { return normBeat(r, where + ' 选项' + (i + 1) + '-' + (j + 1)); }).filter(Boolean);
          return { text: str(o && o.text).trim() || ('选项' + (i + 1)), reply: reply };
        });
      }
      return beat;
    }

    function normNode(s, id, where) {
      var nd = {
        id: id,
        title: str(s.title), setting: str(s.setting), time: str(s.time),
        weather: str(s.weather), mood: str(s.mood), beats: []
      };
      ['memory', 'foreshadow', 'summary'].forEach(function (k) { if (s[k]) nd[k] = str(s[k]).slice(0, 120); });
      ['bg_url', 'bg_prompt', 'bgm_url'].forEach(function (k) { if (s[k]) nd[k] = str(s[k]).slice(0, 1500); });   // background edited in the studio; user-uploaded music
      if (s.optional) nd.optional = true;
      if (s.transition) nd.transition = str(s.transition);
      // Free talk: after this node's lines the player can type to chat with her
      // (goal = what she cares about here, hint = prompt shown to the player)
      if (s.talk && typeof s.talk === 'object' && !s.ending) {
        nd.talk = { goal: str(s.talk.goal).slice(0, 120), hint: str(s.talk.hint).slice(0, 60),
                    turns: Math.max(1, Math.min(6, Math.round(Number(s.talk.turns)) || 3)) };
      }
      (s.beats || []).slice(0, 80).forEach(function (b, bi) {
        var nb = normBeat(b, where + '第' + (bi + 1) + '句');
        if (nb) nd.beats.push(nb);
      });
      var seen = false;
      nd.beats.forEach(function (b) {
        if (b.peak) { if (seen) { delete b.peak; repairs.push(where + '有多个高潮，只保留第一个'); } seen = true; }
      });
      var cgSeen = { full: 0, cutin: 0 }, lastCgAt = -9;   // at most two full CGs and two close-ups per node, at least 2 lines apart
      nd.beats.forEach(function (b, bi) {
        if (!b.cg) return;
        if (bi === 0 && b.cg.kind !== 'ending') { delete b.cg; repairs.push(where + '第 1 句的插图没有前因，已去掉'); return; }
        var slot = (b.cg.kind === 'cutin' || b.cg.kind === 'item') ? 'cutin' : 'full';
        if (cgSeen[slot] >= 2) { delete b.cg; repairs.push(where + (slot === 'cutin' ? '一节最多两个特写' : '一节最多两张整幅插图')); return; }
        if (bi - lastCgAt < 2 && b.cg.kind !== 'ending') { delete b.cg; repairs.push(where + '两张插图挨得太近，去掉后一张'); return; }
        cgSeen[slot] += 1; lastCgAt = bi;
      });
      if (s.next) nd.next = str(s.next);
      if (Array.isArray(s.choices) && s.choices.length) {
        nd.choices = s.choices.slice(0, 4).map(function (c) {
          var o = { text: str(c && c.text).trim().slice(0, 60) || '……', goto: str(c && c.goto) };
          var ef = c && c.effects;
          if (ef && typeof ef === 'object') {
            o.effects = {};
            if (Number.isFinite(Number(ef.affection))) o.effects.affection = Math.max(-5, Math.min(5, Math.round(Number(ef.affection))));
            if (ef.flag) o.effects.flag = str(ef.flag).slice(0, 24);
          }
          if (c && c.optional) o.optional = true;
          if (c && c.memory) o.memory = str(c.memory).slice(0, 80);
          return o;
        });
      }
      if (Array.isArray(s.route) && s.route.length) {
        nd.route = s.route.slice(0, 4).map(function (r) {
          var o = { goto: str(r && r.goto) };
          if (r && r['if']) o['if'] = r['if'];
          return o;
        });
      }
      if (s.ending) {
        var t = (s.ending.type && ENDING_LABEL[s.ending.type]) ? s.ending.type : 'normal';
        nd.ending = { type: t, title: str(s.ending.title).slice(0, 30) || ENDING_LABEL[t] };
      }
      return nd;
    }

    var nodes = {}, order = [];
    if (src.nodes && typeof src.nodes === 'object') {
      var list = Array.isArray(src.nodes) ? src.nodes : Object.keys(src.nodes).map(function (k) {
        var n = src.nodes[k]; if (n && !n.id) n.id = k; return n;
      });
      (src.order || []).forEach(function (id) {
        list.sort(function (a, b) { return (src.order.indexOf(a.id) + 999) % 1000 - (src.order.indexOf(b.id) + 999) % 1000; });
      });
      list.slice(0, 40).forEach(function (s, i) {
        if (!s) return;
        var id = str(s.id).replace(/[^\w一-龥-]/g, '') || ('n' + (i + 1));
        if (nodes[id]) id = id + '_' + i;
        nodes[id] = normNode(s, id, '「' + (s.title || id) + '」');
        order.push(id);
      });
    } else {
      (src.scenes || []).slice(0, 24).forEach(function (s, si) {
        var id = str(s && s.id) || ('s' + (si + 1));
        if (nodes[id]) id = id + '_' + si;
        nodes[id] = normNode(s || {}, id, '第' + (si + 1) + '场');
        order.push(id);
      });
      for (var i = 0; i < order.length - 1; i++) {
        var nd0 = nodes[order[i]];
        if (!nd0.next && !nd0.choices && !nd0.ending) nd0.next = order[i + 1];
      }
    }

    // Empty nodes: drop nodes without lines and redirect jumps to their `next`
    order.slice().forEach(function (id) {
      if (!nodes[id].beats.length && !nodes[id].ending) {
        repairs.push('节点「' + (nodes[id].title || id) + '」没有台词，已移除');
        var fwd = nodes[id].next || null;
        delete nodes[id];
        order.splice(order.indexOf(id), 1);
        order.forEach(function (k) {
          var n = nodes[k];
          if (n.next === id) n.next = fwd || undefined;
          (n.choices || []).forEach(function (c) { if (c.goto === id) c.goto = fwd || ''; });
          (n.route || []).forEach(function (r) { if (r.goto === id) r.goto = fwd || ''; });
        });
      }
    });
    // Repair dangling jumps
    order.forEach(function (id) {
      var n = nodes[id];
      if (n.next && !nodes[n.next]) { repairs.push('「' + (n.title || id) + '」的后续「' + n.next + '」不存在，改为结局'); delete n.next; }
      if (n.choices) {
        n.choices = n.choices.filter(function (c) {
          if (nodes[c.goto]) return true;
          repairs.push('「' + (n.title || id) + '」的选项「' + c.text + '」指向不存在的节点，已删除');
          return false;
        });
        if (!n.choices.length) delete n.choices;
      }
      if (n.route) {
        n.route = n.route.filter(function (r) { return nodes[r.goto]; });
        if (!n.route.length) delete n.route;
      }
    });

    var start = str(src.start);
    if (!nodes[start]) start = order[0] || null;
    if (!start) repairs.push('剧本没有可演的台词');
    return {
      story: { title: str(src.title) || '小剧场', cast: cast, start: start, order: order, nodes: nodes },
      repairs: repairs
    };
  }

  /** Linear-format compatibility: returns { script: {title, cast, scenes[]}, repairs } in linear order */
  function normalize(input, opts) {
    var r = normalizeStory(input, opts);
    var scenes = r.story.order.map(function (id) { return r.story.nodes[id]; });
    return { script: { title: r.story.title, cast: r.story.cast, scenes: scenes }, repairs: r.repairs, story: r.story };
  }

  // ================================================================== scene continuity
  /*
   * "old station entrance steps", "old station steps", "old station entrance" and "under the old station
   * eaves" are corners of one place, not separate locations. Treating them as different places swaps in
   * backgrounds of different styles, changes the music every scene and makes her exit and re-enter, which
   * looks jumpy. Place normalization strips positional suffixes (entrance / steps / under the eaves /
   * beside / inside / outside ...); what remains is "the same place".
   */
  var PLACE_TAIL = /(的)?(门口|门前|门外|台阶|檐下|屋檐下|旁边?|边上?|前面?|后面?|里面?|内|外面?|角落|一角|入口|出口|尽头|附近|窗边|楼下|楼上|长椅|座位)$/;
  function placeKey(where) {
    var p = str(where).replace(/\s+/g, '').replace(/^(你家|我家|她家|他家)/, '家');
    for (var i = 0; i < 3; i++) p = p.replace(PLACE_TAIL, '');
    return p.replace(/^(老城|老|旧城)/, '') || str(where);
  }
  function samePlace(a, b) {
    if (!a || !b) return false;
    var ka = placeKey(a), kb = placeKey(b);
    return ka === kb || (ka.length >= 2 && kb.length >= 2 && (ka.indexOf(kb) >= 0 || kb.indexOf(ka) >= 0));
  }
  // Mood categories: changing scenes within one category keeps the music
  var MOOD_CAT = [['memory', /回忆|过去|从前|小时候/], ['tense', /紧张|危机|恐|不安|害怕/], ['sad', /伤感|悲伤|难过|离别|寂寞|落寞|失落/],
                  ['sweet', /甜蜜|告白|心动|浪漫|约会/], ['warm', /温暖|温柔|治愈|热闹|快乐|期待/], ['calm', /安静|日常|平淡|轻松|好奇/]];
  var MOOD_I18N = {
    memory: ['回憶|過去|從前|小時候|思い出|子供の頃|幼い頃', 'memor(?:y|ies)|childhood|nostalgi[ac]|long ago|remember(?:ed|s)?'],
    tense: ['緊張|危機|怖い|怖く', 'tense|nervous|anxious|afraid|scared|fear|uneasy|danger(?:ous)?'],
    sad: ['傷感|悲傷|難過|離別|寂し|悲し|別れ|切ない', 'sad(?:ness)?|lonely|loneliness|farewell|parting|goodbye'],
    sweet: ['心動|約會|デート|ドキドキ', 'sweet|romantic|confess(?:ion|es|ed)?|date|heart (?:beat|racing)'],
    warm: ['溫暖|溫柔|療癒|熱鬧|楽し|優し|温か', 'warm|gentle|cheerful|lively|happy|fun|cozy|cosy'],
    calm: ['安靜|輕鬆|穏やか', 'calm|quiet|everyday|daily|relaxed|peaceful|curious']
  };
  MOOD_CAT.forEach(function (c) { var x = MOOD_I18N[c[0]]; if (x) c[1] = widen(c[1], x[0], x[1]); });
  function moodCat(m) {
    for (var i = 0; i < MOOD_CAT.length; i++) if (MOOD_CAT[i][1].test(str(m))) return MOOD_CAT[i][0];
    return 'calm';
  }

  // ================================================================== scene environment
  // Scene keywords. Each keeps the original Chinese alternatives first and adds
  // Traditional Chinese / Japanese spellings (never valid Simplified Chinese) and English words.
  var RAIN = widen(/雨/, '', 'rain[a-z]*|drizzl[a-z]*|downpour|storm[a-z]*|thunderstorm');
  var RAIN_STOP = widen(/雨停|雨后|雨过|停雨|雨止/, '雨後|雨過|雨上が|雨が止', 'after the rain|rain (?:has )?stopped|stopped raining');
  var RAIN_OVER = widen(/雨停|雨后|雨过|停了/, '雨後|雨過|雨上が|雨が止', 'after the rain|rain (?:has )?stopped|stopped raining');
  var NIGHT = widen(/夜|晚上|深夜|凌晨|日落后/, '日落後', 'night[a-z]*|midnight|tonight|evening');
  var NIGHT_FILTER = widen(/夜|深夜|晚上/, '', 'night[a-z]*|midnight|tonight|evening');
  var CLASSROOM = widen(/教室/, '', 'classrooms?');
  var MEMORY_OR_DREAM = widen(/回忆|梦/, '回憶|夢|思い出', 'memor(?:y|ies)|dreams?');
  var MEMORY = widen(/回忆|过去|从前|小时候/, MOOD_I18N.memory[0], MOOD_I18N.memory[1]);
  var DREAM = widen(/梦/, '夢', 'dreams?|dreamlike');
  var TENSE = widen(/紧张|危机|恐|不安/, '緊張|危機|怖い|怖く', 'tense|nervous|anxious|afraid|scared|fear|uneasy');
  var SAD = widen(/伤感|悲伤|难过|离别/, '傷感|悲傷|難過|離別|悲し|別れ|切ない', 'sad(?:ness)?|farewell|parting|goodbye');
  var SWEET = widen(/告白|约会|甜蜜/, '約會|デート', 'confess(?:ion|es|ed)?|date|sweet');
  var DUSK = widen(/黄昏|傍晚|夕阳/, '黃昏|夕陽|夕方|夕暮|夕焼|日暮れ', 'dusk|sunset|twilight|sundown');
  var HEAVY_RAIN = widen(/大雨|暴雨/, '', 'heavy rain|downpour|storm[a-z]*|thunderstorm');
  var SNOW = widen(/雪/, '', 'snow[a-z]*|blizzard');
  var SNOW_STOP = widen(/雪停|雪后/, '雪後|雪が止', 'snow (?:has )?stopped|after the snow');
  var SAKURA = widen(/樱/, '櫻|桜', 'cherry blossoms?|sakura');
  var LEAVES = widen(/落叶|秋/, '落葉|紅葉', 'fallen leaves|autumn');
  var FIREFLY = widen(/萤/, '螢|蛍', 'firefl(?:y|ies)');
  var SUNNY = widen(/光|阳|晴/, '陽|日差し', 'sun[a-z]*|clear sky');
  var QUIET_BGM = widen(/伤感|悲伤|回忆|安静|寂寞|离别/, '傷感|悲傷|回憶|安靜|離別|悲し|寂し|思い出', 'sad(?:ness)?|memor(?:y|ies)|quiet|lonely|farewell');
  var TIME_JUMP = widen(/夜|晚|早|晨|午|黄昏|傍晚|第二天|隔天|翌|后/, '後|黃昏|夕方|夕暮|次の日', 'night[a-z]*|evening|morning|noon|afternoon|dusk|dawn|sunset|next day');
  function sceneEnv(sc, prev) {
    var where = sc.setting, t = sc.time, w = sc.weather, m = sc.mood;
    var same = !!(prev && samePlace(where, prev.setting));
    if (!w && same && prev.weather) w = prev.weather;   // same place and no weather given: keep the previous scene's weather
    var shelter = shelterOf(where);
    // "rain stopped", "after the rain", "clearing after rain" do not mean it is raining
    var rain = (has(RAIN, w) || has(RAIN, where)) && !has(RAIN_STOP, w);
    var night = has(NIGHT, t);
    var env = { bg: null, dim: 1, fxbg: null, filter: 'none', particles: 'none', particleLayer: 'front',
                bgm: 'bgm_gentle', sfxRain: false, rainGain: 1, shelter: shelter, night: night,
                indoor: shelter === 'indoor', why: [] };

    if (has(CLASSROOM, where)) {
      env.bg = rain ? 'bg_classroom_rain' : 'bg_classroom_dusk';
      env.dim = rain ? 0.7 : 1;
    }
    // Rain volume follows shelter: faint indoors through the walls, slightly quieter under eaves.
    // No rain shader background indoors (it would make the whole screen rain).
    if (rain) {
      env.sfxRain = true;
      env.rainGain = shelter === 'indoor' ? 0.35 : (shelter === 'covered' ? 0.8 : 1);
      if (shelter === 'indoor') env.why.push('室内下雨：不落雨，雨声隔着墙变小');
    }
    if (!env.bg && !env.fxbg) env.fxbg = has(MEMORY_OR_DREAM, m) ? 'fog' : 'light';

    // Fields are joined with a space so English whole-word rules still match ("memory Home", not "memoryHome")
    if (has(MEMORY, str(m) + ' ' + str(sc.title))) { env.filter = 'memory'; env.why.push('「回忆」→ 褐色回忆滤镜，与现在的时间线区分'); }
    else if (has(DREAM, m)) { env.filter = 'dream'; env.why.push('梦境 → 柔光滤镜'); }
    else if (has(NIGHT_FILTER, t)) { env.filter = 'night'; env.why.push('时间是「' + t + '」→ 夜晚冷色调'); }
    else if (has(TENSE, m)) { env.filter = 'tension'; env.why.push('氛围「' + m + '」→ 高对比暗角'); }
    else if (has(SAD, m)) { env.filter = 'sad'; env.why.push('氛围「' + m + '」→ 降低饱和度'); }
    // The sweet filter is only for explicit romantic highlights (confession / date); broader words like
    // "heart flutter" or "love" would tint ordinary shy passages pink.
    else if (has(SWEET, m)) { env.filter = 'sweet'; env.why.push('氛围「' + m + '」→ 背景淡粉柔光'); }
    else if (has(DUSK, t) && env.bg !== 'bg_classroom_dusk') { env.filter = 'dusk'; env.why.push('时间是黄昏，背景没有夕阳 → 暖橙滤镜补色'); }

    if (shelter !== 'indoor') {
      if (has(HEAVY_RAIN, w) && rain) env.particles = 'heavy_rain';
      else if (rain) env.particles = 'rain';
      else if (has(SNOW, w) && !has(SNOW_STOP, w)) env.particles = 'snow';
      else if (has(SAKURA, str(w) + ' ' + str(where))) env.particles = 'sakura';
      else if (has(LEAVES, w)) env.particles = 'leaves';
      else if (has(FIREFLY, w) && night) env.particles = 'fireflies';   // fireflies only at night
      // Covered (eaves / doorway / platform): rain and snow fall in the background behind her, not in
      // front of her face; heavy rain is reduced to light rain under cover.
      if (shelter === 'covered' && env.particles !== 'none') {
        env.particleLayer = 'back';
        if (env.particles === 'heavy_rain') env.particles = 'rain';
      }
      if (env.particles !== 'none') env.why.push(SHELTER_LABEL[shelter] + '（' + where + '）+ 天气「' + w + '」→ ' +
        env.particles + (env.particleLayer === 'back' ? '，落在人物身后' : '，落在镜头前'));
    } else if (has(SUNNY, w) && !night) {
      env.particles = 'dust';
      env.particleLayer = 'back';
      env.why.push('室内晴天：只有光里飘的浮尘');
    }

    if (has(QUIET_BGM, m) || rain) env.bgm = 'bgm_rain';
    // Reuse music previously generated by the singing plugin, matched by mood (fallback until
    // scene_media is ready, instead of always the same two built-in tracks).
    var lib = (typeof window !== 'undefined' && window.DemoVNSceneMedia && window.DemoVNSceneMedia.bgmFor)
      ? window.DemoVNSceneMedia.bgmFor([m, t, w, where].join(' ')) : null;
    if (lib) { env.bgm = lib.url; env.why.push('配乐：复用为她而唱生成过的「' + (lib.mood || '') + '」'); }

    if (sc.transition && TRANSITION_MS[sc.transition]) env.transition = sc.transition;
    else if (!prev) env.transition = 'fade_black';
    else if (env.filter === 'memory' || prev.filter === 'memory') env.transition = 'fade_white';
    else if (sc.setting && samePlace(sc.setting, prev.setting) && !(env.night !== prev.night)) env.transition = 'dissolve';
    // Fade to black (anten) is only for time skips; a plain location change dissolves (the background
    // has its own slide / push entrance), so the screen does not keep going black.
    else if (sc.time && prev.time && sc.time !== prev.time && TIME_JUMP.test(sc.time)) env.transition = 'fade_black';
    else env.transition = 'dissolve';
    env.setting = sc.setting;
    env.weather = w;
    env.place = placeKey(where);
    env.mood = moodCat(m);
    env.rain = !!(w && RAIN.test(w) && !RAIN_OVER.test(w));
    env.time = sc.time;
    return env;
  }

  var TRANSITION_WHY = {
    fade_black: '换地点或时间跳跃：黑场是 GAL 里最清楚的「另起一段」',
    fade_white: '进出回忆：白场像记忆的闪光，和现实段落区分',
    dissolve: '同一地点继续：溶解保持连续感，不打断情绪',
    wipe_left: '平行时间线：横向擦除表示「与此同时」',
    iris: '收尾：圆形收拢把注意力收回到中心',
    flash_cut: '冲击性的切换'
  };

  // ================================================================== shot rules
  /*
   * Each rule: { id, name, test(f) -> matched cue text | false, cam(f) -> camera plan, why(f, cue) }
   * f = { emo, text, peak, cues, prev, idx, since, shot, mood, peakUsed, ecuUsed, flashUsed, dutch, strong }
   */
  var SHOT_RULES = [
    { id: 'peak_confess', name: '告白高潮',
      test: function (f) { return f.peak && f.cues.confess ? '标记为高潮且含告白词' : false; },
      cam: function (f) { return { shot: f.ecuUsed ? 'CU' : 'ECU', dur: 1400, ease: 'slow', pause: 600, cinema: true, fx: 'heartbeat', dutch: 0, strong: true }; },
      why: function (f, cue) { return cue + '：先停 0.6 秒让观众和她一起屏住呼吸，再用 1.4 秒慢推到' + (f.ecuUsed ? '特写' : '大特写（只留眼睛到下巴）') + '，观众无法回避她的表情；黑边收窄画面，心跳脉冲配合告白'; } },
    { id: 'peak', name: '情绪高潮',
      test: function (f) { return f.peak ? '本节高潮句（peak）' : false; },
      cam: function (f) { return { shot: 'CU', dur: 900, ease: 'inout', pause: 450, cinema: true, fx: f.emo === 'surprised' ? 'flash_white' : 'heartbeat', dutch: 0, strong: true }; },
      why: function (f, cue) { return cue + '，情绪「' + EMOTION_LABEL[f.emo] + '」：停一拍制造悬念，0.9 秒推到特写放大表情；每节只推一次特写，所以它有分量'; } },
    { id: 'reveal', name: '坦白 / 真相',
      test: function (f) { return f.cues.reveal ? '台词里有坦白线索（其实 / 真相 / 原来…）' : false; },
      cam: function (f) { return { shot: f.shot === 'CU' || f.shot === 'ECU' ? f.shot : CLOSER[f.shot] || 'MCU', dur: 1200, ease: 'slow', pause: 500, strong: true }; },
      why: function (f, cue) { return cue + '：说出藏着的话之前停半拍，镜头 1.2 秒缓慢逼近一级，像观众凑过去听'; } },
    { id: 'shock', name: '惊吓',
      test: function (f) { return (f.emo === 'surprised' || f.cues.fear) && f.cues.exclaim && f.emo !== 'afraid' ? (f.emo === 'surprised' ? '情绪「惊讶」且带感叹号' : '突然的声响 / 惊叫') : false; },
      cam: function (f) { return { shot: f.since >= 1 ? (CLOSER[f.shot] === 'ECU' ? 'CU' : CLOSER[f.shot]) : f.shot, dur: 180, ease: 'out', fx: f.flashUsed ? null : 'flash_white', strong: true }; },
      why: function (f, cue) { return cue + '：惊吓是瞬间反应，用 0.18 秒急推模仿心跳一跳' + (f.flashUsed ? '（本节已闪过一次白光，不再重复）' : '，配一次白闪'); } },
    { id: 'fear', name: '恐惧',
      test: function (f) { return f.emo === 'afraid' ? (f.cues.fear ? '情绪「害怕」且台词里有恐惧线索' : '情绪是「害怕」') : false; },
      cam: function (f) { return { recoil: f.dutch === 0, dutch: f.dutch ? f.dutch : -5, handheld: true, strong: f.dutch === 0 }; },
      why: function (f, cue) { return f.dutch ? cue + '：恐惧还没过去——画面保持倾斜，继续手持微晃；不重复后缩，否则就成了机械动作' : cue + '：人物向后缩（不是镜头后拉——是她在退），画面倾斜 5° 失去平衡，手持微晃传递不安；恐惧解除时再回正'; } },
    { id: 'anger', name: '愤怒',
      test: function (f) { return f.emo === 'angry' || (f.emo === 'pout' && f.cues.exclaim) ? '情绪「' + EMOTION_LABEL[f.emo] + '」' + (f.cues.exclaim ? '且语气强烈' : '') : false; },
      cam: function (f) { return { shot: SHOT_ORDER[f.shot] >= SHOT_ORDER.MCU ? f.shot : 'MCU', dur: 300, ease: 'out', dx: 0, dutch: 0 }; },
      why: function (f, cue) { return cue + '：0.3 秒快推到近景、正中构图——她「逼近」玩家，制造压迫感'; } },
    { id: 'lonely', name: '孤独',
      test: function (f) { return LOW[f.emo] && (f.cues.silence || f.text.length > 18 || f.emo === 'lonely') ? '情绪「' + EMOTION_LABEL[f.emo] + '」' + (f.cues.silence ? '的沉默' : '') : false; },
      cam: function (f) { return { shot: 'FS', dur: 1300, ease: 'inout', dx: -0.14, drift: 0.03, dutch: 0 }; },
      why: function (f, cue) { return cue + '：拉成全景，人物放在左侧、右边大面积留白——空出来的空间就是她缺的那个人；再缓慢漂移，时间像停住了'; } },
    { id: 'tender', name: '温柔 / 害羞',
      test: function (f) { return WARM[f.emo] && (f.idx > 0 || f.since > 0) && SHOT_ORDER[f.shot] < SHOT_ORDER.MCU ? '情绪「' + EMOTION_LABEL[f.emo] + '」' : false; },
      cam: function (f) { return { shot: SHOT_ORDER[f.shot] >= SHOT_ORDER.MCU ? f.shot : 'MCU', dur: 1100, ease: 'inout', dx: 0, dutch: 0 }; },
      why: function (f, cue) { return cue + '：1.1 秒缓慢推到近景——距离在不知不觉中拉近，和她的心情同步'; } },
    { id: 'resolve', name: '下定决心',
      test: function (f) { return f.emo === 'determined' || f.cues.promise ? (f.cues.promise ? '台词是约定 / 承诺' : '情绪「坚定」') : false; },
      cam: function (f) { return { shot: SHOT_ORDER[f.shot] >= SHOT_ORDER.MCU ? f.shot : 'MCU', dur: 600, ease: 'out', dx: 0, dutch: 0 }; },
      why: function (f, cue) { return cue + '：推到近景、正中、画面回正——她直视玩家，没有犹豫'; } },
    { id: 'strong', name: '强烈情绪',
      test: function (f) { return STRONG[f.emo] && f.idx > 0 ? '情绪「' + EMOTION_LABEL[f.emo] + '」属于强烈情绪' : false; },
      cam: function (f) { return { shot: SHOT_ORDER[f.shot] >= SHOT_ORDER.MCU ? f.shot : 'MCU', dur: 600, ease: 'inout', dutch: 0 }; },
      why: function (f, cue) { return cue + '：推到近景，让表情的细节被看清'; } },
    { id: 'settle', name: '情绪回落',
      test: function (f) { return SHOT_ORDER[f.shot] > SHOT_ORDER.MS && !STRONG[f.emo] && !WARM[f.emo] && f.since >= 1 ? '情绪回到「' + EMOTION_LABEL[f.emo] + '」' : false; },
      cam: function (f) { return { shot: 'MS', dur: 800, ease: 'inout', dx: 0, dutch: 0, cinemaOff: true }; },
      why: function (f, cue) { return cue + '，已经平稳下来：拉回中景，给身体表演留空间；长时间停在近景会让观众疲劳'; } },
    { id: 'widen_back', name: '回到人物',
      test: function (f) { return f.shot === 'FS' && !LOW[f.emo] ? '刚才是孤独的全景，现在情绪变成「' + EMOTION_LABEL[f.emo] + '」' : false; },
      cam: function (f) { return { shot: 'MS', dur: 900, ease: 'inout', dx: 0, dutch: 0 }; },
      why: function (f, cue) { return cue + '：从全景回到中景，把注意力从空间还给人物'; } },
    { id: 'hold', name: '保持',
      test: function () { return '情绪平稳'; },
      cam: function (f) { return { shot: f.shot, dutch: f.dutch && !f.cues.fear ? 0 : undefined }; },
      why: function (f) {
        var e = '「' + EMOTION_LABEL[f.emo] + '」';
        var tail = f.dutch ? '；恐惧过去，画面回正' : '';
        if (f.idx === 0) return '她在本节的第一句（' + e + '）：先在中景站稳，让观众看清人物和处境，推镜留给后面的情绪变化' + tail;
        if (LOW[f.emo]) return e + '是低落的情绪：不追镜头，保持距离反而显得克制，把注意力留给台词' + tail;
        if (f.since < 1) return e + '：上一拍刚动过镜头，这句让画面停住，给观众消化的时间' + tail;
        if (STRONG[f.emo] || WARM[f.emo]) return e + '：已经在' + SHOT_LABEL[f.shot] + '，距离合适，不再继续推' + tail;
        return e + '是平稳的情绪：镜头不动——不动也是选择，避免无意义的推拉' + tail;
      } }
  ];

  /*
   * Effect / shake rules: concrete cues in a line or narration -> preset ids (camera_fx / shakes in presets.json).
   * Each rule: { re, who: 'heroine'|'narr'|'any', fx?, shake?, why }. Each preset is used at most once per
   * node; shakes are at least 3 beats apart, effects at least 2. Effects are punctuation, not background music.
   */
  var FX_RULES = [
    { re: /雷|轰隆/, who: 'narr', fx: 'flash_double', shake: 'thunder', why: '旁白写到打雷：双闪模拟闪电，低频震动是雷声' },
    { re: /爆炸|轰的一声|巨响/, who: 'any', fx: 'flash_white', shake: 'explosion', why: '巨响：白闪 + 爆炸震动' },
    { re: /摔门|砰地关上|门被重重/, who: 'any', shake: 'slam_door', why: '摔门：短促的横向震动' },
    { re: /敲门|咚咚/, who: 'any', shake: 'knock', why: '敲门声：整页两下轻震，像真的有人在敲' },
    { re: /手机.*(震|响)|来电|消息提示/, who: 'any', shake: 'phone_buzz', why: '手机震动：细碎的嗡嗡声' },
    { re: /地震|地面.*(晃|摇)/, who: 'any', shake: 'earthquake_small', why: '地震：持续摇晃' },
    { re: /跑过来|跑过去|跑了起来|奔跑|冲过去|追上去/, who: 'narr', shake: 'running', why: '旁白写到奔跑：上下颠簸的节奏' },
    { re: /摔倒|跌倒|摔了一跤|绊倒/, who: 'any', shake: 'fall_land', why: '摔倒：落地的弹跳震动' },
    { re: /脚步声|有人走近|走廊.*声/, who: 'narr', shake: 'footsteps_heavy', why: '脚步声：一下一下的沉重震动，制造逼近感' },
    { re: /风很大|狂风|大风/, who: 'any', shake: 'wind_buffet', need: 'outside', why: '大风：画面被风推着晃' },
    { re: /火车|电车|列车/, who: 'narr', shake: 'train_rumble', why: '列车经过：持续的低频震动' },
    { re: /车上|坐车|颠簸/, who: 'narr', shake: 'car_ride', why: '在车上：颠簸' },
    { re: /船|甲板/, who: 'narr', shake: 'boat_rock', why: '在船上：缓慢的摇晃' },
    { re: /心跳|怦怦|心脏/, who: 'any', shake: 'heartbeat', fx: 'vignette_pulse', why: '写到心跳：画面跟着心跳缩放，暗角一起收缩' },
    { re: /啊——|啊啊|尖叫|救命/, who: 'any', shake: 'scream', fx: 'vignette_red', why: '尖叫：整页剧震，边缘泛红' },
    { re: /发抖|颤抖|哆嗦/, who: 'any', shake: 'tremble_fear', why: '写到发抖：画面跟着轻颤' },
    { re: /好冷|冷得|寒风|冻得|冰冷的风|寒冷/, who: 'narr', fx: 'frost_edges', need: 'outside', why: '写到寒冷：边缘结霜' },
    { re: /眼泪|哭了|哭出来|泪水|泪光|哭着/, who: 'any', fx: 'rain_on_lens', why: '写到眼泪：镜头像蒙了水汽，模糊又不至于遮脸' },
    { re: /头好晕|晕乎乎|天旋地转/, who: 'any', shake: 'dizzy_sway', fx: 'double_vision', why: '头晕：摇晃 + 重影' },
    { re: /醉|喝多/, who: 'any', shake: 'drunk_cam', why: '醉了：缓慢的醉镜摇晃' },
    { re: /睡着|困得|眼皮打架|意识.*模糊/, who: 'any', fx: 'blur_in', why: '意识模糊：画面慢慢糊掉' },
    { re: /醒来|睁开眼|回过神/, who: 'any', fx: 'blur_out', why: '醒来：从模糊恢复清晰' },
    { re: /阳光|逆光|光照进来/, who: 'narr', fx: 'lens_flare', need: 'day', why: '写到阳光：逆光光斑' },
    { re: /奇迹|光芒|发光/, who: 'any', fx: 'god_rays', why: '光芒：从上方照下的光束' },
    { re: /拍照|照相|快门/, who: 'any', fx: 'flash_camera', why: '拍照：快门闪光' },
    { re: /电视|录像|监控/, who: 'narr', fx: 'scanlines', why: '录像画面：扫描线' },
    { re: /回忆起|想起了|那时候|很多年前/, who: 'narr', fx: 'light_leak', why: '进入回忆：一道暖色漏光，像旧胶片' },
    { re: /时间.{0,4}(停住|停止|静止)|整个人僵住/, who: 'any', fx: 'mono_flash', why: '时间像停住：一瞬间褪成黑白' },
    { re: /流血|受伤|好痛|疼得|好疼|伤口/, who: 'any', fx: 'flash_red', shake: 'impact_medium', why: '受伤 / 疼痛：红闪 + 冲击' },
    { re: /撞上|撞到|砸中|砸到|打中/, who: 'any', shake: 'impact_medium', why: '撞击：中等冲击震动' }
  ];
  // Emotion -> effect / shake (heroine lines only, when no concrete cue above matched)
  var EMO_FX = {
    afraid: { shake: 'nervous_jitter', why: '情绪「害怕」：画面细碎地抖，像她止不住的紧张' },
    // Her anger is the puffed-cheek pouting kind; a red vignette is too harsh, so only a slight tremble
    angry: { shake: 'tremble_anger', why: '情绪「生气」：气鼓鼓地轻轻发抖' },
    // Tearful / laughing no longer shake the frame (a shake breaks immersion); expression and motion carry it
    sparkle: { fx: 'sparkle_burst', why: '情绪「期待」：一瞬间亮晶晶' },
    dizzy: { shake: 'dizzy_sway', why: '情绪「头晕」：画面摇晃' },
    lonely: { fx: 'desaturate', why: '情绪「寂寞」：颜色慢慢褪去' }
  };

  // Heroine reactions while the player / support characters speak (camera holds)
  var LISTEN_RULES = [
    { re: /喜欢你|爱你|和我交往/, emo: 'shy', act: null, why: '对方在告白：她害羞地垂下视线' },
    { re: /对不起|抱歉|是我不好/, emo: 'tender', act: null, why: '对方在道歉：她的表情软下来' },
    { re: /[？?]\s*$/, emo: 'thinking', act: 'look.tilt', why: '对方在提问：她歪头想了想' },
    { re: /笨蛋|逗你|骗你的|嘿嘿/, emo: 'embarrassed', act: null, why: '被对方逗了：窘迫' },
    { re: /谢谢|多亏/, emo: 'happy', act: null, why: '被感谢：开心' },
    { re: /[！!]/, emo: null, act: null, blink: true, why: '对方语气重：她眨了眨眼' }
  ];

  // ================================================================== compilation
  var STAGE_OPS = { enter: 1, exit: 1, peek: 1, unpeek: 1, shot: 1, recoil: 1 };

  function makeCtx(story, opts) {
    var names = { heroine: (opts.names && opts.names.heroine) || 'Yui',
                  player: (opts.names && opts.names.player) || '我' };
    var castById = {};
    story.cast.forEach(function (c) { castById[c.id] = c; });
    return {
      story: story, opts: opts, names: names, castById: castById, n: 0,
      st: { visible: false, shot: 'W', side: 'right', cinema: false, lastEmotion: null, dutch: 0, since: 9, ecuUsed: false },
      prevEnv: null,
      seen: {},     // nodes visited in this run (seen side routes drop out of the choices)
      played: {}    // nodes whose body has been played (not replayed when re-entered)
    };
  }

  function compileNode(ctx, node, out) {
    var opts = ctx.opts, st = ctx.st, names = ctx.names, castById = ctx.castById;
    function displayName(id) {
      if (id === null || id === undefined) return '';
      var c = castById[id];
      return (c ? c.name : id).replace('{heroine}', names.heroine).replace('{player}', names.player);
    }
    function isHeroine(id) { return id && castById[id] && castById[id].role === 'heroine'; }
    function sub(t) { return str(t).replace(/\{heroine\}/g, names.heroine).replace(/\{player\}/g, names.player); }
    var curRk = null;   // script position of the beat being compiled (node:beatIndex)
    function push(step, info) {
      ctx.n += 1;
      step.id = step.id || ('d' + ctx.n);
      if (step.say && !step.rk && curRk) step.rk = curRk;
      out.steps.push(step);
      out.plan.push(Object.assign({ id: step.id, node: node.id }, info || {}));
      return step;
    }
    function M(fn) { return { op: 'motion', fn: fn, args: Array.prototype.slice.call(arguments, 1) }; }
    function H(name, args) { return { op: 'hook', name: name, args: args }; }

    var env = sceneEnv(node, ctx.prevEnv);
    var flashUsed = false, heroLines = 0, peakUsed = false;
    var sfxUsedEmo = {}, lastEmoSfxAt = -9, prevEmoForSfx = null, memorySfxUsed = false;   // keeps emotion sounds sparse
    var fxUsed = {}, lastFxAt = -9, lastShakeAt = -9, beatNo = 0, heldFx = false;
    /** Effects must fit the scene: wind / frost only outdoors or under cover, lens flare only by day */
    function envAllows(need) {
      if (!need) return true;
      if (need === 'outside') return env.shelter !== 'indoor';
      if (need === 'day') return !env.night;
      return true;
    }
    /** Pick an effect / shake from cues; returns { ops, fx, shake, why } */
    function pickFx(text, role, emo) {
      beatNo += 1;
      var r = { ops: [], fx: null, shake: null, why: '' };
      var rule = null;
      for (var i = 0; i < FX_RULES.length; i++) {
        var R = FX_RULES[i];
        if ((R.who === 'any' || R.who === role) && R.re.test(text) && envAllows(R.need)) { rule = R; break; }
      }
      if (!rule && role === 'heroine' && EMO_FX[emo]) rule = EMO_FX[emo];
      if (!rule) return r;
      var fxOk = rule.fx && !fxUsed[rule.fx] && beatNo - lastFxAt >= 2;
      var shOk = rule.shake && !fxUsed[rule.shake] && beatNo - lastShakeAt >= 3;
      if (fxOk) { r.ops.push(H('camfx', { id: rule.fx })); r.fx = rule.fx; fxUsed[rule.fx] = 1; lastFxAt = beatNo; if (/blur_in|rain_on_lens|frost|desaturate|vignette_red|lens_flare|god_rays|scanlines/.test(rule.fx)) heldFx = true; }
      if (shOk) { r.ops.push(H('shake', { id: rule.shake })); r.shake = rule.shake; fxUsed[rule.shake] = 1; lastShakeAt = beatNo; }
      if (r.fx || r.shake) r.why = rule.why;
      else if (rule.fx || rule.shake) r.why = '';   // cooling down: don't repeat the same effect
      return r;
    }
    // Same multilingual rules as the environment (mood "dream" / "nervous" as well as 梦 / 紧张)
    var memoryMood = has(MEMORY_OR_DREAM, node.mood) || env.filter === 'memory';
    var tenseMood = has(TENSE, node.mood);

    // Her replies in free talk continue the same scene: no transition, no background change, no title card
    if (node._cont) env = ctx.prevEnv || env;
    if (!node._cont) {
    // ---- (1) transition ----
    var first = !ctx.prevEnv;
    // One transition per scene change. Fade to black / white (time skip, entering / leaving a memory)
    // uses a full-screen mask and swaps the background under it; other changes use no mask and rely on
    // the background's own entrance (dissolve / slide / push ...). Doing both looks like two transitions.
    var useMask = !first && (env.transition === 'fade_black' || env.transition === 'fade_white' || env.transition === 'iris');
    if (useMask) {
      var tms = TRANSITION_MS[env.transition] || 900;
      push({ hold: Math.round(tms / 2) + 100, ops: [H('transition', { id: env.transition })] },
        { kind: '转场', fx: env.transition, why: TRANSITION_WHY[env.transition] || '' });
    }

    // ---- (2) swap the environment under the mask ----
    // Background entrance style (dissolve for the same place, black or slide for a new place, white for
    // memories, push for tension, upward push for rooftops ...)
    var STG = (typeof window !== 'undefined') ? window.DemoVNStaging : null;
    var bgStyle = useMask ? null : STG ? STG.pickBg({ first: first, sameSetting: !!(ctx.prevEnv && samePlace(ctx.prevEnv.setting, node.setting)),
      memory: env.filter === 'memory', prevMemory: !!(ctx.prevEnv && ctx.prevEnv.filter === 'memory'),
      mood: node.mood, setting: node.setting, prevSetting: ctx.prevEnv && ctx.prevEnv.setting, index: ctx.n }) : null;
    if (bgStyle === 'fade_black' || bgStyle === 'fade_white') bgStyle = 'dissolve';   // black / white fades only go through the mask path
    // If the scene already has a generated background (bg_url in the script), show it directly instead of
    // going black or showing the classroom image first; only otherwise fall back to the built-in classroom
    // image or a shader background (the background layer is never left empty, to avoid a black screen).
    var bgName = node.bg_url || env.bg || null;
    // Same place and same time (day/night and rain unchanged) -> keep the previous background rather than a
    // differently styled image of the same place; change it only when night falls or rain starts / stops
    // (the picture really changed).
    var pe = ctx.prevEnv;
    var samePl = !!(pe && samePlace(pe.setting, node.setting));
    var keepBg = !!(samePl && pe.bgUsed && pe.night === env.night && pe.rain === env.rain && env.filter !== 'memory' && pe.filter !== 'memory');
    if (keepBg) bgName = pe.bgUsed;
    env.bgUsed = bgName;
    // Music: keep playing for the same place or mood category; change only on a new place plus a new
    // mood, entering / leaving a memory, or a time skip.
    var keepBgm = !!(pe && !useMask && (samePl || pe.mood === env.mood) && env.filter !== 'memory' && pe.filter !== 'memory');
    var envOps = [
      // No ready background for this scene: don't send a background exit; keep the old one until
      // scene_media swaps in a fallback / generated image, so the screen never goes black.
      (bgName && !keepBg) ? { op: 'bg', name: bgName, fade: first ? 1200 : 0, dim: node.bg_url ? 1 : env.dim, style: bgStyle } : { op: 'wait' },
      { op: 'fxbg', name: node.bg_url ? null : env.fxbg },
      H('filter', { id: env.filter, ms: first ? 1200 : 0 }),
      H('particles', { id: env.particles, layer: env.particleLayer }),
      keepBgm ? { op: 'wait' } : { op: 'bgm', name: env.bgm, fade: 1200 },
      { op: 'sfx', name: 'sfx_rain_loop', on: env.sfxRain, gain: env.rainGain },
      // Generated scene media (background + BGM); does nothing when disabled / not ready, defaults above apply
      H('scene_media', { node: node.id, lines: (node.beats || []).length, bg_url: keepBg ? bgName : (node.bg_url || null), style: bgStyle,
                         keepBg: keepBg, keepBgm: keepBgm && !node.bgm_url, bgm_url: node.bgm_url || null })
    ];
    if (st.cinema) { envOps.push(H('screenfx', { id: 'cinema', on: false })); st.cinema = false; }
    if (st.dutch) { envOps.push(M('dutch', 0, { duration: 0 })); st.dutch = 0; }
    var establish = first || (env.transition !== 'dissolve' && !samePl);
    if (samePl && !first && !useMask) env.why.push('同一个地方接着演（' + env.place + '）：她留在画面上，背景' + (keepBg ? '沿用上一场' : '换成新的时间 / 天气') + '，配乐' + (keepBgm ? '接着放' : '换'));
    else if (keepBgm) env.why.push('氛围没变：配乐接着放，不每场一换');
    var envWhy = [];
    if (establish) {
      envOps.push(M('shot', 'W', { duration: 0 }));
      st.visible = false; st.shot = 'W';
      envWhy.push('新地点先给空镜交代环境（establishing shot）：观众先知道「在哪」，人物再出场');
    } else {
      envOps.push(M('shot', 'MS', { duration: 0 }));
      st.visible = true; st.shot = 'MS';
      envWhy.push('同一地点接续：遮罩下复位到中景，不把上一节的特写带进来');
    }
    envWhy = envWhy.concat(env.why);
    if (node.title) envOps.push({ op: 'title', text: node.title, inMs: 600, holdMs: 1100, outMs: 600 });
    push({ hold: node.title ? 2300 : 900, ops: envOps },
      { kind: '场景', scene: node.title || node.id, bg: env.bg || env.fxbg, filter: env.filter,
        particles: env.particles, bgm: env.bgm, camera: st.shot, why: envWhy.join('；'),
        optional: !!node.optional, memory: node.memory || null });
    st.since = 9;
    }

    // ---- (3) line by line ----
    var prevKind = null;
    var cgOpen = null;   // { left: lines the CG still covers }
    function closeCg(reason) {
      if (!cgOpen) return;
      cgOpen = null;
      push({ hold: 700, ops: [H('cg_hide', { fade: 600 })] },
        { kind: '插图收起', why: reason || '插图交代完了：淡出，立绘回到画面' });
    }
    node.beats.forEach(function (b, bi) {
      curRk = node.id + ':' + bi;
      var text = sub(b.text);
      var cues = cuesOf(text);
      if (cgOpen) {
        cgOpen.left -= 1;
        if (cgOpen.left < 0) closeCg();
      }
      if (b.cg) {
        closeCg('下一张插图要出来了，先收起上一张');
        var prevLines = node.beats.slice(Math.max(0, bi - 2), bi).map(function (x) { return sub(x.text); });
        var cgArgs = { node: node.id, beat: bi, kind: b.cg.kind, show: sub(b.cg.show), because: sub(b.cg.because),
                       line: text, before: prevLines, scene: [node.setting, node.time, node.weather, node.mood].filter(Boolean).join('，') };
        if (b.cg.url) cgArgs.url = b.cg.url;
        var cam0 = cgCamFor(b.cg.kind, text, b.emotion, 0, b.cg.hold, !!b.peak);
        if (cam0) cgArgs.cam = { z: cam0.z, x: cam0.x, y: cam0.y, to: cam0.to, ms: 4200 };
        // Variants: tell the player which heroine emotions occur while this CG is up, so it can
        // prepare expression variants of the same image
        if (b.cg.kind !== 'item' && b.cg.kind !== 'cutin') {
          cgArgs.emotions = node.beats.slice(bi, bi + b.cg.hold)
            .filter(function (x) { return isHeroine(x.who); })
            .map(function (x) { return x.emotion || inferEmotion(sub(x.text)) || 'neutral'; })
            .filter(function (e, i, a) { return a.indexOf(e) === i; });
        }
        push({ hold: 1100, ops: [H('cg_show', cgArgs), H('sfx', { id: b.cg.kind === 'memory' ? 'sfx_flash' : (b.cg.kind === 'cutin' ? 'sfx_choice' : 'sfx_cg') })] },
          { kind: '插图', cg: b.cg.kind, text: text,
            why: CG_KINDS[b.cg.kind] + '「' + sub(b.cg.show) + '」——前因：' + sub(b.cg.because) +
                 '；这一句起共 ' + b.cg.hold + ' 句台词都在说这件事，说完图淡出、立绘回来' + (cam0 ? '；运镜：' + cam0.why : '') });
        cgOpen = { left: b.cg.hold - 1, kind: b.cg.kind, idx: 0, total: b.cg.hold };   // hold = total lines covered, including the one that shows it
      } else if (cgOpen) {
        cgOpen.idx += 1;
      }
      // While a CG is up, camera / expression go to the CG (the sprite has exited; acting would happen off screen)
      var cgNow = cgOpen && cgOpen.kind !== 'cutin' ? cgOpen : null;
      if (cgNow && cgNow.idx > 0) {
        var cemo = isHeroine(b.who) ? (b.emotion || inferEmotion(text) || null) : null;
        var cc = cgCamFor(cgNow.kind, text, cemo, cgNow.idx, cgNow.total, !!b.peak);
        var cops = [];
        if (cc) cops.push(H('cg_cam', cc.to ? { to: cc.to, ms: cc.ms } : {}));
        if (cemo) cops.push(H('cg_face', { emotion: cemo }));
        if (cops.length) push({ hold: 0, ops: cops }, { kind: '插图运镜', text: text,
          why: (cc ? cc.why : '') + (cemo ? '；插图差分：她的表情换成「' + (EMOTION_LABEL[cemo] || cemo) + '」' : '') });
      }

      // Narration
      if (b.who === null) {
        var nops = [], act = null, nwhy = '旁白：镜头不动，让文字自己说话';
        if (st.visible && opts.matchAction && /她/.test(text) && !cgNow) {
          act = opts.matchAction(text);
          if (act && /^stage\./.test(act)) act = null;
          // Full-body / two-person actions the sprite cannot do (holding hands, hugging, crouching,
          // handing something over ...): don't force a similar small gesture
          if (act && BODY_ONLY.test(text)) { nwhy = '旁白写的是立绘做不到的动作（' + (text.match(BODY_ONLY) || [''])[0] + '）：不硬演，镜头不动'; act = null; }
          if (act) { nops.push(H('act', { id: act })); nwhy = '旁白描写了她的动作 → 让她演出来（' + act + '）'; }
        }
        if (st.visible && memoryMood) { nops.push(M('drift', { duration: 4000, amount: 0.025 })); nwhy += '；回忆段落镜头持续缓慢漂移'; }
        var nfx = pickFx(text, 'narr', null);
        nops = nops.concat(nfx.ops);
        if (nfx.why) nwhy += '；' + nfx.why;
        if (nfx.shake && /impact|explosion|fall_land|slam_door/.test(nfx.shake)) { nops.push(H('sfx', { id: 'sfx_impact' })); nwhy += '；音效：冲击，和震屏同一拍'; }
        else if (/回忆起|想起了|那时候|很多年前/.test(text) && !memorySfxUsed) { nops.push(H('sfx', { id: 'sfx_flash' })); memorySfxUsed = true; nwhy += '；音效：进入回忆的风声'; }
        push({ say: { who: '', text: text, reveal: { narration: true, mood: node.mood } }, ops: nops },
          { kind: '旁白', camera: st.shot, action: act, text: text, why: nwhy, camfx: nfx.fx, shake: nfx.shake });
        st.since += 1; prevKind = 'narr';
        return;
      }

      // Heroine
      if (isHeroine(b.who)) {
        heroLines += 1;
        if (!st.visible) {
          // Entrance style picked from the mood / her first line's emotion, never the same one twice in a row
          var STG2 = (typeof window !== 'undefined') ? window.DemoVNStaging : null;
          var est = STG2 ? STG2.pickEntrance({ mood: node.mood, emotion: b.emotion || inferEmotion(text), memory: memoryMood,
                                             side: st.side, prev: st.entrances || [] }) : null;
          st.entrances = (st.entrances || []).concat(est ? [est] : []).slice(-3);
          var ED = est && STG2.ENTRANCES[est];
          push({ hold: ED ? ED.ms + 150 : 1000, ops: [M('enter', { from: st.side, shot: 'MS', duration: 900, overshoot: 0.06, style: est }), H('sfx', { id: 'sfx_enter', delay: 80 })] },
            { kind: '入画', camera: 'MS', from: st.side,
              why: ED ? '出场「' + ED.name + '」：' + ED.why
                      : '她第一次开口前从画面' + (st.side === 'right' ? '右' : '左') + '侧滑入、落在中景（左右交替，避免重复）' });
          st.side = st.side === 'right' ? 'left' : 'right';
          st.visible = true; st.shot = 'MS'; st.since = 0;
        }
        var emo = b.emotion || st.lastEmotion || 'neutral';
        var f = { emo: emo, text: text, peak: !!b.peak && !peakUsed, cues: cues, prev: prevKind, idx: heroLines - 1,
                  since: st.since, shot: st.shot, mood: node.mood, ecuUsed: st.ecuUsed, flashUsed: flashUsed, dutch: st.dutch };
        var rule = null, cue = null;
        for (var ri = 0; ri < SHOT_RULES.length; ri++) {
          var hit = SHOT_RULES[ri].test(f);
          if (hit) { rule = SHOT_RULES[ri]; cue = hit; break; }
        }
        var cam = rule.cam(f);
        var why = rule.why(f, cue);
        // Anti-jitter: right after a shot change, only strong cues change it again
        if (cam.shot && cam.shot !== st.shot && !cam.strong && st.since < 1) {
          why = '本想' + (SHOT_ORDER[cam.shot] > SHOT_ORDER[st.shot] ? '推' : '拉') + '到' + SHOT_LABEL[cam.shot] +
                '（' + rule.name + '），但上一句刚换过景别——连续变化会让观众晕，先保持一拍';
          cam = { shot: st.shot };
        }

        // Pause before the peak
        if (cam.pause) {
          push({ hold: cam.pause, ops: [] }, { kind: '停顿', rule: rule.id,
            why: '「間」：' + (cam.pause >= 600 ? '最关键的一句之前，沉默比任何镜头都有力' : '在情绪顶点前留白，让观众先感到悬念') });
        }
        // Camera beat (stage-exclusive)
        if (cam.shot && cam.shot !== st.shot) {
          var shotOps = [M('shot', cam.shot, { duration: cam.dur || 600, ease: cam.ease || 'inout', dx: cam.dx === undefined ? 0 : cam.dx })];
          // "Approach" sound: only when pushing in to MCU / CU and not on a peak push (peaks belong to silence)
          if (SHOT_ORDER[cam.shot] >= SHOT_ORDER.MCU && SHOT_ORDER[cam.shot] > SHOT_ORDER[st.shot] && !f.peak) shotOps.push(H('sfx', { id: 'sfx_approach' }));
          push({ hold: (cam.dur || 600) + 80, ops: shotOps },
            { kind: SHOT_ORDER[cam.shot] < SHOT_ORDER[st.shot] ? '拉镜' : '推镜', camera: cam.shot, rule: rule.id,
              ease: cam.ease, dur: cam.dur, why: why });
          if (cam.shot === 'ECU') st.ecuUsed = true;
          st.shot = cam.shot; st.since = 0;
        }
        if (cam.recoil) {
          push({ hold: 560, ops: [M('recoil', { duration: 520, depth: 0.92 })] },
            { kind: '后缩', camera: st.shot, rule: rule.id, why: '恐惧的身体本能：她向后缩半步' });
        }

        // Line beat (expression + action + camera texture + effects)
        var ops = [];
        var action = b.action || (opts.matchAction ? opts.matchAction(text) : null);
        if (action && /^stage\./.test(action)) action = null;
        if (action && !b.action && BODY_ONLY.test(text)) action = null;   // don't force actions the sprite cannot do
        if (cgNow) action = null;                                           // CG is up, sprite is off screen
        if (action) ops.push(H('act', { id: action }));
        if (b.emotion || !st.lastEmotion || emo !== st.lastEmotion || action) ops.push(M('expression', emo, { duration: 380 }));
        st.lastEmotion = emo;
        if (!action && heroLines % 3 === 0 && !STRONG[emo] && emo !== 'shy' && emo !== 'sad') ops.push(M('blink', { times: 1 }));
        if (cam.dutch !== undefined && cam.dutch !== st.dutch) { ops.push(M('dutch', cam.dutch, { duration: 600 })); st.dutch = cam.dutch; }
        if (cam.handheld) ops.push(M('handheld', { duration: 1400, amp: 0.004 }));
        else if (tenseMood) ops.push(M('handheld', { duration: 1000, amp: 0.0025 }));
        if (cam.drift) ops.push(M('drift', { duration: 3500, amount: cam.drift }));
        else if (memoryMood && !cam.shot) ops.push(M('drift', { duration: 4000, amount: 0.025 }));
        if (cam.cinema && !st.cinema) { ops.push(H('screenfx', { id: 'cinema', on: true })); st.cinema = true; }
        if (cam.cinemaOff && st.cinema) { ops.push(H('screenfx', { id: 'cinema', on: false })); st.cinema = false; }
        var fx = cam.fx || null;
        if (fx === 'flash_white') flashUsed = true;
        if (fx) ops.push(H('screenfx', { id: fx }));
        var hfx = pickFx(text, 'heroine', emo);
        ops = ops.concat(hfx.ops);
        var esfx = EMO_SFX[emo];
        var sfxWhy = '';
        if (esfx && emo !== prevEmoForSfx && !f.peak && !cam.pause && !sfxUsedEmo[esfx] && (bi - lastEmoSfxAt) >= 3 &&
            !(hfx.shake && esfx === 'sfx_angry')) {
          ops.push(H('sfx', { id: esfx, delay: 120 }));
          sfxUsedEmo[esfx] = true; lastEmoSfxAt = bi; sfxWhy = SFX_WHY[esfx];
        }
        prevEmoForSfx = emo;
        if (hfx.shake && /impact|explosion|fall_land|slam_door/.test(hfx.shake)) { ops.push(H('sfx', { id: 'sfx_impact' })); sfxWhy = sfxWhy || '冲击：低频重击，和震屏同一拍'; }

        var step = { say: { who: displayName(b.who), text: text, reveal: { emotion: emo, mood: node.mood, peak: !!f.peak } }, ops: ops };
        if (b.choice) step.choice = compileBeatChoice(b.choice);
        var lineWhy = (cam.shot && cam.shot !== f.shot) || cam.recoil ? '表情「' + EMOTION_LABEL[emo] + '」' + (action ? '，动作 ' + action : '') : why;
        if (hfx.why) lineWhy += '；' + hfx.why;
        if (sfxWhy) lineWhy += '；音效：' + sfxWhy;
        push(step, { kind: f.peak ? '高潮' : '台词', who: displayName(b.who), camera: st.shot, rule: rule.id,
                     expression: emo, action: action, fx: fx, camfx: hfx.fx, shake: hfx.shake, text: text, choice: !!b.choice,
                     why: lineWhy });
        if (f.peak) peakUsed = true;
        st.since += 1; prevKind = 'heroine';
        return;
      }

      // Player / support character
      var lops = [], react = null, lwhy = '对方说话时镜头不动，留给她的反应';
      if (st.visible) {
        for (var li = 0; li < LISTEN_RULES.length; li++) {
          var L = LISTEN_RULES[li];
          if (L.re.test(text)) {
            if (L.emo && L.emo !== st.lastEmotion) { lops.push(M('expression', L.emo, { duration: 380 })); st.lastEmotion = L.emo; }
            if (L.act) lops.push(H('act', { id: L.act }));
            if (L.blink) lops.push(M('blink', { times: 1 }));
            react = L.act || L.emo || 'blink';
            lwhy = L.why;
            break;
          }
        }
        if (!react && bi % 2 === 1) { lops.push(M('blink', { times: 1 })); react = 'blink'; lwhy = '她在听：自然地眨眼'; }
      }
      var role = castById[b.who] && castById[b.who].role === 'player' ? '玩家' : '配角';
      var pfx = pickFx(text, 'other', null);
      lops = lops.concat(pfx.ops);
      if (pfx.why) lwhy += '；' + pfx.why;
      var ps = { say: { who: displayName(b.who), text: text }, ops: lops };
      if (b.choice) ps.choice = compileBeatChoice(b.choice);
      push(ps, { kind: role, who: displayName(b.who), camera: st.shot, action: react, text: text, why: lwhy });
      st.since += 1; prevKind = role === '玩家' ? 'player' : 'support';
    });

    // Ending stills stay until the ending card; other CGs close before the node ends, not carried into the next scene
    curRk = null;
    if (cgOpen && !node.ending) closeCg('这一节结束：插图收起，不带到下一个场景');
    if (heldFx) out.steps[out.steps.length - 1].ops.push(H('camfx_clear', {}));
    ctx.prevEnv = env;

    function compileBeatChoice(choice) {
      return { options: choice.map(function (o, oi) {
        return { text: sub(o.text), steps: (o.reply || []).map(function (r, ri) {
          var ops = [];
          if (isHeroine(r.who)) ops.push(M('expression', r.emotion || inferEmotion(r.text) || 'happy', { duration: 380 }));
          ctx.n += 1;
          return { id: 'c' + ctx.n + '-' + oi + '-' + ri, rk: curRk ? curRk + ':' + oi + ':' + ri : null,
                   say: { who: displayName(r.who), text: sub(r.text) }, ops: ops };
        }) };
      }) };
    }

    return { push: push, M: M, H: H, sub: sub };
  }

  function compileEnding(ctx, node, out, tools) {
    var st = ctx.st, push = tools.push, M = tools.M, H = tools.H;
    var en = node.ending || { type: 'normal', title: ENDING_LABEL.normal };
    var closing = [];
    if (st.cinema) { closing.push(H('screenfx', { id: 'cinema', on: false })); st.cinema = false; }
    if (st.dutch) { closing.push(M('dutch', 0, { duration: 400 })); st.dutch = 0; }
    if (closing.length) push({ hold: 450, ops: closing }, { kind: '收束', why: '结局前把画面回正、收起黑边' });
    if (st.visible) {
      push({ hold: 1200, ops: [M('exit', { dx: 40, scale: 0.92, duration: 1000 }), H('sfx', { id: 'sfx_exit' }), { op: 'bgm', name: null, fade: 1500 },
                               { op: 'sfx', name: 'sfx_rain_loop', on: false }] },
        { kind: '退场', why: '故事讲完，她退出画面，音乐淡出' });
      st.visible = false;
    }
    var tid = en.type === 'bad' ? 'fade_black' : (en.type === 'true' ? 'fade_white' : 'iris');
    push({ hold: 600, ops: [H('transition', { id: tid })] }, { kind: '转场', fx: tid,
      why: en.type === 'bad' ? '坏结局：黑场，干脆利落' : (en.type === 'true' ? '真结局：白场，像光' : '结局：圆形收拢，故事收回到中心') });
    push({ hold: 3000, ops: [
      // Ending card sits over the last scene (background dimmed, not cleared to black)
      H('bg_dim', { dim: 0.45, ms: 900 }),
      H('filter', { id: 'none', ms: 0 }), H('particles', { id: 'none' }),
      H('ending', { node: node.id, type: en.type, title: en.title }),
      H('sfx', { id: en.type === 'bad' ? 'sfx_sad' : 'sfx_ending', delay: 500 }),
      { op: 'title', text: '— ' + (en.title || ENDING_LABEL[en.type]) + ' —\n' + ENDING_LABEL[en.type] + ' · ' + ctx.story.title,
        inMs: 700, holdMs: 1600, outMs: 500 },
      { op: 'end' }
    ] }, { kind: '结局', ending: en.type, scene: en.title, why: '结局卡：' + ENDING_LABEL[en.type] + '「' + en.title + '」' });
  }

  /**
   * Return to a node that has already played. Only signal "back here": in the same place nothing changes
   * (background / music / sprite continue); from a different place, restore this node's environment. Then one
   * bridging narration line ("back to the earlier topic"), followed by the choices as usual.
   */
  function compileReturn(ctx, node, out) {
    var names = ctx.names;
    function sub(t) { return str(t).replace(/\{heroine\}/g, names.heroine).replace(/\{player\}/g, names.player); }
    function H(name, args) { return { op: 'hook', name: name, args: args }; }
    function M(fn) { return { op: 'motion', fn: fn, args: Array.prototype.slice.call(arguments, 1) }; }
    function push(step, info) {
      ctx.n += 1;
      step.id = step.id || ('d' + ctx.n);
      out.steps.push(step);
      out.plan.push(Object.assign({ id: step.id, node: node.id }, info || {}));
      return step;
    }
    var pe = ctx.prevEnv;
    if (!(pe && samePlace(pe.setting, node.setting))) {
      // The side route went elsewhere: restore the environment (background / filter / particles / music), no title card
      var env = sceneEnv(node, pe);
      var bg = node.bg_url || env.bg || null;
      var ops = [H('transition', { id: 'dissolve' })];
      if (bg) ops.push({ op: 'bg', name: bg, fade: 0, dim: node.bg_url ? 1 : env.dim });
      ops.push(H('filter', { id: env.filter, ms: 0 }), H('particles', { id: env.particles, layer: env.particleLayer }),
               { op: 'bgm', name: env.bgm, fade: 1200 },
               H('scene_media', { node: node.id, lines: 0, bg_url: node.bg_url || null, keepBgm: false, bgm_url: node.bgm_url || null }));
      env.bgUsed = bg;
      ctx.prevEnv = env;
      push({ hold: 900, ops: ops }, { kind: '回到', scene: node.title || node.id, why: '支线结束，回到「' + (node.title || node.setting) + '」——不重演这一节，只把环境换回来' });
    }
    if (!ctx.st.visible) {
      push({ hold: 900, ops: [M('enter', { from: ctx.st.side, shot: 'MS', duration: 700 })] }, { kind: '入画', why: '回到这里，她重新回到画面' });
      ctx.st.visible = true; ctx.st.shot = 'MS';
    }
    var line = node.title ? '……话题回到了「' + sub(node.title) + '」。' : '……话题又回到了刚才。';
    push({ say: { who: '', text: line, reveal: { narration: true } }, ops: [] },
      { kind: '旁白', text: line, why: '支线结束回到分岔点：一句过渡，不重复前面的台词' });
    return { push: push, M: M, H: H, sub: sub };
  }

  /** Whether this node offers free talk. Uses the script's `talk`; with opts.talk === 'choices', choice nodes without one fall back to the summary */
  function talkOf(ctx, node) {
    if (node.ending || ctx.opts.talk === false) return null;
    if (node.talk) return node.talk;
    if (ctx.opts.talk === 'choices' && (node.choices || []).length && !node.optional) return { goal: node.summary || '', hint: '', turns: 3 };
    return null;
  }

  /** Compile her free-talk replies into steps (same director rules: expression / action / camera / CG), continuing the current scene */
  function compileTalk(ctx, nodeId, beats) {
    var n = ctx.story.nodes[nodeId] || {};
    var norm = normalizeStory({ cast: ctx.story.cast, start: 't', nodes: [{ id: 't', title: n.title, setting: n.setting, time: n.time, weather: n.weather, mood: n.mood, beats: beats, ending: null }] },
                              { names: ctx.opts.names, actionExists: ctx.opts.actionExists });
    var tn = norm.story.nodes.t;
    if (!tn) return [];
    // A CG on the first reply line is set up by the player's message (not the node start); restore it if normalization dropped it
    if (beats[0] && beats[0].cg && tn.beats[0] && !tn.beats[0].cg) { var c0 = normCg(beats[0].cg); if (c0) tn.beats[0].cg = c0; }
    var out = { steps: [], plan: [] };
    compileNode(ctx, Object.assign({}, tn, { id: nodeId, _cont: true }), out);
    out.steps.forEach(function (st) { delete st.rk; st.talkLine = true; });
    return out.steps;
  }

  /** Compile a chain from nodeId: inline unconditional `next` links until a choice / route / ending */
  function compileChain(ctx, nodeId, out) {
    var visited = {};
    var id = nodeId;
    while (id && ctx.story.nodes[id]) {
      var node = ctx.story.nodes[id];
      visited[id] = true;
      // Returning to the branch node after a side route: its body already played, so go straight to its choices
      var replay = !!ctx.played[id];
      ctx.seen[id] = true;
      ctx.played[id] = true;
      var tools = replay ? compileReturn(ctx, node, out) : compileNode(ctx, node, out);
      if (node.ending) { compileEnding(ctx, node, out, tools); break; }
      var talk = talkOf(ctx, node);
      if (talk && !replay) {
        tools.push({ hold: 0, ops: [], talk: Object.assign({ node: node.id }, talk) },
          { kind: '自由对话', why: '这一节演完，把话筒交给你：自己打字跟她说，她按这一节的处境回应' + (talk.goal ? '（她在意：' + talk.goal + '）' : '') +
            '；最多 ' + talk.turns + ' 轮，好感变化会影响后面的分流' });
      }
      // Convention: seen side routes vanish from the choices; if all are hidden, skip the menu and take the first choice
      var avail = (node.choices || []).filter(function (c) {
        var tgt = ctx.story.nodes[c.goto];
        return !(tgt && tgt.optional && ctx.seen[c.goto]);
      });
      if (node.choices && node.choices.length && !avail.length) {
        tools.push({ hold: 0, ops: [tools.H('goto', { node: node.choices[0].goto, from: node.id })] }, { kind: '跳转' });
        break;
      }
      if (avail.length) {
        var options = avail.map(function (c) {
          return { text: (c.optional ? '【支线】' : '') + tools.sub(c.text),
                   steps: [{ id: 'g' + (ctx.n += 1), hold: 0, ops: [tools.H('goto', { node: c.goto, effects: c.effects || null, from: node.id })] }] };
        });
        var last = out.steps[out.steps.length - 1];
        if (last && last.talk && !last.choice) {
          last.choice = { options: options };   // show choices after the chat (or "continue story")
          out.plan[out.plan.length - 1].choices = avail.map(function (c) { return c.text; });
        } else if (last && last.say && !last.choice) {
          last.choice = { options: options };
          out.plan[out.plan.length - 1].choices = avail.map(function (c) { return c.text; });
        } else {
          tools.push({ say: { who: '', text: '——' }, choice: { options: options }, ops: [] },
            { kind: '选项', choices: avail.map(function (c) { return c.text; }), why: '把选择交给玩家' });
        }
        out.plan[out.plan.length - 1].why = (out.plan[out.plan.length - 1].why || '') + '；这里出现选项（' + avail.length + ' 个）';
        break;
      }
      if (node.route && node.route.length) {
        tools.push({ hold: 0, ops: [tools.H('route', { node: node.id, route: node.route })] },
          { kind: '分流', why: '按之前的选择（好感 / 标记）自动走向不同的后续', route: node.route });
        break;
      }
      if (node.next) {
        // Node has free talk: compile the following node after the chat (director state stays here, and
        // affection gained while chatting must count)
        if (visited[node.next] || (talk && !replay)) {
          tools.push({ hold: 0, ops: [tools.H('goto', { node: node.next, from: node.id })] }, { kind: '跳转' });
          break;
        }
        id = node.next;
        continue;
      }
      compileEnding(ctx, node, out, tools);   // no continuation = normal ending
      break;
    }
    return out;
  }

  /**
   * compile(script, opts) -> { meta, steps, plan, story, repairs, runtime }
   *   steps: steps from the start node (choices carry a goto hook; the runtime compiles targets on demand)
   *   plan : whole-story preview (each node compiled once in graph order, with node field and reasons)
   */
  function compile(input, opts) {
    opts = opts || {};
    var norm = normalizeStory(input, { names: opts.names, actionExists: opts.actionExists });
    var story = norm.story;
    var ctx = makeCtx(story, opts);
    var out = { steps: [], plan: [] };
    if (story.start) compileChain(ctx, story.start, out);
    var preview = previewPlan(story, opts);
    var linear = !story.order.some(function (id) { var n = story.nodes[id]; return n.choices || n.route; });
    return {
      meta: { title: story.title, version: 'director-2', totalBeats: out.steps.length },
      steps: out.steps,
      plan: linear ? out.plan : preview.plan,
      nodePlans: preview.byNode,
      story: story,
      script: normalize(input, { names: opts.names, actionExists: opts.actionExists }).script,
      repairs: norm.repairs,
      runtime: createRuntime(story, opts, ctx)
    };
  }

  /** Whole-graph preview: compile each node once in BFS order (entry state taken from the first predecessor) */
  function previewPlan(story, opts) {
    var byNode = {}, plan = [];
    if (!story.start) return { plan: plan, byNode: byNode };
    var queue = [story.start], seen = {}, prevEnvOf = {}, prevStOf = {};
    seen[story.start] = true;
    while (queue.length) {
      var id = queue.shift();
      var node = story.nodes[id];
      var ctx = makeCtx(story, opts);
      if (prevEnvOf[id]) { ctx.prevEnv = prevEnvOf[id]; ctx.st = clone(prevStOf[id]); }
      var out = { steps: [], plan: [] };
      var tools = compileNode(ctx, node, out);
      var outs = [];
      if (node.next) outs.push(node.next);
      (node.choices || []).forEach(function (c) { outs.push(c.goto); });
      (node.route || []).forEach(function (r) { outs.push(r.goto); });
      if (node.ending || !outs.length) compileEnding(ctx, node, out, tools);
      byNode[id] = out.plan;
      plan = plan.concat(out.plan);
      outs.forEach(function (o) {
        if (!seen[o] && story.nodes[o]) {
          seen[o] = true; queue.push(o);
          prevEnvOf[o] = ctx.prevEnv; prevStOf[o] = clone(ctx.st);
        }
      });
    }
    return { plan: plan, byNode: byNode };
  }

  // ================================================================== runtime (choices / routes / endings)
  function evalCond(cond, vars) {
    if (!cond) return true;
    if (cond.flag) return !!vars.flags[cond.flag];
    if (cond.affection !== undefined) {
      var m = /^(>=|<=|>|<|==)?\s*(-?\d+)$/.exec(str(cond.affection).trim());
      if (!m) return false;
      var v = Number(m[2]), a = vars.affection;
      switch (m[1] || '>=') {
        case '>=': return a >= v; case '<=': return a <= v; case '>': return a > v;
        case '<': return a < v; case '==': return a === v;
      }
    }
    return false;
  }

  function createRuntime(story, opts, ctx) {
    ctx = ctx || makeCtx(story, opts || {});
    var vars = { affection: 0, flags: {}, path: [story.start], endings: [] };
    function stepsFor(nodeId) {
      var out = { steps: [], plan: [] };
      compileChain(ctx, nodeId, out);
      return out.steps;
    }
    return {
      vars: vars,
      goto: function (args) {
        args = args || {};
        var ef = args.effects || {};
        if (ef.affection) vars.affection += ef.affection;
        if (ef.flag) vars.flags[ef.flag] = true;
        vars.path.push(args.node);
        return stepsFor(args.node);
      },
      route: function (args) {
        var routes = (args && args.route) || [];
        for (var i = 0; i < routes.length; i++) {
          if (evalCond(routes[i]['if'], vars)) { vars.path.push(routes[i].goto); return stepsFor(routes[i].goto); }
        }
        return [];
      },
      ending: function (args) { vars.endings.push(args); return []; },
      // Free talk: compile replies into steps; record affection / flags for this run (used by later routing)
      talkSteps: function (nodeId, beats, effects) {
        var ef = effects || {};
        if (ef.affection) vars.affection += ef.affection;
        if (ef.flag) vars.flags[ef.flag] = true;
        return compileTalk(ctx, nodeId, beats);
      },
      reset: function () { vars.affection = 0; vars.flags = {}; vars.path = [story.start]; vars.endings = []; ctx.seen = {}; ctx.played = {}; }
    };
  }

  // ================================================================== text format
  /*
   * Plain-text script syntax (the keywords are Chinese and are parsed literally):
   *   "# title"                                              story title
   *   "@<role keyword> name | support"                       optional: declare a support character
   *   "[<node keyword>] id | title | place | time | weather | mood"        story node
   *   "[<side-route keyword>] id | title | place | time | weather | mood"  optional side-route node
   *   "<narrator>: text" / "Name(emotion|gest.cover_mouth): line" / "!Name(emotion): line"   ("!" marks the node's peak)
   *   "> text -> node_id (+<affection>1) (#flag)"            choice jumping to a node; parentheses are effects
   *   ">> text -> side1"                                     side-route choice
   *   "-> next_id"                                           unconditional continuation
   *   "?? <affection>>=2 -> good_end" / "?? -> normal_end"   routing
   *   "[<ending keyword>] good | title"                      this node is an ending: true / good / normal / bad
   *   "> option => Name(emotion): reply"                     legacy: inline mini-choice, returns to the main line
   *   "[<scene keyword>] title | place | time | weather | mood"   legacy: linear scene, auto-chained in order
   *   "[<CG keyword>] kind | picture | setup | hold lines"   attaches to the next line
   *   "[<talk keyword>] goal | hint | turns"                 free talk for the current node
   * Full-width brackets / colons / bars are accepted as well; see the regexes below for the exact keywords.
   */
  var LINE_RE = /^(!?)\s*([^（(：:>\-?\[@#]{1,12}?)\s*(?:[（(]([^）)]*)[）)])?\s*[：:]\s*(.+)$/;

  function parseText(text) {
    var out = { title: '', cast: [], nodes: [], start: null };
    var cur = null, last = null, linear = true, autoN = 0, pendingCg = null;
    function newNode(id, f, optional, isScene) {
      autoN += 1;
      cur = { id: id || ('s' + autoN), title: f[0] || '', setting: f[1] || '', time: f[2] || '',
              weather: f[3] || '', mood: f[4] || '', beats: [] };
      if (optional) cur.optional = true;
      if (isScene) cur._scene = true;
      out.nodes.push(cur);
      if (!out.start) out.start = cur.id;
      last = null;
    }
    str(text).split(/\r?\n/).forEach(function (raw) {
      var line = raw.trim();
      if (!line) return;
      if (/^#(?!#)/.test(line) && !/^#\S*\)/.test(line)) { out.title = line.replace(/^#+\s*/, ''); return; }
      var am = /^@角色\s*(.+)$/.exec(line);
      if (am) {
        var af = am[1].split(/[|｜]/).map(function (x) { return x.trim(); });
        out.cast.push({ id: 'c_' + af[0], name: af[0], role: af[1] || 'support' });
        return;
      }
      var nm = /^[\[【]\s*(节点|支线)\s*[\]】]\s*(.*)$/.exec(line);
      if (nm) {
        linear = false;
        var f = nm[2].split(/[|｜]/).map(function (x) { return x.trim(); });
        newNode(f[0], f.slice(1), nm[1] === '支线', false);
        return;
      }
      var sm = /^[\[【]\s*场景\s*[\]】]\s*(.*)$/.exec(line);
      if (sm) { newNode(null, sm[1].split(/[|｜]/).map(function (x) { return x.trim(); }), false, true); return; }
      var em = /^[\[【]\s*结局\s*[\]】]\s*(.*)$/.exec(line);
      if (em && cur) {
        var ef = em[1].split(/[|｜]/).map(function (x) { return x.trim(); });
        var tmap = { '真': 'true', '真结局': 'true', '好': 'good', '好结局': 'good', '普通': 'normal', '坏': 'bad', '坏结局': 'bad' };
        cur.ending = { type: ENDING_LABEL[ef[0]] ? ef[0] : (tmap[ef[0]] || 'normal'), title: ef[1] || '' };
        return;
      }
      var tkm = /^[\[【]\s*对话\s*[\]】]\s*(.*)$/.exec(line);
      if (tkm && cur) {
        var tf = tkm[1].split(/[|｜]/).map(function (x) { return x.trim(); });
        cur.talk = { goal: tf[0] || '', hint: tf[1] || '', turns: Number(tf[2]) || 3 };
        return;
      }
      var cgm = /^[\[【]\s*插图\s*[\]】]\s*(.*)$/.exec(line);
      if (cgm) {
        var cf2 = cgm[1].split(/[|｜]/).map(function (x) { return x.trim(); });
        var kmap = { '事件': 'event', '道具': 'item', '回忆': 'memory', '结局': 'ending', '特写': 'cutin' };
        pendingCg = { kind: kmap[cf2[0]] || cf2[0], show: cf2[1] || '', because: cf2[2] || '', hold: Number(cf2[3]) || 2 };
        return;
      }
      if (!cur) newNode(null, [], false, true);
      var nx = /^(?:->|→)\s*(\S+)\s*$/.exec(line);
      if (nx) { cur.next = nx[1]; return; }
      var rt = /^\?\?\s*(.*?)\s*(?:->|→)\s*(\S+)\s*$/.exec(line);
      if (rt) {
        var r = { goto: rt[2] };
        var cond = rt[1];
        var ca = /好感\s*(>=|<=|>|<|==)?\s*(-?\d+)/.exec(cond);
        var cf = /#(\S+)/.exec(cond);
        if (ca) r['if'] = { affection: (ca[1] || '>=') + ca[2] };
        else if (cf) r['if'] = { flag: cf[1] };
        cur.route = cur.route || []; cur.route.push(r);
        return;
      }
      var ch = /^(>>?)\s*(.+?)\s*(?:->|→)\s*(\S+)\s*(.*)$/.exec(line);
      if (ch && !/=>/.test(line)) {
        var c = { text: ch[2], goto: ch[3] };
        if (ch[1] === '>>') c.optional = true;
        var rest = ch[4] || '';
        var fa = /好感\s*([+-]\d+)|\(\s*([+-]\d+)\s*\)/.exec(rest);
        var ff = /#([^\s)）]+)/.exec(rest);
        if (fa || ff) { c.effects = {}; if (fa) c.effects.affection = Number(fa[1] || fa[2]); if (ff) c.effects.flag = ff[1]; }
        var fm = /记忆[:：]\s*([^)）]+)/.exec(rest);
        if (fm) c.memory = fm[1].trim();
        cur.choices = cur.choices || []; cur.choices.push(c);
        return;
      }
      var bc = /^>\s*(.+?)\s*(?:=>)\s*(.+)$/.exec(line);
      if (bc && last) {
        var reply = parseLine(bc[2]);
        last.choice = last.choice || [];
        last.choice.push({ text: bc[1], reply: reply ? [reply] : [] });
        return;
      }
      var b = parseLine(line);
      if (b) {
        if (pendingCg) { b.cg = pendingCg; pendingCg = null; }
        cur.beats.push(b); last = b;
      }
    });
    // Legacy [scene] format: chain nodes in order
    if (linear) {
      for (var i = 0; i < out.nodes.length - 1; i++) {
        var nd = out.nodes[i];
        if (!nd.next && !nd.choices && !nd.ending && !nd.route) nd.next = out.nodes[i + 1].id;
      }
    }
    out.nodes.forEach(function (n) { delete n._scene; });
    if (!out.nodes.length) out.nodes = [];
    return out;
  }

  function parseLine(line) {
    var m = LINE_RE.exec(line);
    if (!m) return { who: null, text: line.replace(/^!/, '') };
    var who = m[2].trim();
    var beat = { who: (who === '旁白') ? null : who, text: m[4].trim() };
    if (m[3]) {
      m[3].split(/[|｜,，]/).map(function (x) { return x.trim(); }).filter(Boolean).forEach(function (p) {
        if (normEmotion(p)) beat.emotion = normEmotion(p);
        else if (/^[a-z]+\.[a-z_.]+$/.test(p)) beat.action = p;
      });
    }
    if (m[1]) beat.peak = true;
    return beat;
  }

  function toText(input, opts) {
    opts = opts || {};
    var story = (input && input.nodes && !Array.isArray(input.nodes) && input.order) ? input : normalizeStory(input, opts).story;
    var names = { heroine: (opts.names && opts.names.heroine) || 'Yui', player: (opts.names && opts.names.player) || '我' };
    var castById = {};
    story.cast.forEach(function (c) { castById[c.id] = c; });
    function nm(id) {
      if (id === null || id === undefined) return '旁白';
      var c = castById[id];
      return (c ? c.name : id).replace('{heroine}', names.heroine).replace('{player}', names.player);
    }
    function line(b) {
      var tag = [];
      if (b.emotion) tag.push(EMOTION_LABEL[b.emotion] || b.emotion);
      if (b.action) tag.push(b.action);
      return (b.peak ? '!' : '') + nm(b.who) + (tag.length ? '（' + tag.join('｜') + '）' : '') + '：' + b.text;
    }
    var L = ['# ' + (story.title || '小剧场')];
    story.cast.forEach(function (c) { if (c.role !== 'heroine' && c.role !== 'player') L.push('@角色 ' + c.name + ' | ' + c.role); });
    story.order.forEach(function (id) {
      var n = story.nodes[id];
      L.push('');
      L.push('[' + (n.optional ? '支线' : '节点') + '] ' + [id, n.title, n.setting, n.time, n.weather, n.mood].map(str).join(' | '));
      n.beats.forEach(function (b) {
        if (b.cg) L.push('[插图] ' + b.cg.kind + ' | ' + b.cg.show + ' | ' + b.cg.because + ' | ' + b.cg.hold);
        L.push(line(b));
        (b.choice || []).forEach(function (o) { L.push('> ' + o.text + ' => ' + ((o.reply && o.reply[0]) ? line(o.reply[0]) : '')); });
      });
      if (n.talk) L.push('[对话] ' + str(n.talk.goal) + ' | ' + str(n.talk.hint) + ' | ' + (n.talk.turns || 3));
      (n.choices || []).forEach(function (c) {
        var ef = [];
        if (c.effects && c.effects.affection) ef.push('好感' + (c.effects.affection > 0 ? '+' : '') + c.effects.affection);
        if (c.effects && c.effects.flag) ef.push('#' + c.effects.flag);
        if (c.memory) ef.push('记忆：' + c.memory);
        L.push((c.optional ? '>> ' : '> ') + c.text + ' -> ' + c.goto + (ef.length ? ' (' + ef.join(') (') + ')' : ''));
      });
      (n.route || []).forEach(function (r) {
        var cond = r['if'] ? (r['if'].flag ? '#' + r['if'].flag : '好感' + r['if'].affection) : '';
        L.push('?? ' + cond + ' -> ' + r.goto);
      });
      if (n.next) L.push('-> ' + n.next);
      if (n.ending) L.push('[结局] ' + n.ending.type + ' | ' + n.ending.title);
    });
    return L.join('\n');
  }

  function describe(plan) {
    return (plan || []).map(function (p, i) {
      var bits = [String(i + 1).padStart(2, '0') + ' ' + p.kind];
      if (p.camera) bits.push('镜头 ' + p.camera);
      if (p.expression) bits.push('表情 ' + (EMOTION_LABEL[p.expression] || p.expression));
      if (p.action) bits.push('动作 ' + p.action);
      if (p.filter && p.filter !== 'none') bits.push('滤镜 ' + p.filter);
      if (p.particles && p.particles !== 'none') bits.push('粒子 ' + p.particles);
      if (p.fx) bits.push('特效 ' + p.fx);
      if (p.bg) bits.push('背景 ' + p.bg);
      if (p.scene) bits.push('「' + p.scene + '」');
      if (p.text) bits.push('｜' + (p.who ? p.who + '：' : '') + p.text.slice(0, 18));
      return bits.join('  ');
    });
  }

  var api = { compile: compile, createRuntime: createRuntime, normalize: normalize, normalizeStory: normalizeStory,
              parseText: parseText, toText: toText, describe: describe, inferEmotion: inferEmotion, sceneEnv: sceneEnv, samePlace: samePlace, placeKey: placeKey,
              EMOTIONS: EMOTIONS.slice(), EMOTION_LABEL: EMOTION_LABEL, SHOT_RULES: SHOT_RULES,
              SHOT_LABEL: SHOT_LABEL, ENDING_LABEL: ENDING_LABEL, STAGE_OPS: STAGE_OPS, FX_RULES: FX_RULES, EMO_FX: EMO_FX };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  root.DemoVNDirector = api;
})(typeof window !== 'undefined' ? window : globalThis);
