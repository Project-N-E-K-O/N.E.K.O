/* 通用适配器：任意 Live2D 模型 → 表情层能用的「模型档案」
 *
 *  一、静态识别（只读模型文件）：参数编号在不同模型里意思不一样（Param56 在一个模型是脸黑、另一个是脸红），
 *      所以按「显示名」（cdi3，中 / 日 / 英）、物理设置名、表情文件内容来认每个参数是干什么的。
 *  二、渲染校准（浏览器里，见 calibrate）：真画出来量 —— 看不看得见、往哪边动、是渐变还是开关，按结果调力度。
 *
 *  输出 profile：{ ids, sym, ears, tails, gestures, props, gains, flags, report }，直接交给 NekoFace。
 *  成人向 / 换装开关一律不碰（黑名单）。
 */
(function (root) {
  'use strict';

  // ------------------------------------------------------------ 标准参数（官方命名，大多数模型都有）
  const STD = {
    // 每个通道：官方命名在前，旧版 Cubism 2 转来的 PARAM_* 命名在后
    angleX: ['ParamAngleX', 'PARAM_ANGLE_X'], angleY: ['ParamAngleY', 'PARAM_ANGLE_Y'], angleZ: ['ParamAngleZ', 'PARAM_ANGLE_Z'],
    eyeLOpen: ['ParamEyeLOpen', 'PARAM_EYE_L_OPEN'], eyeROpen: ['ParamEyeROpen', 'PARAM_EYE_R_OPEN'], eyeLSmile: ['ParamEyeLSmile', 'PARAM_EYE_L_SMILE'], eyeRSmile: ['ParamEyeRSmile', 'PARAM_EYE_R_SMILE'],
    eyeBallX: ['ParamEyeBallX', 'PARAM_EYE_BALL_X'], eyeBallY: ['ParamEyeBallY', 'PARAM_EYE_BALL_Y'],
    browLY: ['ParamBrowLY', 'PARAM_BROW_L_Y'], browRY: ['ParamBrowRY', 'PARAM_BROW_R_Y'], browLA: ['ParamBrowLAngle', 'PARAM_BROW_L_ANGLE'], browRA: ['ParamBrowRAngle', 'PARAM_BROW_R_ANGLE'],
    browLF: ['ParamBrowLForm', 'PARAM_BROW_L_FORM'], browRF: ['ParamBrowRForm', 'PARAM_BROW_R_FORM'],
    mouthForm: ['ParamMouthForm', 'PARAM_MOUTH_FORM'], mouthOpen: ['ParamMouthOpenY', 'PARAM_MOUTH_OPEN_Y'],
    bodyX: ['ParamBodyAngleX', 'PARAM_BODY_ANGLE_X'], bodyY: ['ParamBodyAngleY', 'PARAM_BODY_ANGLE_Y'], bodyZ: ['ParamBodyAngleZ', 'PARAM_BODY_ANGLE_Z'], breath: ['ParamBreath', 'PARAM_BREATH'],
    cheek: ['ParamCheek', 'PARAM_CHEEK'],
  };
  // 标准位找不到时按显示名找（白毛宝宝：ParamAngleX 叫「面捕x」，真正的头是「角度X」）
  const STD_BY_NAME = {
    angleX: /^(角度|頭|头|head|angle)\s*[_ ]?x$/i, angleY: /^(角度|頭|头|head|angle)\s*[_ ]?y$/i, angleZ: /^(角度|頭|头|head|angle)\s*[_ ]?z$/i,
    bodyY: /前倾后仰|前傾|body.?upper/i,
  };

  // 英文按单词认（驼峰也拆开）：CatEar、Ear_L 算；Heart、Tear、Beard 里的 ear 不算；双马尾不是尾巴
  // 拆词：驼峰（catEar）和连续大写后跟词（LEar → L Ear）都拆开
  const words = s => String(s || '').replace(/([a-z])([A-Z])/g, '$1 $2').replace(/([A-Z])([A-Z][a-z])/g, '$1 $2').toLowerCase().split(/[^a-z]+/).filter(Boolean);
  const hasWord = (s, W) => words(s).some(w => W.includes(w));
  // 正则认中文 / 日文和固定写法，英文单词按整词认：Sweater 不是汗，Crystal 不是哭，Mistletoe 不是雾
  const either = (rx, W) => ({ test: t => rx.test(t) || hasWord(t, W) });
  // Star Eye 后面不能再连着别的字母（Star Eyeliner 是化妆），Flower 后面只许跟左右 / 编号（Flower Crown、Flower耳饰 是头饰）；大小写、连写不论。
  //  名字来自模型文件，长度没有上限：长得离谱的直接不认
  const short = t => { t = String(t || ''); return t.length > 80 ? '' : t; };
  const starEye = t => /star[\s_-]*eyes?(?=(?:l|r|left|right)?(?![a-z]))/i.test(short(t));
  const flowerOnly = t => /^flowers?[\s_\d-]*(?:l|r|left|right)?[\s_\d-]*$/i.test(short(t));

  // ------------------------------------------------------------ 符号 / 大表情（按显示名认，中 / 日 / 英）
  //  kind: 'eye' 眼睛上的符号（同时只亮一个）；'face' 脸上；'mouth' 嘴型变体；'lid' 眼型变体
  const SYM_RX = [
    ['tearful', 'eye',  either(/涙目|泪眼|泪光|うるうる/, ['teary', 'tearful'])],
    ['tear',    'eye',  either(/流泪|眼泪|^泪$|^涙$|涙(?!目)|哭哭/, ['cry', 'crying', 'tear', 'tears'])],
    ['heart',   'eye',  /心心眼|爱心眼|愛心眼|ハート|heart.?eye|^爱心$|^heart$/i],
    ['star',    'eye',  { test: t => /星星眼|キラ|亮晶晶|^星星$/.test(t) || starEye(t) || hasWord(t, ['sparkle', 'sparkles', 'sparkling', 'sparkly']) }],
    ['swirl',   'eye',  /(?<![红紅腮])晕|(?<![红紅腮])暈|眩|ぐるぐる|spiral|dizzy|蚊香/i],       // 晕 / 眩都算（头晕、眼晕、目眩），只排除「红晕、腮晕」这类脸红
    ['money',   'eye',  /打米|钱眼|money|\$/i],
    ['squeeze', 'lid',  /[＞>]\s*[＜<]|xx眼|＞＜/],
    ['halfLid', 'lid',  /半睁眼|半睁|ジト目|jito|half.?lid/i],
    ['blush',   'face', /脸红|臉紅|照れ|赤面|頬染|blush|红晕|紅暈|泛红|shy.?cheek/i],
    ['gloom',   'face', /脸黑|臉黑|青ざめ|黑线|pale.?face|gloom/i],
    ['speechless', 'face', /无语|無語|呆れ/i],
    ['sweat',   'face', either(/汗/, ['sweat', 'sweats', 'sweating', 'sweatdrop', 'sweatdrops'])],
    ['ellipsis', 'face', /省略号|点点点|^…+$|^\.{3}$|ellipsis/i],
    ['anger',   'face', either(/^生气$|怒|青筋|angry.?mark|井字/i, ['anger'])],
    ['flower',  'face', { test: t => /花花/.test(t) || flowerOnly(t) }],
    ['fog',     'face', either(/^雾$|雾气/, ['mist', 'fog', 'foggy'])],
    ['sleep',   'face', either(/^睡觉$|^睡眠|zzz/i, ['sleep', 'sleeping', 'sleepy', 'asleep'])],
    ['pout',    'mouth', either(/嘟嘴|cheek.?puff|^puff$/i, ['pout', 'pouting'])],
    ['tongue',  'mouth', /吐舌|舌头|tongue|^OUT$/i],
    ['teeth',   'mouth', /齿口|牙齿|^牙$|teeth/i],
    ['panic',   'mouth', either(/慌张嘴|あわあわ/, ['panic'])],
  ];
  // 手势 / 道具（换手图层：过门槛才换）
  const GEST_RX = [
    ['paw',        /猫猫手|猫手|neko.?hand|cat.?paw/i],
    ['heartHands', /比心|heart.?hand/i],
    ['coverMouth', /捂嘴|口元|cover.?mouth/i],
    ['waveR',      /右.?挥手|wave.?r|右手.?挥/i],
    ['waveL',      /左.?挥手|wave.?l|左手.?挥/i],
    ['doll',       either(/抱娃娃|抱猫|抱.?玩偶/, ['hug', 'hugging'])],
  ];
  // 配套动画参数（名字带「动画」）：跟着对应的符号 / 手势动（晕眼转圈、汗滴滑落、省略号一个个冒、挥手摆动、捂嘴的手）
  //  怎么动由范围决定：≥ 90 → 转圈（度）；有负值 → 来回摆；0..N → 往前推
  const ANIM_RX = /动画|anim/i;
  const ANIM_FOR = [['swirl', /晕/], ['sweat', /汗/], ['ellipsis', /省略|…/], ['waveR', /右.*(摆手|挥手)|(摆手|挥手).*右|wave.?r/i],
    ['waveL', /左.*(摆手|挥手)|(摆手|挥手).*左|wave.?l/i], ['coverMouth', /捂嘴|cover/i], ['star', /星/], ['heart', /心/], ['tear', /泪|涙|tear/i]];
  const PROP_RX = [['game', /游戏机|game/i], ['snack', /鱼干|雪糕|冰淇淋|零食|snack|ice.?cream/i], ['mic', either(/麦克风/, ['mic', 'microphone'])]];
  // 不碰：成人向、换装 / 发型 / 颜色、水印、常驻开关
  const BLOCK_RX = /发情|色色|nsfw|脱|内衣|胸|乳|裸|水印|watermark|帽子|头饰|发型|髪型|髪色|色変更|明るさ|服色|靴|袜|靴下|丈|長さ|变小|钢板|小胸|^\\$|开关.*(衣|服|帽)|衣服|服装切|costume|outfit|color/i;
  const CLOTHES = ['sweater', 'sleepwear', 'pajamas', 'pyjamas', 'dress', 'skirt', 'shirt', 'coat', 'jacket', 'hoodie', 'clothes', 'clothing', 'hat', 'crown', 'hairpin', 'ribbon', 'scarf', 'gloves'];

  const EAR_SET_RX = { test: s => /耳|みみ|猫儿/.test(s) || hasWord(s, ['ear', 'ears', 'mimi', 'nekomimi', 'catear', 'catears', 'foxear', 'foxears', 'dogear', 'bunnyear', 'rabbitear']) }, EAR_NOT_RX = /耳饰|耳飾|耳環|耳环|耳坠|耳墜|ピアス|earring|耳机|イヤホン|headphone/i;
  const TAIL_SET_RX = { test: s => /尾|しっぽ|シッポ/.test(s) || hasWord(s, ['tail', 'tails', 'sippo', 'shippo', 'foxtail', 'cattail', 'dogtail']) }, TAIL_NOT_RX = /马尾|馬尾|ポニー|ponytail|twin.?tail|pig.?tail|ツインテ|双马尾|雙馬尾|髪|发|髮|蝴蝶结|リボン|ribbon/i;
  const NOT_EAR_OUT_RX = /眼|目|eye|瞳|眉|口|嘴|mouth/i;
  const LEFT_RX = /左|\bL\b|_L\b|L\d*$|hidari|left/i, RIGHT_RX = /右|\bR\b|_R\b|R\d*$|migi|right/i;

  // 校准 / 截图时用未包装的 update：主界面的 coreModel.update 包装会在更新前写口型、睁眼和常驻表情，盖掉测试值
  //  按模型分开记：换模型时前后两个可能同时在量
  const rawUpdate = new WeakMap();
  const upd = core => { const raw = rawUpdate.get(core); if (raw) raw.call(core); else core.update(); };

  // ------------------------------------------------------------ 静态识别
  // src = { params:[{id,name}], physics:[{name,in,out}], expressions:[{name, params:[[id,val,blend]]}] }
  function analyzeStatic(src) {
    const P = src.params || [], byId = new Map(P.map(p => [p.id, p])), name = id => ((byId.get(id) || {}).name || '').trim();
    const rep = [], ids = {}, sym = {}, gestures = {}, props = {};
    const used = new Set();
    // 常驻 / Idle 表情改的参数：模型平时就开着的换装开关，不碰
    const STDSET = new Set([].concat(...Object.values(STD)));
    const isStdLike = id => STDSET.has(id) || /^Param(Eye|Brow|Mouth|Angle|Body|Cheek|Breath)/.test(id);
    const persistent = new Set();
    for (const e of src.expressions || []) if (/^(常驻|idle)/i.test(e.name || '')) for (const [id] of e.params) if (!isStdLike(id)) persistent.add(id);
    const blocked = id => !isStdLike(id) && (BLOCK_RX.test(name(id)) || hasWord(name(id), CLOTHES) || persistent.has(id));

    for (const [role, cands] of Object.entries(STD)) { const id = cands.find(c => byId.has(c)); if (id) { ids[role] = [id]; used.add(id); } }
    for (const [role, rx] of Object.entries(STD_BY_NAME)) {
      const hit = P.find(p => rx.test(p.name || '') && !used.has(p.id));
      if (hit) { ids[role + 'Alt'] = [hit.id]; rep.push(`${role} 备选：${hit.id}「${hit.name}」`); }
    }
    // 嘴角另有上扬 / 下垂两个参数（mao_pro）
    const up = P.find(p => /mouth.?(corner.?)?up|嘴角.?上/i.test(p.id + ' ' + p.name)), dn = P.find(p => /mouth.?(corner.?)?down|嘴角.?下/i.test(p.id + ' ' + p.name));
    if (up && dn) { ids.mouthUp = [up.id]; ids.mouthDown = [dn.id]; }

    // 表情文件里「只开一个参数」的 → 这个参数就是那个符号，顺便拿到它的「开」值（Blue cat 脸红 = 30）
    const onVal = {};
    for (const e of src.expressions || []) {
      const nz = e.params.filter(([, v]) => Math.abs(+v) > 1e-6);
      for (const [id, v] of nz) if (onVal[id] == null || Math.abs(+v) > Math.abs(onVal[id])) onVal[id] = +v;
    }
    // 物理输出：写的时候要在物理之后（小侦探的爱心 / 哭哭 / 亮晶晶是物理输出）
    const physOut = new Set(); (src.physics || []).forEach(s => s.out.forEach(o => physOut.add(o)));

    const take = (id, role, kind, how) => {
      if (used.has(id) || blocked(id)) return false;
      const cur = sym[role];
      // 同一角色有多个候选：优先表情文件用到的（作者认可的「开」值）、再按名字更精确的
      const score = (onVal[id] != null ? 2 : 0) + (physOut.has(id) ? -0.5 : 0) + (/切换|差分|change/i.test(name(id)) ? 0.3 : 0);
      if (cur && cur.score >= score) return false;
      if (cur) used.delete(cur.id);
      sym[role] = { id, kind, on: onVal[id] != null ? onVal[id] : null, post: physOut.has(id), score, label: name(id), how };
      used.add(id); return true;
    };
    for (const p of P) {
      const nm = (p.name || '').trim(); if (!nm || /Rotation/i.test(p.id) || /物理|phys|揺れ/i.test(nm) || ANIM_RX.test(nm)) continue;   // 挂件旋转 / 物理摆动 / 配套动画参数不是符号
      for (const [role, kind, rx] of SYM_RX) if (rx.test(nm)) { take(p.id, role, kind, '名字'); break; }
      for (const [g, rx] of GEST_RX) if (rx.test(nm) && !blocked(p.id) && !gestures[g]) { gestures[g] = { id: p.id, on: onVal[p.id], label: nm }; used.add(p.id); }
      for (const [g, rx] of PROP_RX) if (rx.test(nm) && !blocked(p.id) && !props[g] && !/物理|phys/i.test(nm)) { props[g] = { id: p.id, on: onVal[p.id], label: nm }; used.add(p.id); }
    }
    // 名字认不出、但表情文件名说明了（例如 Blue cat「neutral_花花」只改 Param58）
    for (const e of src.expressions || []) {
      const nz = e.params.filter(([, v]) => Math.abs(+v) > 1e-6); if (nz.length !== 1) continue;
      const en = String(e.name || '').replace(/^(happy|sad|angry|surprised|neutral|idle|常驻)_/i, '');
      for (const [role, kind, rx] of SYM_RX) if (rx.test(en) && !sym[role]) take(nz[0][0], role, kind, '表情文件 ' + e.name);
    }
    // 脸红：没有专门的就用标准 ParamCheek（校准时会看它到底画不画得出来）
    if (!sym.blush && ids.cheek) sym.blush = { id: ids.cheek[0], kind: 'face', on: null, post: false, label: 'ParamCheek', how: '标准' };

    // 耳朵：物理设置名带「耳」的输出；按左右分
    const ears = [];
    for (const s of src.physics || []) {
      if (!EAR_SET_RX.test(s.name || '') || EAR_NOT_RX.test(s.name || '')) continue;
      for (const o of s.out) {
        if (blocked(o) || ears.some(x => x.id === o) || NOT_EAR_OUT_RX.test(name(o))) continue;
        const tag = (s.name || '') + ' ' + name(o) + ' ' + o;
        const W = words(tag), isL = LEFT_RX.test(tag) || W.includes('l'), isR = RIGHT_RX.test(tag) || W.includes('r');   // LEar / REar 拆词后也认左右
        let side = isL && !isR ? 'L' : isR && !isL ? 'R' : 'C';
        if (side === 'C' && /[(（]2[)）]\s*$/.test(s.name || '')) side = 'R';                               // 「耳朵」「耳朵(2)」这种成对的
        else if (side === 'C' && (src.physics || []).some(x => x.name === (s.name || '') + '(2)')) side = 'L';
        ears.push({ id: o, side, set: s.name, label: name(o), up: 0 });   // up 方向由校准填
      }
    }
    // 尾巴：物理设置名带「尾」的输出，一条链一组，按节排
    const tails = [];
    for (const s of src.physics || []) {
      if (!TAIL_SET_RX.test(s.name || '') || TAIL_NOT_RX.test(s.name || '')) continue;
      const segs = s.out.filter(o => !blocked(o));
      if (segs.length) tails.push({ set: s.name, segs: segs.map(id => ({ id, down: 0 })) });
    }
    // 没有物理、但有「[n]尾巴」旋转参数的
    if (!tails.length) {
      const segs = P.filter(p => TAIL_SET_RX.test(p.name || '') && !TAIL_NOT_RX.test(p.name || '') && /Rotation/i.test(p.id) && !blocked(p.id)).map(p => ({ id: p.id, down: 0 }));
      if (segs.length) tails.push({ set: 'rotation', segs });
    }
    const anims = [];
    for (const p of P) {
      const nm = (p.name || '').trim(); if (!nm || !ANIM_RX.test(nm) || physOut.has(p.id) || blocked(p.id) || /Rotation/i.test(p.id)) continue;   // 物理输出的（外面的星星）物理自己会动
      for (const [k, rx] of ANIM_FOR) if (rx.test(nm) && (sym[k] || gestures[k])) { anims.push({ id: p.id, for: k, label: nm }); break; }
    }
    for (const r in sym) rep.push(`${r} → ${sym[r].id}「${sym[r].label}」${sym[r].on != null ? ' 开=' + sym[r].on : ''}${sym[r].post ? '（物理输出）' : ''}`);
    for (const g in gestures) rep.push(`手势 ${g} → ${gestures[g].id}「${gestures[g].label}」`);
    for (const g in props) rep.push(`道具 ${g} → ${props[g].id}「${props[g].label}」`);
    for (const a of anims) rep.push(`动画 ${a.for} → ${a.id}「${a.label}」`);
    rep.push(`耳朵 ${ears.length} 个输出（${ears.map(e => e.side).join('')}），尾巴 ${tails.length} 条（${tails.map(t => t.segs.length).join('+')} 节）`);
    const blockedList = P.filter(p => blocked(p.id) && (p.name || '').trim()).map(p => p.name.trim());
    const blockedIds = P.filter(p => blocked(p.id)).map(p => p.id);
    const names = {}; for (const p of P) if (p.name) names[p.id] = p.name.trim();
    return { ids, sym, ears, tails, gestures, props, anims, gains: {}, flags: {}, report: rep, blocked: blockedList, blockedIds, names };
  }

  // ------------------------------------------------------------ 大表情（exp3）分类：名字 → 内容 → （都不行）截图问主程序的模型
  //  主程序给表情名加的前缀 happy_ / sad_ / angry_ / surprised_ 是用户自己在情绪映射里配的，可信；neutral_ 是「没配」的默认桶，不算标签
  //  英文按整词认（Crystal 不是 cry，Danger 不是 anger，Clover 不是 love），连写的 happyface / hearteyes 去掉尾巴再认；
  //  star / heart 只有名字里没别的词才算（Star Earring 是耳环）。中日文和拼音缩写（xxy、sbx、syhs）照旧按片段认
  const EXP_NOISE = ['exp', 'expression', 'neutral', 'l', 'r', 'left', 'right'];
  const expWords = t => words(t).map(w => w.replace(/(?:face|eyes?)$/, '')).filter(w => w && !EXP_NOISE.includes(w));
  const named = (rx, any = '', only = '') => {
    const A = any.split(' '), O = only.split(' ');
    return { test: t => { if (rx.test(t)) return true; const W = expWords(t); return W.some(w => A.includes(w)) || (W.length > 0 && W.every(w => O.includes(w))); } };
  };
  const EXP_NAME = [
    [named(/星星眼|xxy|キラ/i, 'sparkle sparkles sparkling sparkly', 'star stars starry'), 'excite'], [{ test: starEye }, 'excite'],
    [named(/心心|爱心|ハート/, 'love loving', 'heart hearts'), 'affection'],
    [named(/哭|泣|涙|泪|悲|难过|かなし/, 'cry cries crying tear tears tearful teary sad sadness'), 'sad'], [named(/生气|怒|おこ|ぷんぷん/, 'angry anger'), 'anger'],
    [named(/嘟嘴|ぷく/, 'pout pouting'), 'sulk'], [named(/惊|驚|びっくり|吃惊/, 'surprise surprised surprising shock shocked shocking'), 'surprise'], [named(/害怕|怖|こわ/, 'fear fearful scare scared scary'), 'fear'],
    [named(/脸红|害羞|照れ|赤面/, 'blush blushing shy'), 'shy'], [named(/无语|wuyu|^wy$|呆れ|ジト/i, 'speechless'), 'weary'], [named(/白眼|^by$|嫌/i, 'disgust disgusted'), 'weary'],
    [named(/(?<![红紅腮])[晕暈]|眩|yyy|ぐるぐる/i, 'dizzy spiral'), 'dizzy'], [named(/半睁|bzy|眠|睡|ねむ/i, 'sleep sleepy sleeping asleep'), 'sleepy'], [named(/慌|焦|あせ|汗/, 'panic sweat sweating sweatdrop'), 'worry'],
    [named(/舌|べー|略/, 'tongue'), 'tease'], [named(/笑|开心|嬉|喜|にこ|わら/, 'happy happiness joy joyful smile smiles smiling smiley bigsmile'), 'joy'], [named(/＞＜|></, 'xx'), 'amuse'],
    [named(/比心|bx|捂嘴|swz|挥手|(?:^|_)(?:s[yz])?hs$|手势|手$/i, 'hand hands'), 'gesture'],
  ];
  const PREFIX = { happy: 'joy', sad: 'sad', angry: 'anger', surprised: 'surprise' };
  const REFINE = { joy: ['affection', 'tease', 'excite', 'shy', 'amuse', 'gesture'], surprise: ['excite', 'fear', 'tease'], sad: ['fear', 'worry', 'weary', 'gesture'], anger: ['sulk'] };   // 名字只能在前缀的范围里细化
  const SYM_EMO = { heart: ['affection', .8], tear: ['sad', .9], tearful: ['sad', .6], star: ['excite', .8], swirl: ['dizzy', .9], gloom: ['fear', .5],
    speechless: ['weary', .8], anger: ['anger', .9], blush: ['shy', .6], sweat: ['worry', .6], squeeze: ['amuse', .8], halfLid: ['doubt', .6],
    pout: ['sulk', .8], panic: ['worry', .8], sleep: ['sleepy', .9], tongue: ['tease', .8], flower: ['joy', .5], fog: ['sad', .4], money: ['excite', .6], teeth: ['joy', .3] };
  function classifyExps(src, prof) {
    const role = {};      // 参数 → 角色
    for (const [k, S] of Object.entries(prof.sym)) role[S.id] = ['sym', k];
    for (const [k, G] of Object.entries(prof.gestures)) role[G.id] = ['gesture', k];
    for (const [k, G] of Object.entries(prof.props)) role[G.id] = ['prop', k];
    for (const [k, v] of Object.entries(prof.ids)) role[v[0]] = ['face', k];
    for (const a of prof.anims || []) if (!role[a.id]) role[a.id] = [prof.sym[a.for] ? 'sym' : 'gesture', a.for];   // 符号的配套动画（省略号动画、流汗动画）算这个符号的一部分
    const blockedSet = new Set(prof.blockedIds || []);
    // 参数默认值：档案里有就用；没有就按通道猜（睁眼默认 1，其余 0）
    const defs = {}; for (const q of (src.params || [])) if (q && q.def != null) defs[q.id] = q.def;
    const defOf = (id, key) => defs[id] != null ? defs[id] : key === 'eyeOpen' ? 1 : 0;
    const out = [], sig = new Map(), pri = e => /^(happy|sad|angry|surprised)_/i.test(e.name || '') ? 0 : /^neutral_/i.test(e.name || '') ? 2 : 1;
    for (const e of (src.expressions || []).slice().sort((a, b) => pri(a) - pri(b))) {
      const nm = String(e.name || ''), raw = nm.replace(/^(neutral)_/i, ''), pre = (nm.match(/^(happy|sad|angry|surprised)_/i) || [])[1];
      if (/^(常驻|idle)/i.test(nm)) continue;                                      // 换装开关，不碰
      // 没有作用的参数不算：Add 0、Multiply 1；Overwrite 0 只有默认值也是 0 时才算没作用（闭眼就是 Overwrite 0）
      const isEye = id => role[id] && role[id][0] === 'face' && /^eye[LR]Open/.test(role[id][1]);
      const P = e.params.filter(([id, v, b]) => b === 'Multiply' ? Math.abs(v - 1) > 1e-4 : Math.abs(v) > 1e-4 || (b === 'Overwrite' && Math.abs(v - defOf(id, isEye(id) ? 'eyeOpen' : '')) > 1e-4));
      if (!P.length) continue;
      const key = JSON.stringify(P.map(([id, v, b]) => [id, +(+v).toFixed(3), b || 'Add']).sort());
      if (sig.has(key)) { const Y = sig.get(key); if (!Y.label && /^(happy|sad|angry|surprised)_/i.test(nm)) Y.alias = nm; Y.aliases = (Y.aliases || []).concat(nm); continue; }   // 主程序复制出来的同内容表情
      const X = { name: nm, params: e.params, label: null, kind: 'face', known: 0, unknown: 0 }; sig.set(key, X);
      if (P.some(([id]) => blockedSet.has(id))) { X.kind = 'costume'; X.blocked = true; out.push(X); continue; }   // 连着换装 / 水印 / 常驻开关的整套表情不用
      // 内容
      const sc = {}, add = (k, w) => { sc[k] = (sc[k] || 0) + w; };
      let face = { mouthForm: 0, browY: 0, browA: 0, eyeOpen: 0, eyeSmile: 0, mouthOpen: 0 };
      const scored = new Set();
      for (const [id, v, bl] of P) {
        const r = role[id];
        if (!r) { X.unknown++; continue; }
        X.known++;
        if (r[0] === 'sym' && SYM_EMO[r[1]]) { if (!scored.has(r[1])) { scored.add(r[1]); add(...SYM_EMO[r[1]]); } }   // 符号和它的配套动画只算一次
        else if (r[0] === 'gesture' || r[0] === 'prop') { add('gesture', .5); X.gesture = r[1]; }
        else if (r[0] === 'face') {
          const k = r[1].replace(/^(eye|brow)[LR]/, (m, a) => a);   // eyeLOpen → eyeOpen …
          const map = { eyeOpen: 'eyeOpen', eyeSmile: 'eyeSmile', browY: 'browY', browLA: 'browA', browRA: 'browA', browA: 'browA', mouthForm: 'mouthForm', mouthOpen: 'mouthOpen' };
          const key = map[k] || map[r[1]];
          // 换算成相对默认值的实际变化：Multiply 0.5 是「闭一半」，不是 +0.5
          const def = defOf(id, key), b = bl || 'Add', dv = b === 'Multiply' ? def * (v - 1) : b === 'Overwrite' ? v - def : v;
          if (key) face[key] += dv / 2;
        }
      }
      if (face.mouthForm > .3 || face.eyeSmile > .3) add('joy', .6);
      if (face.mouthForm < -.3 && face.browA > .2) add('sad', .6);
      if (face.browY > .3 && face.eyeOpen > .1) add('surprise', .6);
      if (face.browY < -.3 || face.browA < -.3) add('anger', .5);
      if (face.eyeOpen < -.3 && !(face.eyeSmile > .2)) add('doubt', .3);
      const best = Object.entries(sc).sort((a, b) => b[1] - a[1])[0];
      // 名字
      const byName = hasWord(raw, CLOTHES) ? undefined : (EXP_NAME.find(([rx]) => rx.test(raw)) || [])[1];
      if (pre && PREFIX[pre.toLowerCase()]) { const pe = PREFIX[pre.toLowerCase()], ok = byName && (REFINE[pe] || []).includes(byName) && byName !== 'gesture'; X.label = { emo: ok ? byName : pe, src: '主程序情绪映射' + (ok ? '+名字' : '') }; }
      else if (byName) X.label = { emo: byName, src: '名字' };
      else if (best && best[1] >= .5 && X.unknown <= X.known) X.label = { emo: best[0], src: '内容' };
      // 全是认得的符号参数：参数自己的显示名比表情名字靠谱（by 可能是「白眼」也可能是「＞＜」）
      const symOnly = X.unknown === 0 && P.every(([id]) => role[id] && role[id][0] === 'sym');
      if (symOnly && best && best[1] >= .5 && X.label && X.label.src === '名字' && X.label.emo !== best[0]) X.label = { emo: best[0], src: '内容' };
      // 还认不出来：看模型作者在哪种情绪动作里用这些符号最多
      if (!X.label && symOnly && prof.author) {
        const ks = P.map(([id]) => role[id][1]), vote = {};
        for (const g in prof.author.groups) for (const c of prof.author.groups[g]) if (ks.every(k => c.includes(k))) vote[g] = (vote[g] || 0) + 1;
        const tot = Object.values(vote).reduce((a, b) => a + b, 0), top = Object.entries(vote).sort((a, b) => b[1] - a[1])[0];
        const G2E = { happy: 'joy', sad: 'sad', angry: 'anger', surprised: 'surprise', shy: 'shy' };
        if (top && top[1] >= 2 && top[1] / tot >= .6 && G2E[top[0]]) X.label = { emo: G2E[top[0]], src: '作者动作', what: top[0] + ' ' + top[1] + '/' + tot };
      }
      if (X.label && X.label.emo === 'gesture') X.kind = 'gesture';
      // 已经被符号层逐个参数驱动的（全是认识的符号 / 手势参数）→ 只当参考，不另外播放
      X.covered = X.unknown === 0 && P.every(([id]) => role[id] && role[id][0] !== 'face');
      out.push(X);
    }
    return out;
  }

  // 截图问模型：参照脸 + 每次 3 个表情；只问名字和内容都认不出来的；结果跟着档案缓存（一个模型只问一次）
  //  一个模型总共最多问这么多个（8 次），再多的记下「不问」，重试时也不补上来：表情特别多的模型不会停很久、也不会一直问下去
  const VISION_MAX_EXPS = 24;
  // 0 是「看不出变化」，不是没给；没给、不是数字的用 .7
  const strength = v => ((typeof v === 'number' || (typeof v === 'string' && v.trim() !== '')) && Number.isFinite(+v) ? +v : .7);
  // 这个接口花模型额度，要带页面共用的令牌；令牌过期了（后端重启过）就刷新一次再试
  async function postImages(url, images) {
    for (let again = false; ; again = true) {
      const S = root.nekoLocalMutationSecurity, headers = { 'Content-Type': 'application/json' };
      if (S) { try { if (again) await S.refreshToken(); Object.assign(headers, await S.getMutationHeaders()); } catch (_) {} }
      const res = await fetch(url, { method: 'POST', headers, body: JSON.stringify({ images }) });
      if (res.status !== 403 || again || !S) return res;
    }
  }
  async function labelExpsByVision(app, model, prof, opts = {}) {
    const open = prof.exps.filter(x => !x.label && x.kind !== 'costume' && !x.unasked), todo = open.slice(0, VISION_MAX_EXPS);
    if (open.length > todo.length) { for (const X of open.slice(VISION_MAX_EXPS)) X.unasked = true; prof.report.push(`认不出的表情有 ${open.length} 个，只截图问前 ${VISION_MAX_EXPS} 个`); }
    if (!todo.length) return 0;
    const batches = await held(app, model, opts, () => expressionShots(app, model, prof, opts, todo));
    const ask = async () => {      // 有没问成的（接口不在 / 没配看图模型 / 超时）返回 false，档案记下「待重试」
      let asked = 0;
      for (const { batch, images } of batches) {
        let r = null;
        try { const res = await postImages(opts.endpoint || '/api/live2d/label_expressions', images); r = res.ok ? await res.json() : { ok: false, reason: 'HTTP ' + res.status }; }
        catch (e) { r = { ok: false, reason: (e && e.name) || 'Error' }; }
        asked++;
        if (!r || !r.ok) { prof.report.push('✗ 截图判断失败：' + (r && r.reason)); if (r && r.reason === 'image_unsupported') prof.noImages = ask.refused = true; return false; }
        let J = null; try { J = JSON.parse((String(r.text).match(/\{[\s\S]*\}/) || ['{}'])[0]); } catch (_) {}
        if (!J || !Object.keys(J).length) prof.report.push('✗ 截图回复解析不了：' + String(r.text).slice(0, 160));
        const NORM = { worried: 'worry', happy: 'joy', happiness: 'joy', angry: 'anger', sadness: 'sad', surprised: 'surprise', scared: 'fear', afraid: 'fear', shocked: 'surprise', embarrassed: 'shy', tired: 'weary', sleepy: 'sleepy', playful: 'tease', love: 'affection', excited: 'excite', confused: 'doubt' };
        batch.forEach((X, j) => {
          const vals = J ? Object.values(J).filter(o => o && typeof o === 'object' && o.emotion) : [];
          const v = J && (J['E' + (j + 1)] || J['图 ' + (j + 2)] || J[String(j + 2)] || (vals.length === batch.length ? vals[j] : null));
          if (v && v.emotion) { const em = String(v.emotion).toLowerCase().trim(); X.label = { emo: NORM[em] || em, deg: strength(v.intensity), what: String(v.what || '').slice(0, 20), src: '截图' }; if (X.label.emo === 'gesture') X.kind = 'gesture'; if (X.label.emo === 'costume') X.kind = 'costume'; if (X.label.emo === 'neutral' || X.label.deg < .15) X.kind = 'costume'; }   // 看不出变化的不用
          else prof.report.push('✗ 截图回复里没有 E' + (j + 1));
        });
        if (opts.shots) opts.shots.push(...images);
      }
      return asked;
    };
    return opts.deferAsk ? ask : ask();
  }

  function expressionShots(app, model, prof, opts, todo) {
    const core = model.internalModel.coreModel, ids = Array.from(core._model.parameters.ids), n = ids.length;
    const def = ids.map((_, i) => core.getParameterDefaultValue(i));
    const PIXI = root.PIXI, W = 384, H = 384;
    // 找脸：闭眼时变的那块像素的中心，往外扩成正方形
    const draw = (set, rt) => { for (let i = 0; i < n; i++) core.setParameterValueByIndex(i, def[i]); for (const k in set) core.setParameterValueByIndex(+k, set[k]); upd(core); app.renderer.render(model, { renderTexture: rt, clear: true }); };
    const bigRT = PIXI.RenderTexture.create({ width: 512, height: 820 });
    const s0 = Math.min(512 / model.internalModel.width, 820 / model.internalModel.height);
    let a, b;
    try {
      model.mask = null; model.anchor.set(.5, 0);
      model.scale.set(s0); model.x = 256; model.y = 0;
      draw({}, bigRT); a = app.renderer.extract.pixels(bigRT);
      const ie = ids.indexOf((prof.ids.eyeLOpen || ['ParamEyeLOpen'])[0]), ie2 = ids.indexOf((prof.ids.eyeROpen || ['ParamEyeROpen'])[0]);
      const cl = {}; if (ie >= 0) cl[ie] = 0; if (ie2 >= 0) cl[ie2] = 0; draw(cl, bigRT); b = app.renderer.extract.pixels(bigRT);
    } finally { bigRT.destroy(true); }
    let sx = 0, sy = 0, c = 0, x0 = 1e9, x1 = -1;
    for (let i = 0; i < a.length; i += 4) if (Math.abs(a[i] - b[i]) + Math.abs(a[i + 1] - b[i + 1]) + Math.abs(a[i + 2] - b[i + 2]) > 60) { const q = i / 4, x = q % 512, y = Math.floor(q / 512); sx += x; sy += y; c++; x0 = Math.min(x0, x); x1 = Math.max(x1, x); }
    const cx = c ? sx / c : 256, cy = c ? sy / c : 200, eyeSpan = c ? Math.max(40, x1 - x0) : 160;
    const side = eyeSpan * 2.6 * (opts.wide ? 1.8 : 1);                 // 两眼宽 × 2.6 ≈ 整张脸 + 一点头发 / 手
    const k = W / side; model.scale.set(s0 * k); model.x = W / 2 - (cx - 256) * k; model.y = H * .42 - cy * k;
    const rt = PIXI.RenderTexture.create({ width: W, height: H });
    const shot = set => { draw(set, rt); const cv = app.renderer.extract.canvas(rt); const o = document.createElement('canvas'); o.width = W; o.height = H; const g = o.getContext('2d'); g.fillStyle = '#e8e8e8'; g.fillRect(0, 0, W, H); g.drawImage(cv, 0, 0); return o.toDataURL('image/jpeg', .85); };
    const expSet = X => { const set = {}; for (const [id, v, bl] of X.params) { const i = ids.indexOf(id); if (i < 0) continue; set[i] = bl === 'Multiply' ? def[i] * v : bl === 'Overwrite' ? v : def[i] + v; } return set; };
    // 先把所有截图拍完、马上恢复模型（宿主界面暂停渲染只停这么一下），再去等网络回复
    const batches = [];
    try {
      const ref = shot({});
      for (let i = 0; i < todo.length; i += 3) {
        const batch = todo.slice(i, i + 3), images = [{ label: '参照（默认脸）', data_url: ref }];
        batch.forEach((X, j) => images.push({ label: 'E' + (j + 1), data_url: shot(expSet(X)) }));
        batches.push({ batch, images });
      }
    } finally { rt.destroy(true); }
    return batches;
  }

  // ------------------------------------------------------------ 作者的用法：模型自带的情绪动作里，作者同时打开了哪些符号 / 手势、脸红到多少
  //  src.motions = [{ group, max: {id: 最大值}, mean: {id: 平均值} }]（loadSource 读出来的摘要）
  //  → { groups: { happy: [['coverMouth','star','teeth'], ['star'], …], idle: […] }, cheek: { happy: 原始值, … } }
  const GROUP_RX = [['happy', /happy|joy|smile|开心|高兴|喜/i], ['sad', /sad|cry|难过|悲|哭/i], ['angry', /angry|anger|mad|生气|怒/i],
    ['surprised', /surpris|shock|惊/i], ['shy', /shy|embarrass|害羞|羞/i], ['idle', /^idle|待机/i], ['neutral', /neutral|normal|平静|普通/i]];
  function normGroup(g) { for (const [k, rx] of GROUP_RX) if (rx.test(String(g || ''))) return k; return null; }
  function mineAuthor(src, prof) {
    const M = src.motions || []; if (!M.length) return null;
    const keyOf = {};
    for (const k in prof.sym || {}) if (k !== 'blush') keyOf[prof.sym[k].id] = k;
    for (const k in prof.gestures || {}) keyOf[prof.gestures[k].id] = k;
    const onOf = id => { const r = (prof.sym || {})[keyOf[id]] || (prof.gestures || {})[keyOf[id]]; return r && r.on != null && Math.abs(r.on) > 1e-6 ? Math.abs(r.on) : 1; };
    const cheekId = prof.sym && prof.sym.blush && prof.sym.blush.id;
    const groups = {}, cheekAll = {};
    for (const m of M) {
      const g = normGroup(m.group); if (!g) continue;
      if (cheekId && m.mean && m.mean[cheekId] != null) (cheekAll[g] = cheekAll[g] || []).push(m.mean[cheekId]);
      const hits = Object.keys(m.max || {}).filter(id => keyOf[id] && m.max[id] >= .5 * onOf(id));
      const L = groups[g] = groups[g] || [];
      if (!hits.length) { L.push([]); continue; }
      if (!m.on || !hits.every(id => m.on[id])) { L.push([...new Set(hits.map(id => keyOf[id]))].sort()); continue; }
      // 作者是先后打开的（先半睁眼、再无语）还是同时开着：按时间段分开，每个时刻同时开着的算一个组合
      const seen = new Set();
      for (const id of hits) for (const [a, b] of m.on[id]) {
        const at = a + Math.min(.25, Math.max(0, (b - a) / 2)), combo = [...new Set(hits.filter(j => m.on[j].some(([x, y]) => x <= at && at <= y)).map(j => keyOf[j]))].sort(), k = combo.join('+');
        if (combo.length && !seen.has(k)) { seen.add(k); L.push(combo); }
      }
    }
    const med = a => { const b = a.slice().sort((x, y) => x - y); return b.length ? b[b.length >> 1] : 0; };
    const cheek = {}; for (const g in cheekAll) cheek[g] = +med(cheekAll[g]).toFixed(3);
    return Object.keys(groups).length ? { groups, cheek } : null;
  }
  function motionSummary(d) {      // 一个 motion3 → 每条参数曲线的最大值 / 平均值 / 开着的时间段（只看关键点，够用）
    const max = {}, mean = {}, on = {};
    for (const c of (d && d.Curves) || []) {
      if (c.Target !== 'Parameter' || !Array.isArray(c.Segments) || c.Segments.length < 2) continue;
      const S = c.Segments, tv = [[S[0], S[1]]];
      for (let i = 2; i < S.length;) { const ty = S[i]; if (ty === 1) { tv.push([S[i + 5], S[i + 6]]); i += 7; } else { tv.push([S[i + 1], S[i + 2]]); i += 3; } }
      let mx = -Infinity, mn = Infinity, sum = 0; for (const [, x] of tv) { if (x > mx) mx = x; if (x < mn) mn = x; sum += x; }
      max[c.Id] = +mx.toFixed(3); mean[c.Id] = +(sum / tv.length).toFixed(3);
      if (mx >= .4 && mn <= mx * .3) {      // 开关样的曲线：记下超过一半的时间段（同时开着的才算一个组合）
        const th = mx * .5, iv = []; let t0 = null;
        for (const [t, x] of tv) { if (x >= th && t0 == null) t0 = t; else if (x < th && t0 != null) { iv.push([+t0.toFixed(2), +t.toFixed(2)]); t0 = null; } }
        if (t0 != null) iv.push([+t0.toFixed(2), +tv[tv.length - 1][0].toFixed(2)]);
        if (iv.length) on[c.Id] = iv;
      }
    }
    return { max, mean, on };
  }

  // ------------------------------------------------------------ 浏览器：从模型读出 src（cdi3 / physics3 / exp3 / 情绪动作的摘要）
  async function loadSource(model, modelUrl, opts = {}) {
    const S = model.internalModel.settings, base = modelUrl.replace(/[^/]*$/, '');
    const fr = (S.json && S.json.FileReferences) || {};
    // 文件缺了 / 内容坏了：这一个不用，其余照常。连不上、读到一半断了、服务端出错是暂时的：标 partial，这次的档案不进缓存
    let partial = false;
    const get = async f => {
      if (!f) return null;
      let r; try { r = await fetch(base + f.split('/').map(encodeURIComponent).join('/')); } catch (_) { partial = true; return null; }
      if (!r.ok) { if (r.status >= 500) partial = true; return null; }
      try { return await r.json(); } catch (e) { if (!e || e.name !== 'SyntaxError') partial = true; return null; }
    };
    const safe = (fn, otherwise) => { try { return fn(); } catch (_) { return otherwise; } };      // JSON 没错、结构不对的文件：同样只丢它自己
    const cdi = await get(fr.DisplayInfo), phys = await get(fr.Physics);
    const core = model.internalModel.coreModel, n = core.getParameterCount ? core.getParameterCount() : core._model.parameters.count;
    const coreIds = core._model ? Array.from(core._model.parameters.ids) : [];
    const names = safe(() => new Map(((cdi || {}).Parameters || []).map(p => [p.Id, String(p.Name || '')])), new Map());
    const params = (coreIds.length ? coreIds : [...names.keys()]).map((id, i) => {
      const q = { id, name: names.get(id) || '' };
      if (coreIds.length) try { q.def = core.getParameterDefaultValue(i); } catch (_) {}
      return q;
    });
    const dict = safe(() => new Map((((phys || {}).Meta || {}).PhysicsDictionary || []).map(d => [d.Id, String(d.Name || '')])), new Map());
    const physics = safe(() => ((phys || {}).PhysicsSettings || []).flatMap(s => safe(() => [{ name: dict.get(s.Id) || s.Id, in: (s.Input || []).map(i => i.Source.Id), out: (s.Output || []).map(o => o.Destination.Id) }], [])), []);
    const expressions = [];
    for (const e of fr.Expressions || []) { const d = await get(e && e.File); if (d) safe(() => expressions.push({ name: e.Name, params: (d.Parameters || []).map(p => [p.Id, p.Value, p.Blend || 'Add']) })); }
    const motions = [];
    if (opts.motions !== false) {
      const todo = [];
      for (const g in fr.Motions || {}) if (normGroup(g)) for (const it of fr.Motions[g] || []) if (it && it.File && todo.length < 80) todo.push([g, it.File]);
      for (let i = 0; i < todo.length; i += 8) {
        const got = await Promise.all(todo.slice(i, i + 8).map(([, f]) => get(f)));
        got.forEach((d, j) => { if (d) safe(() => motions.push(Object.assign({ group: todo[i + j][0] }, motionSummary(d)))); });
      }
    }
    return { params, physics, expressions, motions, n, partial };
  }

  // ------------------------------------------------------------ 渲染校准：真画出来量
  //  把模型画到小的离屏纹理，逐个参数推到「开」/ 两端，比较像素：
  //    vis：变了多少像素（相对模型面积）→ 看不见的丢掉 / 换备选，看得见但弱的加力度
  //    dy ：变化部分的重心上下移了多少 → 耳朵竖 / 垂、尾巴翘 / 垂 的方向
  //    fade：开到 0.3 / 0.6 时是不是按比例出现 → 渐变（可以掺一半）还是开关（只能过门槛切）
  async function calibrate(app, model, prof, opts = {}) {
    const PIXI = root.PIXI, core = model.internalModel.coreModel, W = opts.size || 256;
    const check = watchModel(model);
    const n = core._model.parameters.count, ids = Array.from(core._model.parameters.ids);
    const def = ids.map((_, i) => core.getParameterDefaultValue(i));
    const idx = id => ids.indexOf(id), mn = i => core.getParameterMinimumValue(i), mx = i => core.getParameterMaximumValue(i);
    const phys = model.internalModel.physics;
    const rt = PIXI.RenderTexture.create({ width: W, height: Math.round(W * 1.6) });
    const pass = draw => held(app, model, opts, () => {
      model.mask = null; model.visible = true; model.anchor.set(0.5, 0);
      const scale = Math.min(W / model.internalModel.width, rt.height / model.internalModel.height) * (opts.zoom || 1);
      model.scale.set(scale); model.x = W / 2; model.y = 0;
      return draw();
    });
    const snap = (set, withPhys) => {      // set: {index: value}；其余回默认。withPhys：跑一会儿物理（有的效果是物理带出来的，比如眼泪、鱼干）
      for (let i = 0; i < n; i++) core.setParameterValueByIndex(i, def[i]);
      for (const k in set) core.setParameterValueByIndex(+k, set[k]);
      if (withPhys && phys) {
        try { if (phys.reset) phys.reset(); } catch (_) {}
        for (let s = 0; s < 24; s++) { for (const k in set) core.setParameterValueByIndex(+k, set[k]); try { phys.evaluate(core, 1 / 30); } catch (_) { break; } }
      }
      upd(core); app.renderer.render(model, { renderTexture: rt, clear: true });
      return app.renderer.extract.pixels(rt);
    };
    // 预热与测量各自借用当前姿势。等贴图上传时，宿主仍可渲染、拖动、缩放或切换模型。
    try {
      await pass(() => { for (let k = 0; k < 4; k++) snap({}); });
      await new Promise(r => setTimeout(r, 60));
      check();
      return await pass(measure);
    } finally { rt.destroy(true); }

    function measure() {
      snap({});
      const base = snap({});
      let area = 0; for (let i = 3; i < base.length; i += 4) if (base[i] > 20) area++;
      const cmp = px => cmpTo(px, base);
      const cmpTo = (px, base) => {       // 变了多少、变化部分重心（变之前 vs 变之后的 alpha 重心）
        let ch = 0, y0 = 0, y1 = 0, a0 = 0, a1 = 0, sum = 0, x0 = 0, x1 = 0;
        for (let i = 0; i < px.length; i += 4) {
          const d = Math.abs(px[i] - base[i]) + Math.abs(px[i + 1] - base[i + 1]) + Math.abs(px[i + 2] - base[i + 2]) + Math.abs(px[i + 3] - base[i + 3]);
          sum += d;
          if (d > 40) { ch++; const q = i / 4, y = Math.floor(q / W), x = q % W; if (base[i + 3] > 20) { y0 += y; x0 += x; a0++; } if (px[i + 3] > 20) { y1 += y; x1 += x; a1++; } }
        }
        return { vis: ch / Math.max(1, area), sum: sum / Math.max(1, area), dy: (a1 ? y1 / a1 : 0) - (a0 ? y0 / a0 : 0), dx: (a1 ? x1 / a1 : 0) - (a0 ? x0 / a0 : 0) };
      };
      const noise = cmp(snap({})).vis;                    // 同样的参数再画一次的差别 = 噪声底
      const test = (id, v, ctx) => {         // ctx：要在某个状态下才看得见（舌头 / 牙要张嘴）
        const i = idx(id); if (i < 0) return null;
        const c = {}; if (ctx) for (const k in ctx) { const j = idx(k); if (j >= 0) c[j] = ctx[k]; }
        const run = wp => { const rf = (ctx || wp) ? snap(c, wp) : base; const c2 = Object.assign({}, c, { [i]: v }); const r = cmpTo(snap(c2, wp), rf); r.vis = Math.max(0, r.vis - noise); return r; };
        let r = run(false);
        if (phys && r.sum < .02 * (test.eyeSum || 1)) { const r2 = run(true); if (r2.sum > r.sum) { r2.phys = true; r = r2; } }   // 看不到就带物理再看一次
        return r;
      };
      const onOf = (id, on) => { const i = idx(id); return on != null ? on : (Math.abs(mx(i) - def[i]) >= Math.abs(mn(i) - def[i]) ? mx(i) : mn(i)); };
      const R = prof.report, CAL = prof.cal = {};
      // 参照：闭一只眼变多少（眼睛上的符号和眼睛差不多大，按它来判断「看不看得见」，不受全身 / 半身构图影响）
      const er = test((prof.ids.eyeLOpen || [])[0], 0) || { vis: 0, sum: 0 };
      const eyeRef = Math.max(.0005, er.vis), eyeSum = Math.max(.01, er.sum); test.eyeSum = eyeSum;
      const MOUTH_CTX = prof.ids.mouthOpen ? { [prof.ids.mouthOpen[0]]: 1 } : null;
      // 符号：看得见吗？渐变还是开关？
      for (const role of Object.keys(prof.sym)) {
        const S = prof.sym[role], on = onOf(S.id, S.on), ctx = S.kind === 'mouth' && role !== 'pout' ? MOUTH_CTX : null, full = test(S.id, on, ctx);
        // 只删「几乎完全没变化」的（淡淡的脸红单个像素变化小，按强度总和算）；留着一个看不见的参数没坏处，误删才丢效果
        if (!full) { R.push(`✗ ${role}（${S.id}）模型里没有这个参数，去掉`); delete prof.sym[role]; continue; }   // 表情文件引用了模型没有的参数
        if (full.sum < eyeSum * .03 && S.on == null) { R.push(`✗ ${role}（${S.id}）画不出来，去掉`); delete prof.sym[role]; continue; }
        if (full.sum < eyeSum * .15) R.push(`· ${role} 偏淡（${(full.sum / eyeSum).toFixed(2)}×眼）`);
        const d = def[idx(S.id)], half = test(S.id, d + (on - d) * .35, ctx);
        if (full.phys) S.viaPhys = true;
        S.on = on; S.fade = half.sum > full.sum * .12 && half.sum < full.sum * .8; S.vis = +full.vis.toFixed(4);   // 按变化强度：开到 35% 时按比例出现 = 渐变
        CAL[role] = +(full.sum / eyeSum).toFixed(2);
      }
      // 眉毛：被刘海挡了多少 → 力度
      const bv = Math.max((test((prof.ids.browLY || [])[0], onOf((prof.ids.browLY || [])[0])) || { vis: 0 }).vis, 0);
      const ev = (test((prof.ids.eyeLOpen || [])[0], 0) || { vis: 0 }).vis;
      if (ev > 0) { const r = bv / ev; prof.gains.brow = r < .08 ? 1.7 : r < .2 ? 1.35 : 1; CAL.browVsEye = +r.toFixed(3); }
      // 睁眼时眼睛笑（EyeSmile）看不看得出：看不出就只在闭眼 / 挤眼时用
      if (prof.ids.eyeLSmile) {
        const sm = test(prof.ids.eyeLSmile[0], onOf(prof.ids.eyeLSmile[0]));
        prof.flags.smileOpen = !!sm && sm.vis > eyeRef * .25; CAL.smileOpen = sm ? +sm.vis.toFixed(4) : 0;
      }
      // 张嘴：标准 MouthOpenY 画出来几乎不动的模型（口型做在 A/I/U/E/O 上），换成变化最大的那个口型参数
      {
        const cands = ids.filter(id => /^Param(A|MouthA|MouthOpen\w*)$/i.test(id) || /^(あ|嘴巴?张开|开口|口开)/.test(prof.names && prof.names[id] || ''));
        const mo = prof.ids.mouthOpen ? (test(prof.ids.mouthOpen[0], onOf(prof.ids.mouthOpen[0])) || { sum: 0 }).sum : 0;
        let best = null;
        for (const id of cands) { if (prof.ids.mouthOpen && id === prof.ids.mouthOpen[0]) continue; const r = test(id, onOf(id)); if (r && (!best || r.sum > best.sum)) best = { id, sum: r.sum }; }
        if (best && best.sum > mo * 2 && best.sum > eyeSum * .05) { R.push(`张嘴：${prof.ids.mouthOpen ? prof.ids.mouthOpen[0] : '无'} 几乎不动，改用 ${best.id}`); prof.ids.mouthOpen = [best.id]; }
        CAL.mouthOpen = +(Math.max(mo, best ? best.sum : 0) / eyeSum).toFixed(2);
      }
      // 头：标准 AngleX 动不动；不动就换「角度X」那个
      for (const ax of ['angleX', 'angleY', 'angleZ']) {
        const a = prof.ids[ax], alt = prof.ids[ax + 'Alt'];
        const va = a ? (test(a[0], onOf(a[0])) || { vis: 0 }).vis : 0, vb = alt ? (test(alt[0], onOf(alt[0])) || { vis: 0 }).vis : 0;
        if (alt && vb > va * 1.5) { prof.ids[ax] = alt; R.push(`头 ${ax}：${a ? a[0] : '无'} 几乎不动，改用 ${alt[0]}`); }
      }
      // 嘴角：MouthForm 弱的话加力度
      const mf = prof.ids.mouthForm ? (test(prof.ids.mouthForm[0], onOf(prof.ids.mouthForm[0])) || { vis: 0 }).vis : 0;
      if (ev > 0 && mf > 0) prof.gains.mouth = mf / ev < .15 ? 1.3 : 1;
      // 耳朵：每个输出推正向，看重心往上（dy<0）还是往下
      for (const e of prof.ears) {
        const i = idx(e.id); if (i < 0) continue;
        const r = test(e.id, mx(i)); e.vis = r ? +r.vis.toFixed(4) : 0; e.up = r && Math.abs(r.dy) > .15 ? (r.dy < 0 ? 1 : -1) : 0;
      }
      prof.ears = prof.ears.filter(e => e.vis > Math.max(.0004, eyeRef * .08));
      // 尾巴：每节推正向，重心往下 = down 方向
      for (const t of prof.tails) for (const sg of t.segs) {
        const i = idx(sg.id); if (i < 0) continue;
        const r = test(sg.id, mx(i)); sg.vis = r ? +r.vis.toFixed(4) : 0; sg.down = r && Math.abs(r.dy) > .1 ? (r.dy > 0 ? 1 : -1) : 0;
      }
      // 整条尾巴一起推到一半，量扫过多大面积（相对眼睛）→ 引擎按它把幅度拉到和手调的 Blue cat 一样
      for (const t of prof.tails) {
        const set = {}; for (const sg of t.segs) { const i = idx(sg.id); if (i >= 0) set[i] = def[i] + (mx(i) - def[i]) * .5; }
        const r = cmp(snap(set)); t.sweep = +(Math.hypot(r.dx, r.dy) / rt.height * 100).toFixed(2);   // 尾巴重心移动 / 身高 %
      }
      for (const e of prof.ears) { const i = idx(e.id); if (i >= 0) e.sweep = +(e.vis / eyeRef).toFixed(2); }
      prof.tails = prof.tails.filter(t => t.segs.some(s => s.vis > Math.max(.0004, eyeRef * .08)));
      // 手势：看得见才用
      for (const g of Object.keys(prof.gestures).concat(Object.keys(prof.props).map(k => '@' + k))) {
        const G = g[0] === '@' ? prof.props[g.slice(1)] : prof.gestures[g], r = test(G.id, onOf(G.id, G.on));
        if (!r || r.sum < eyeSum * .1) { R.push(`✗ ${g} 画不出来，去掉`); if (g[0] === '@') delete prof.props[g.slice(1)]; else delete prof.gestures[g]; }
        else G.on = onOf(G.id, G.on);
      }
      CAL.noise = +noise.toFixed(4); CAL.area = area;
      R.push(`校准：噪声 ${noise.toFixed(4)}，面积 ${area}；眉 ×${prof.gains.brow || 1}，嘴 ×${prof.gains.mouth || 1}，睁眼笑${prof.flags.smileOpen ? '看得见' : '看不见（只在闭眼时用）'}，耳朵 ${prof.ears.length} 个有效，尾巴 ${prof.tails.length} 条`);
      return prof;
    }
  }

  // ------------------------------------------------------------ 一步到位：读 + 认 + 量（按模型地址缓存）
  // 缓存键：模型地址 + 表情 / 动作列表的指纹（换了表情文件或情绪映射就重建）
  function fingerprint(model) {
    const S = model.internalModel.settings, fr = (S && S.json && S.json.FileReferences) || {};
    const parts = [JSON.stringify((fr.Expressions || []).map(e => [e.Name, e.File])), JSON.stringify(Object.keys(fr.Motions || {}).map(g => [g, (fr.Motions[g] || []).map(m => (m && m.File) || '')])), fr.Physics || '', fr.DisplayInfo || ''];
    let h = 2166136261; const str = parts.join('|');
    for (let i = 0; i < str.length; i++) { h ^= str.charCodeAt(i); h = Math.imul(h, 16777619) >>> 0; }
    return h.toString(36);
  }
  const VISION_RETRY_MS = 6 * 3600 * 1000;
  const asking = new Map();      // 看图模型还没答完的档案：切走再切回同一个模型时接着用同一份，答案到了才补得上
  // 跨异步边界只保留身份，不能用旧的坐标或参数覆盖等待期间的宿主更新。
  function watchModel(model) {
    const internal = model.internalModel, core = internal.coreModel, data = core._model;
    const host = root.live2dManager?.currentModel === model ? root.live2dManager : null;
    return () => {
      if (model.destroyed || model.internalModel !== internal || internal.coreModel !== core || core._model !== data ||
          (host && (root.live2dManager !== host || host.currentModel !== model))) {
        throw new Error('Live2D model changed during calibration');
      }
    };
  }

  // 预热、测量、截图均为同步操作。必须在归还控制权前恢复模型，不能依赖停掉 ticker 来挡住其他渲染入口。
  async function held(app, model, opts, fn) {
    const ticker = opts.pauseTicker && app && app.ticker, wasOn = !opts.pause && ticker && ticker.started;
    const c = model.internalModel.coreModel, n = c.getParameterCount ? c.getParameterCount() : c._model.parameters.count;
    const v = []; for (let i = 0; i < n; i++) v.push(c.getParameterValueByIndex(i));
    const K = model.scale && model.anchor && { x: model.x, y: model.y, sx: model.scale.x, sy: model.scale.y, ax: model.anchor.x, ay: model.anchor.y, vis: model.visible, mask: model.mask };
    const previous = rawUpdate.get(c);
    if (typeof opts.rawUpdate === 'function') rawUpdate.set(c, opts.rawUpdate);
    try {
      if (opts.pause) opts.pause(); else if (wasOn) ticker.stop();
      const result = fn();
      return result && typeof result.then === 'function' ? await result : result;
    } finally {
      try {
        if (!model.destroyed && model.internalModel?.coreModel === c) {
          try {
            for (let i = 0; i < n; i++) c.setParameterValueByIndex(i, v[i]);
            if (n) upd(c);
          } finally {
            if (K) {
              model.x = K.x; model.y = K.y; model.scale.set(K.sx, K.sy); model.anchor.set(K.ax, K.ay);
              model.visible = K.vis; model.mask = K.mask;
              if (model.parent) model.updateTransform?.();
            }
          }
        }
      } finally {
        if (previous) rawUpdate.set(c, previous); else rawUpdate.delete(c);
        if (opts.resume) opts.resume(); else if (wasOn) ticker.start();
      }
    }
  }
  async function askVision(ask, prof) {
    if (typeof ask !== 'function') return true;
    try { return (await ask()) !== false; } catch (e) { prof.report.push('✗ 截图判断出错：' + ((e && e.name) || 'Error')); return false; }
  }

  // ------------------------------------------------------------ 一步到位：读 + 认 + 量（按模型缓存）
  async function profile(app, model, modelUrl, opts = {}) {
    const key = 'nekoAdapter:' + modelUrl, fp = fingerprint(model);
    const save = (prof, pending, at = Date.now()) => { try { localStorage.setItem(key, JSON.stringify({ v: 12, fp, prof, pendingVision: !!pending, visionAt: at })); } catch (_) {} };
    // 聊天模型看不了图：每个角色只告诉用户一次，真显示出来才算（记在档案里）。答案到的时候已经切走了，就等这个角色再上场时说
    const tell = prof => { if (prof.noImages && !prof.toldNoImages && typeof opts.onNoImages === 'function') prof.toldNoImages = opts.onNoImages(prof) === true; return !!prof.toldNoImages; };
    // 看图模型一个个答，慢的时候要几分钟：调用方给了 onLabelled 就先存一份「待重试」的、马上交出去用，答完再补标签
    const label = (prof, ask, keep = true) => {
      const done = askVision(ask, prof).then(ok => {
        if (ok) prof.noImages = false; else if (ask.refused) tell(prof);      // 超时、断网不提，之前欠着的提示也留到下次
        if (keep) save(prof, !ok);
      });
      if (typeof ask !== 'function' || typeof opts.onLabelled !== 'function') return done;
      if (keep) save(prof, true);
      const run = { fp, prof }; asking.set(key, run);
      done.then(() => { if (asking.get(key) === run) asking.delete(key); opts.onLabelled(prof); }).catch(() => {});
      return null;
    };
    const mayAsk = prof => app && opts.vision !== false && (typeof opts.usable !== 'function' || opts.usable(prof));
    if (!opts.fresh) {
      const run = asking.get(key); if (run && run.fp === fp) return run.prof;
      let c = null; try { c = JSON.parse(localStorage.getItem(key) || 'null'); } catch (_) {}
      if (c && c.v === 12 && c.fp === fp) {
        // 上次看图没问成（没配看图模型 / 超时）：隔一段时间只重试看图
        if (c.pendingVision && mayAsk(c.prof) && Date.now() - (c.visionAt || 0) > VISION_RETRY_MS) {
          const prof = c.prof;
          const ask = await labelExpsByVision(app, model, prof, Object.assign({}, opts, { deferAsk: true }));
          await label(prof, ask);
          return prof;
        }
        if (c.prof.noImages && !c.prof.toldNoImages && tell(c.prof)) save(c.prof, c.pendingVision, c.visionAt);
        return c.prof;
      }
    }
    const check = watchModel(model);
    const src = await loadSource(model, modelUrl, opts);
    check();
    const prof = analyzeStatic(src);
    prof.author = mineAuthor(src, prof);
    if (prof.author) for (const g in prof.author.groups) {
      const L = prof.author.groups[g], uniq = [...new Set(L.map(c => c.join('+') || '—'))];
      prof.report.push(`作者的 ${g}（${L.length} 个动作）：${uniq.slice(0, 8).join('、')}${prof.author.cheek[g] != null ? ' · 脸红 ' + prof.author.cheek[g] : ''}`);
    }
    let ask = null;
    if (app && opts.calibrate !== false) {
      await calibrate(app, model, prof, opts);
      check();
    }
    prof.exps = classifyExps(src, prof);
    if (mayAsk(prof) && !src.partial) ask = await labelExpsByVision(app, model, prof, Object.assign({}, opts, { deferAsk: true }));
    for (const X of prof.exps) prof.report.push(`表情「${X.name}」→ ${X.label ? X.label.emo + '（' + X.label.src + (X.label.what ? '：' + X.label.what : '') + '）' : X.blocked ? '连着被屏蔽的参数，不用' : '没认出来'}${X.covered ? ' · 已由符号层驱动' : ''}`);
    await label(prof, ask, !src.partial);
    return prof;
  }

  // ------------------------------------------------------------ profile → NekoFace 的 opts
  function toFaceOpts(prof) {
    const ids = {};
    for (const k in prof.ids) if (!k.endsWith('Alt')) ids[k === 'eyeLOpen' ? 'eyeLOpen' : k] = prof.ids[k];
    if (prof.sym.blush) ids.cheek = [prof.sym.blush.id];
    return { ids, profile: prof };
  }

  const API = { classifyExps, labelExpsByVision, analyzeStatic, mineAuthor, motionSummary, normGroup, loadSource, calibrate, profile, toFaceOpts, fingerprint, SYM_RX, BLOCK_RX, _held: held, _upd: upd, _askVision: askVision };
  if (typeof module !== 'undefined' && module.exports) module.exports = API;
  root.NekoAdapter = API;
})(typeof window !== 'undefined' ? window : globalThis);
