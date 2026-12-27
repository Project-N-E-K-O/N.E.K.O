/*!
 * neko-face.js — 多层次 + 细微表现的 Live2D 表情层（主界面角色；由 neko-face-bridge.js 接到语音和对话）
 *
 * 一句话不再对应「一种情绪 → 一组固定参数」，而是五层叠加：
 *
 *  ① 含义层  这句话里有哪些情绪成分、各多深。读语音程序给每句打的描述（"very doubtful, squinting at him"、
 *            "pouting like a spoiled girlfriend" …）+ 情绪标签 + 文字里的语气词，拆成 19 个成分，各带 0..1 的深浅。
 *            同一句「哈哈哈」，标成 delighted 是开心大笑，标成 mocking 是逗你的笑，标成 nervous 是尴尬的笑 —— 脸不一样。
 *            嘴上和心里不一致（假生气 + 撒娇、安慰时自己也难过）时，记下「被压住的那个」，后面让它漏出来。
 *  ② 深浅层  每个成分有一张「招募表」：浅的时候只动一两处（比如只有嘴角），越深招募的部位越多
 *            （眼睛 → 眉毛 → 头 → 身体 → 到顶才切大表情）。不是同一组参数放大缩小。
 *  ③ 时间层  一句话里也有起伏：成分在关键词处到达高点，之后退到余味；不同情绪起得快慢不同（惊讶 0.1 秒、难过 0.9 秒）。
 *            「哈哈哈」每个「哈」一下：眼睛只在笑的那一下挤成 ^ ^，头和身体跟着颠，笑完睁开、带着笑意说下去。
 *            叹气 = 先吸气抬肩，再呼气塌肩低头；深吸一口气；欲言又止 = 眼神飘开 + 抿嘴；「哼」= 扭头、下巴抬、眼睛偷偷瞟回来。
 *  ④ 细节层  一直在动的细微变化：眼皮随重音轻轻收紧、眉毛小跳（Cavé 1996：约七成和音高上扬同时）、
 *            说话时嘴角随音节小动（真人约 29 次/分）、左右眼笑意不完全对称、呼吸快慢深浅随情绪、身体慢慢换重心、
 *            被压住的情绪漏出来（Yan 2013：微表情总长 < 0.5 秒、起势 < 0.26 秒）。
 *  ⑤ 大表情  模型自带的表情文件（脸红、心心眼、哭哭 …），只在说到关键词、且那个成分真的到了高点时切。
 *
 * 头 / 眼神 / 眨眼的次数和幅度用「尺子」（真人 Seamless 21 人 + 论文 + 皮套主播）校过（标尺数据只用于调参，不随程序发布）。
 *
 * 用法（和 v1 一样）：
 *   const face = new NekoFace(live2dModel, { getTime: () => audio.currentTime, ids: { cheek: ['Param57'] } });
 *   face.setState('listening' | 'thinking' | 'speaking' | 'idle');
 *   face.speak(line)   // line.sentences = [{start,end,text,say?,mood?,weight?}]（秒，相对音频开头）
 *   face.onAudio({ env, voiced, f0, t });  face.endSpeech();  face.userKey();
 */
(function (global) {
  'use strict';

  // ================================================================== 可调参数
  const CFG = {
    lead: 0.12,                      // 表情比声音早多少（秒）
    after: { hold: 1.4, fadeTo: 0.4, fadeTau: 3.0, clear: 14 },   // 说完：保持 → 淡到余味 → 散掉
    flash: { prob: 0.12, firstProb: 0.25, randRate: 0.16, refractory: 1.3, amp: 0.45,
      a: 0.10, h: 0.16, hj: 0.12, r: 0.28, peakRatio: 1.3, pitchRatio: 1.03 },        // Cavé 1996
    nod: { prob: 0.42, amp: 3.5, a: 0.12, r: 0.32, refractory: 0.9 },
    corner: { prob: 0.25, amp: 0.2 },       // 说话时嘴角随音节的小动（真人嘴角 ~29 次/分）
    lidTight: { prob: 0.35, amp: 0.10 },
    furrow: { rate: 5.5, hesProb: .65, longProb: .4, negProb: .55, amp: .75, a: .3, h: .35, r: .65, gap: 2.5, listenProb: .45, base: { speak: .22, listen: .3, think: .35 } },   // 想词 / 专心时皱眉：真人 ~6.3 次/分，起 .37 s 落 .7 s（Seamless；Ekman 1979；Chovil 1991）     // 重音时眼皮轻轻收紧
    listen: { pauseGap: 0.6, flashProb: 0.35, nodProb: 0.55, amp: 0.3, keyNod: 0.05 },
    blink: {
      idle: [2.8, 7.5], speaking: [3.0, 8.0], listening: [2.4, 6.0], thinking: [1.6, 4.2],
      pauseProb: 0.4, gazeProb: 0.45, doubleProb: 0.12, burstProb: 0.2, burst: [0.35, 1.1], close: 0.07, closed: 0.035, open: 0.13, minGap: 0.8,
    },
    gaze: {
      tau: 0.035, headFollowX: 2, headFollowY: 1.2, headTau: 0.6,
      saccade: [0.8, 3.2], saccadeAmp: 0.07, glanceProb: 0.06, glanceAmp: 0.4, glanceDur: [0.6, 1.5],
      awayRate: { speaking: 19, listening: 12.5, idle: 9 }, awayDur: [0.4, 0.9], awayAmp: [0.5, 0.8],   // 真人
      thinkAwayProb: 0.1, think: { x: 0.55, y: 0.35 },
    },
    head: {                           // 真人：一直在动但不规律，说话时多；幅度取真人 ~60%
      talk: { yaw: 7.2, pitch: 4.2, roll: 5.0, hold: [0.3, 1.2], beatProb: 0.5 },
      quiet: { yaw: 4.6, pitch: 3.6, roll: 4.2, hold: [0.6, 2.2], beatProb: 0.45 },
      w: 5.5, beat: { yaw: 2.2, pitch: 3.0, back: [0.22, 0.42], yawProb: .2 }, stressBeat: 0.6,
      yawHold: [1.6, 4.2],            // 头的左右朝向换得慢、不来回翻（快速一左一右就是摇头）
      // McClave 2000：否定 → 摇头；「全部」→ 横扫；不确定 → 小幅摇 + 歪头
      inc: /全部|所有|一直|每次|每天|从来/g, unc: /可能|也许|大概|说不定|不一定|不知道/g,
      shakeGap: 4,                    // 两次摇头至少隔 4 秒；一句最多一次
    },
    body: { hold: [3.5, 9], x: 1.6, z: 1.3, w: 2.2 },     // 慢慢换重心
    hop: { level: 0.6, n: [2, 3], hz: 2.4, amp: 3.2, refractory: 5 },   // 开心 / 兴奋到高点：蹦两三下
    sway: { hz: 0.9, amp: 2.4 },                         // 开心 / 调皮：身体左右摇
    // 猫耳（物理算完再加：Blue cat 实测 Param38/45 竖起、41/44 负 = 压平、正 = 往前垂、39/46 往后转）
    ear: { twitchEvery: { idle: [5, 12], listening: [2.5, 6], speaking: [6, 14], thinking: [4, 9] } },
    // 尾巴：9 节旋转，按节延迟形成波浪
    bigExp: { min: .65, gap: 12, a: .25, hold: [1.2, 2.6], r: .7, linger: { gap: 4, w: .7, hold: [4, 6.5], r: 2.2 } },   // linger：说完后的情绪余味（挂几秒、慢慢落）   // 模型自带大表情：多深才放、间隔、起 / 停 / 落（秒）
    tail: { segs: 9, phase: 0.55, baseHz: 0.3, baseAmp: 0.14, physDamp: 0.45 },    // physDamp 只用在通用适配器
    breath: { rate: 0.27, depth: 0.5 },                   // 次/秒；情绪会改
    micro: { idleEvery: [2, 5.5], listenEvery: [1.4, 3.6], dur: [0.25, 0.45] },     // 空闲 / 倾听时的自发微表情；漏情 0.3~0.45 秒
    laugh: { syl: 0.17, squeeze: 1, headBack: 4.5, bounce: 1.3, bodyBounce: 0.9 },
    // ⑥ 符号层：模型自带的大表情（星星眼、眼泪、脸红、怒筋……）按程度连续掺进来，不再整段切换
    //   on / off = 涌上来 / 退下去的时间常数（秒）；group 里同一时间只亮一个（眼睛上的符号会互相盖住）
    sym: {
      def: {
        tear:   { group: 'eye',  on: 2.2, off: 7 },     // 湿润 → 泪汪汪 → 大哭（实测 0.3 / 0.6 / 1 都看得出）
        star:   { group: 'eye',  on: .1,  off: .8 },
        heart:  { group: 'eye',  on: .22, off: 1.2 },
        swirl:  { group: 'eye',  on: .25, off: 1.0 },
        money:  { group: 'eye',  on: .12, off: .9 },
        anger:  { group: 'vein', on: .25, off: 1.8 },
        gloom:  { group: 'gloom', on: .5, off: 2.4, cap: .5 },   // 这张模型的脸黑是一条压在眼睛上的阴影，太浓会糊脸
        flower: { group: 'flower', on: 1.2, off: 3 },
        fog:    { group: 'fog',  on: 1.2, off: 3, cap: .45 },
        tongue: { group: 'tongue', on: .1, off: .25 },
        paw:    { group: 'hand', on: .4,  off: .6, gate: .5 },    // 手势是换手的图层：过门槛才换，不做半透明
        doll:   { group: 'hand', on: .6,  off: 1.0, gate: .5 },
        game:   { group: 'hand', on: .6,  off: .5, gate: .5 },
        snack:  { group: 'hand', on: .5,  off: .4, gate: .5 },
        mic:    { group: 'hand', on: .5,  off: .4, gate: .5 },
        heartHands: { group: 'hand', on: .3, off: .5, gate: .5 },   // 比心
        coverMouth: { group: 'hand', on: .15, off: .4, gate: .5 },  // 捂嘴笑 / 捂嘴惊
        waveR:  { group: 'handR', on: .2, off: .4, gate: .5 },      // 打招呼（左右手各一组：作者会两只手一起挥——慌张地摆手）
        waveL:  { group: 'handL', on: .2, off: .4, gate: .5 },
        tearful: { group: 'eye', on: 1.6, off: 6 },                 // 泪眼（有的模型泪眼和流泪是两张）
        // 换掉整双眼睛的图（＞＜、半睁眼、无语线）：直接切，淡入淡出会和原来的眼睛叠出重影
        squeeze: { group: 'lid', on: .06, off: .18, gate: .5 },     // ＞＜ 眼
        halfLid: { group: 'lid', on: .1, off: .22, gate: .5 },      // 半睁眼（无语 / 怀疑 / 犯困）
        speechless: { group: 'lid', on: .1, off: .22, gate: .5 },   // 无语线（也是换眼睛，和上面两个同时只亮一个）
        sweat:  { group: 'sweat', on: .3, off: 2 },
        sleep:  { group: 'sleep', on: 2, off: 1.5 },
        pout:   { group: 'mouthv', on: .25, off: .6 },              // 嘟嘴（只在不说话的时候）
        teeth:  { group: 'mouthv', on: .1, off: .4 },               // 齿口（大笑 / 吼）
        panic:  { group: 'mouthv', on: .08, off: .5 },              // 慌张嘴
        ellipsis: { group: 'ellipsis', on: .3, off: .5 },           // 头顶的「……」（想了好一会儿 / 说不出话）
      },
      think: { ellipsisAfter: 2.2 },          // 想了这么久还没开口：冒「……」
      // 作者的用法（适配器从模型自带的情绪动作里读出来）：情绪高点按作者的组合出；空闲时偶尔做作者的待机小表情
      author: { idleEvery: [28, 60], idleHold: [2.2, 3.6], cheekBase: .85 },
      // 配套动画：转圈（度 / 秒）、来回摆（Hz）、往前推（一轮秒数）、汗滴（滑下 → 停 → 滑落）
      anim: { spin: 240, osc: 1.8, seq: 1.6, drip: [.3, 1.6, .6, .4] },
      mood: { up: 8, down: 25 },             // 情绪记忆：连着几句难过，眼泪会越积越多
      flush: { on: 1.1, off: 5 },            // 脸红是血管反应：慢慢涌上来，退得更慢
      idle: { after: [35, 60], hold: [12, 25] },   // 很久没人理：拿出游戏机 / 鱼干，有人说话就收起来
      // 关键词：[正则, 符号, 强度, 持续秒, 需要的成分（取最大，够 0.35 才出）]
      words: [
        [/呜呜|好难过|想哭|哭了|伤心|难受/, 'tear', 1, 3.5, ['sad', 'weary']],
        [/感动|谢谢你.{0,4}(一直|陪)/, 'tear', .45, 3, ['affection', 'gentle', 'joy']],
        [/气死|可恶|生气|过分/, 'anger', 1, 2.4, ['anger', 'sulk']],
        [/无语|又来了|服了你|真是的|完蛋|糟了/, 'gloom', .6, 2.2, ['weary', 'anger', 'sulk', 'fear', 'worry']],
        [/最喜欢|爱你|好幸福|超喜欢|喜欢你/, 'heart', 1, 2.2, ['affection', 'joy']],
        [/哇|好厉害|好棒|太棒了|真的吗|超级/, 'star', .85, 1.4, ['excite', 'surprise', 'joy']],
        [/蛋糕|草莓|好吃|零食|奶茶|吃的|钱|红包|礼物/, 'money', .8, 1.4, ['excite', 'joy', 'surprise']],
        [/晕|搞不懂|好复杂|头好痛|乱七八糟|绕/, 'swirl', .9, 1.6, ['doubt', 'surprise', 'worry', 'weary']],
        [/略略略|吐舌/, 'tongue', 1, .7, ['tease', 'sulk']],
        [/喵|撒娇|求求你|拜托|好不好嘛/, 'paw', 1, 2.4, ['affection', 'tease', 'shy']],
        [/好孤单|想你了|一个人.{0,4}(怕|孤单|难过|寂寞)|抱抱/, 'doll', 1, 3.5, ['sad', 'fear', 'weary', 'worry']],
        [/开心|陪着你|没关系的|一直在|晚安|辛苦了/, 'flower', .7, 3, ['gentle', 'joy', 'affection']],
        [/无语|服了|呵呵|行吧/, 'speechless', .9, 1.6, ['weary', 'doubt', 'sulk', 'tease']],
        [/比心|爱你哦|最爱你|么么/, 'heartHands', 1, 2.2, ['affection', 'joy']],
        [/^(你好|嗨|哈喽|回来啦|你回来了|早上好|早安|拜拜|再见|晚安|下次见)/, 'wave', 1, 1.8, ['joy', 'gentle', 'affection', 'excite', 'calm']],
        [/噗|偷笑|嘻嘻/, 'coverMouth', 1, 1.2, ['amuse', 'tease', 'shy']],
        [/^(……|\.\.\.|呃+|嗯……|那个……)/, 'ellipsis', 1, 1.6, ['hesitant', 'doubt', 'weary', 'shy', 'sulk']],
        [/好困|想睡|困了|zzz/, 'sleep', .7, 2.5, ['sleepy', 'weary']],
        [/唉|好累/, 'fog', .45, 2.6, ['weary', 'sad']],
      ],
    },
    accent: { enabled: true },        // 页面上的开关：关掉就不切大表情
    noise: { brow: 0.035, mouth: 0.03, lid: 0.025, head: 0.35 },
    drift: { yaw: { talk: 6.2, quiet: 4.2 }, w: 2.8 },   // 头左右的慢漂移（0.1~0.3 Hz，平滑，不是摇头）；左右转头用更慢的弹簧，滑过去
  };

  // ================================================================== ① 含义层：成分
  const DIMS = ['joy', 'amuse', 'tease', 'affection', 'shy', 'sad', 'weary', 'sulk', 'anger', 'surprise',
    'excite', 'curious', 'doubt', 'worry', 'gentle', 'hesitant', 'calm', 'fear', 'sleepy'];

  // 语音描述里的词 → 成分（按出现的都加，取大）
  const DESC = [
    [/laugh|giggl|chuckl/, { amuse: 1, joy: .5 }],
    [/delight|\bhapp|joy|cheer|bright|beam|glee/, { joy: .8 }],
    [/teas|mock|jab|cheeky|playful|smug|sarcas/, { tease: .75 }],
    [/spoiled|girlfriend|clingy|whin|coax/, { affection: .6, sulk: .25 }],
    [/pout|sulk|grumbl|huff|petulan/, { sulk: .9 }],
    [/unhappy/, { sulk: .3, sad: .25 }],
    [/angry|furious|scold|annoy|irritat|fum/, { anger: .85 }],
    [/embarrass|shy|fluster|blush|cheeks burning|bashful|sheepish/, { shy: .9 }],
    [/mumbl|whisper|under (?:her|his) breath/, { shy: .3, hesitant: .4 }],
    [/\bsad|sorrow|disappoint|hurt|heartbroken|melanchol/, { sad: .8 }],
    [/resign|weary|tired|exhaust|letting .{0,12}go|deflat/, { weary: .8 }],
    [/trailing off/, { hesitant: .45, weary: .2 }],
    [/hesitat|unsure|uncertain|awkward/, { hesitant: .8 }],
    [/nervous laugh|awkward laugh/, { hesitant: .6, shy: .4 }],
    [/doubt|squint|suspicious|skeptic|disbelie|narrow/, { doubt: .9 }],
    [/curious|wonder|interest|intrigu/, { curious: .7 }],
    [/asking|lilting up|question/, { curious: .3 }],
    [/surpris|gasp|shock|astonish|startl/, { surprise: .9 }],
    [/excit|eager|thrill|enthusias|bouncy/, { excite: .75 }],
    [/punchy|emphatic|calling out/, { excite: .35 }],
    [/worr|concern|anxious|uneasy/, { worry: .8 }],
    [/caring|compassion|gentle|sooth|tender|comfort|reassur/, { gentle: .8 }],
    [/\bcalm|relax|soft|serene/, { calm: .5 }],
    [/scared|afraid|fear|frighten|terrif/, { fear: .85 }],
    [/sleepy|drowsy|yawn/, { sleepy: .85 }],
    [/affection|loving|sweet|fond|adoring/, { affection: .7 }],
    [/proud|triumph|confident/, { joy: .5, excite: .3 }],
    [/roll(?:ing|s)? (?:her |his )?eyes|eye.?roll|dry|unimpressed|deadpan|flat/, { doubt: .45, weary: .3, tease: .4 }],
    [/genuine|sincere|heartfelt|impressed/, { joy: .3 }],
  ];
  // 主程序情绪标签（drama3 约 70 个）→ 成分
  const LABEL = {};
  const L = (dims, labels) => labels.split(/\s+/).forEach(l => { LABEL[l] = dims; });
  L({ joy: .7 }, 'happy bright satisfied grateful relieved optimistic hopeful praising cheering cute_proud proud confident');
  L({ amuse: .8, joy: .5 }, 'laughing chuckling');
  L({ excite: .8, joy: .4 }, 'excited eager shouting hysterical');
  L({ excite: .5, joy: .5 }, 'calling');
  L({ tease: .7, joy: .3 }, 'playful teasing cute_meow onee');
  L({ affection: .6, tease: .3 }, 'cute_beg');
  L({ tease: .6, doubt: .3 }, 'sarcastic');
  L({ shy: .8 }, 'shy ashamed');
  L({ affection: .7, shy: .3 }, 'intimate close');
  L({ gentle: .6, affection: .4 }, 'tender moved nostalgic');
  L({ gentle: .7, worry: .2 }, 'caring comforting sympathetic');
  L({ calm: .5 }, 'calm relaxed nonchalant natural mild');
  L({ calm: .3, excite: .2 }, 'earnest determined');
  L({ curious: .7 }, 'curious');
  L({ sad: .7 }, 'sad depressed regretful crying pessimistic low');
  L({ sad: .5, weary: .3 }, 'disappointed');
  L({ weary: .8, sad: .3 }, 'resigned sighing');
  L({ sad: .4, shy: .3 }, 'apologetic');
  L({ sad: .5, weary: .3 }, 'lonely');
  L({ worry: .7 }, 'worried anxious nervous tense');
  L({ doubt: .7, hesitant: .3 }, 'uncertain doubtful confused');
  L({ sulk: .8 }, 'sulky complaining cross');
  L({ sulk: .5, sad: .3 }, 'envious jealous');
  L({ anger: .8 }, 'angry scolding');
  L({ sulk: .55, weary: .3, anger: .3 }, 'frustrated');   // 「烦」多半是嗔怪，不是真生气
  L({ anger: .5, doubt: .3 }, 'disdainful disgusted');
  L({ surprise: .9 }, 'surprised');
  L({ fear: .8 }, 'afraid scared danger panting');
  L({ sleepy: .8 }, 'sleepy bored');
  // v1 的情绪类名也认（调试 ?pose= 用）
  L({ joy: .8 }, 'happy'); L({ excite: .8, joy: .4 }, 'excited'); L({ gentle: .7, affection: .3 }, 'tender');
  L({ weary: .5, sad: .5 }, 'lonely');

  // 文字里的语气词 → 成分（只在描述没给出这类成分时补）
  const TEXT = [
    [/哈哈|嘿嘿|嘻嘻|呵呵/, { amuse: .7, joy: .4 }],
    [/哼/, { sulk: .6 }],
    [/(?<![他她它](?:再也|已经|也|都|就|又|还)?)(才不|不想|不要|再也不)(要)?理你|(?<![他她它](?:再也|已经|也|都|就|又|还)?)不理你了|(你|人家)又迟到|(?<!没有|没|不|会|哪有)讨厌你|不跟你(玩|好)了/, { sulk: .75 }],
    [/^(唉|哎)/, { weary: .6, sad: .3 }],
    [/笨蛋|傻瓜|小笨/, { tease: .5, affection: .4 }],
    [/不好意思|害羞|讨厌啦|人家/, { shy: .6 }],
    [/没关系|别担心|不要紧|陪着你|别太?自责|别难过|别伤心/, { gentle: .6 }],
    [/真的吗|真的[？?]/, { surprise: .4 }],
    [/……\s*$|不过……|可是……/, { hesitant: .4 }],
    [/^(嗯|唔)/, { hesitant: .35, calm: .2 }],
    [/[！!]/, { excite: .3 }],
    [/[？?]\s*$/, { curious: .3 }],
    [/好累|累死/, { weary: .6 }],
    [/是不是.{0,4}累|辛苦|早点睡|要注意|熬夜|又不睡|不好好吃饭|着凉|感冒|发烧|手心.{0,4}(热|凉|冰)|多穿点|别累着/, { worry: .55, gentle: .45 }],
    [/不错|太好了|好棒|开心|成功|真棒|厉害|最爽|好爽|可以的|干得漂亮/, { joy: .55 }],
    [/没做出来|还是没|可惜|失败|没赶上/, { sad: .35, weary: .25 }],
    [/对不起|抱歉/, { sad: .4, shy: .3 }],
    // 常用情绪词（不靠语音标签也能认出来；任何模型、任何对话都走这里）
    [/难过|伤心|好难受|心疼|委屈|失落|好想哭|想哭|心里.{0,2}(堵|酸)/, { sad: .65 }],
    [/呜+|哭了|要哭|哭哭|眼泪|泪/, { sad: .7 }],
    [/孤单|寂寞|一个人.{0,4}(好|很)?(怕|难过|无聊)|想你/, { sad: .45, affection: .3 }],
    [/害怕|好怕|吓死|吓到|可怕|恐怖|不敢/, { fear: .65, worry: .3 }],
    [/担心|放心不下|怎么办|别出事|小心点/, { worry: .6 }],
    [/生气|气死|烦死|讨厌死|可恶|滚|闭嘴/, { anger: .65 }],
    [/不理我|不要我|别走|丢下我/, { sad: .55, sulk: .25 }],
    [/哇|天哪|居然|竟然|不会吧|什么[？?！!]/, { surprise: .55 }],
    [/好耶|太棒|超开心|好开心|好高兴|耶[！!]/, { joy: .75, excite: .5 }],
    [/喜欢你|爱你|最爱|么么|抱抱|亲亲/, { affection: .7, shy: .25 }],
    [/脸红|好羞|羞死|不要看/, { shy: .7 }],
    [/好困|想睡|困了|哈欠|晚安/, { sleepy: .55 }],
    [/好奇|为什么|怎么会|是什么/, { curious: .45 }],
    [/真的假的|才怪|骗人|是吗[？?]/, { doubt: .5 }],
    [/无聊|没意思|随便吧|算了/, { weary: .45 }],
    [/嘿嘿嘿|坏笑|偷笑|逗你/, { tease: .6 }],
    [/哭了我可不管|哭了别找我|有你好看|看我怎么收拾|等着瞧/, { tease: .6, affection: .2 }],
    [/不准|不许/, { sulk: .35, affection: .3 }],
    [/^乖|乖[。，！]|别紧张|别怕|没事的|不怕不怕/, { gentle: .6, affection: .3 }],
    [/^我在[。！呢]?$|我在呢|我陪着你|有我在|我一直都在/, { gentle: .6, affection: .45 }],
    [/别蒙我|别糊弄|糊弄我|别骗我|骗我/, { doubt: .5, sulk: .3 }],
    [/(?<![你我他她就])行吧|那我不问了|随你吧?/, { weary: .45, sulk: .25 }],   // 「我就说你行吧」是夸，不是无奈
    [/凑过来|过来[吧点]|贴贴/, { affection: .6, tease: .3 }],
    [/你都得|给我(听|看|记)|必须/, { tease: .4, sulk: .2 }],
    [/记住了|以后也只能|只能是我/, { affection: .45, tease: .3 }],
    // English
    [/\b(ha){2,}\b|\bhehe\b|\blol\b|\blmao\b/i, { amuse: .7, joy: .4 }],
    [/\b(so |really |very )?(happy|glad|great|awesome|wonderful|yay|amazing)\b/i, { joy: .6 }],
    [/\b(sad|upset|heartbroken|miss you|lonely|cry(ing)?|tears)\b/i, { sad: .65 }],
    [/\b(sorry|apologi[sz]e)\b/i, { sad: .4, shy: .3 }],
    [/\b(angry|mad|furious|annoying|annoyed|shut up|hate)\b/i, { anger: .6 }],
    [/\b(scared|afraid|terrified|frightened|creepy)\b/i, { fear: .65, worry: .3 }],
    [/\b(worried|worry|careful|be safe|take care)\b/i, { worry: .55, gentle: .3 }],
    [/\b(wow|whoa|what\?!|no way|really\?|seriously\?)\b/i, { surprise: .55 }],
    [/\b(love you|adore|hugs?|kiss(es)?)\b/i, { affection: .7, shy: .25 }],
    [/\b(embarrass(ed|ing)|blush(ing)?|shy)\b/i, { shy: .65 }],
    [/\b(sleepy|tired|exhausted|good ?night|yawn)\b/i, { sleepy: .5, weary: .3 }],
    [/\b(don'?t worry|it'?s okay|it'?s ok|i'?m here|it'?s alright)\b/i, { gentle: .6, affection: .3 }],
    [/\b(hmm+|well\.\.\.|um+|uh+)\b/i, { hesitant: .4 }],
    [/\b(boring|whatever|fine\.)/i, { weary: .45 }],
    [/\b(why|how come|i wonder|curious)\b/i, { curious: .4 }],
    // 日本語
    [/(笑|ふふ|えへへ|あはは|くすくす|ww+$)/, { amuse: .6, joy: .4 }],
    [/(嬉しい|うれしい|楽しい|たのしい|やった|最高(?![\u4e00-\u9fff])|よかった)/, { joy: .6 }],   // 「最高气温」不算
    [/(悲しい|かなしい|寂しい|さびしい|泣き|涙|つらい|辛い)/, { sad: .65 }],
    [/(ごめん|すみません|申し訳)/, { sad: .4, shy: .3 }],
    [/(怒|むかつく|うるさい|ムカ|許さない)/, { anger: .6 }],
    [/(怖い|こわい|恐い|やばい)/, { fear: .6, worry: .3 }],
    [/(心配|大丈夫[？?]|気をつけて)/, { worry: .55, gentle: .3 }],
    [/(えっ|えぇ|まさか|本当[？?]|ほんと[？?]|すごい)/, { surprise: .55 }],
    [/(好き|大好き|愛して)/, { affection: .7, shy: .25 }],
    [/(恥ずかしい|はずかしい|照れ)/, { shy: .65 }],
    [/(眠い|ねむい|おやすみ|疲れ)/, { sleepy: .5, weary: .3 }],
    [/(大丈夫だよ|安心して|そばにいる)/, { gentle: .6, affection: .3 }],
    // 한국어
    [/(ㅋㅋ+|ㅎㅎ+|하하|헤헤)/, { amuse: .7, joy: .4 }],
    [/(기뻐|기쁘|행복|좋아|신나|최고)/, { joy: .6 }],
    [/(슬퍼|슬프|외로|울고|눈물|속상)/, { sad: .65 }],
    [/(미안|죄송)/, { sad: .4, shy: .3 }],
    [/(화나|짜증|열받|싫어)/, { anger: .6 }],
    [/(무서|겁나)/, { fear: .6, worry: .3 }],
    [/(걱정|조심해)/, { worry: .55, gentle: .3 }],
    [/(?:^|[\s"'“])와+(?=[\s!?.,~…！？]|$)|와{2,}|헐|진짜[？?]|정말[？?]|대박/, { surprise: .55 }],   // 「와」也是「和」：只认句首 / 单独喊出来的
    [/(사랑해|좋아해)/, { affection: .7, shy: .25 }],
    [/(부끄러|창피)/, { shy: .65 }],
    [/(졸려|피곤|잘 자)/, { sleepy: .5, weary: .3 }],
    [/(괜찮아|걱정 마|내가 있잖아)/, { gentle: .6, affection: .3 }],
  ];
  // 文字明确说了反话的：把对应成分去掉（「哭了我可不管」不是难过）
  const TEXT_NOT = [[/哭了我可不管|哭了别找我|才不会哭|哭什么哭/, ['sad']], [/不(生气|气)了|没生气/, ['anger']], [/不怕|别怕/, ['fear']],
    [/\bnot (sad|upset)\b|\bdon'?t (be sad|cry)\b/i, ['sad']], [/\bnot (angry|mad)\b/i, ['anger']], [/\bdon'?t be (scared|afraid)\b|\bnot (scared|afraid)\b/i, ['fear']],
    [/\bnot (?:so |very |really |too )?(happy|glad|great|amazing)\b/i, ['joy']], [/\b(don'?t|do not|no need to|nothing to) worry\b/i, ['worry']],
    [/怒らない|怒ってない|怒ってません|怒らないで/, ['anger']], [/心配しないで|心配ない|心配いらない/, ['worry']],
    [/걱정\s?마|걱정하지\s?마|걱정\s?없/, ['worry']], [/화나지\s?않|화\s?안\s?나/, ['anger']], [/(?<![가-힣])안\s?좋아|좋지\s?않/, ['joy']],
    // 开心 / 喜欢的否定。「开不开心」「是不是喜欢你」是问句，「怎么会不喜欢你」「谁不喜欢你」是反话，
    //  「不得不」「要不是」是固定说法，都不算否定。韩文的「안」要在词头（미안、동안 末尾的不是）
    [/(?<![开高有是能会谁]|怎么|哪有|谁说|谁说我|不得|没人|没有人|要(?=不是))[不没](?:太|很|是|有|怎么|那么)*(?:开心|高兴)|不太棒|(?<!厉害)不厉害|(?<!有)[不没]有?成功|(?<!可)不可以的/, ['joy', 'excite']],
    [/(?<![喜爱有是能会谁]|怎么|哪有|谁说|谁说我|不得|没人|没有人|要(?=不是))[不没](?:太|很|是|有|怎么|那么|再|会|想|能|敢)*(?:喜欢|爱)你/, ['affection', 'shy']],
    [/(?<!要|想)不(?:要|想)(?:你)?(?:抱抱|亲亲|贴贴)/, ['affection']],
    [/(?:(?<!\bcould)n['’]t|n['’]t(?!\s+(?:love|adore)\s+you\s+(?:any\s+)?more\b)|(?<!n['’]t\s+|\b(?:how|why)\s+(?:can|could|would|should)\s+\w+\s+)\bnot|\bnever)\s+(?:really\s+|even\s+|actually\s+)?(?:love|adore)\b/i, ['affection', 'shy']], [/n['’]t\s+(?:so\s+|very\s+|really\s+)?(?:happy|glad|great)\b/i, ['joy']],
    [/好き(?:じゃ|では)(?:ない|なく|なかった|あり)|愛して(?:い)?(?:ない|ません)/, ['affection', 'shy']],
    [/(?:사랑|좋아)하지\s?않|(?<![가-힣])안\s?(?:사랑|좋아)해/, ['joy', 'affection', 'shy']]];
  // 括号里的动作描写（模型回复里常有：（猫耳耷拉下来，声音发颤））→ 当作描述，和语音标签同等可信
  const STAGE = [
    [/耷拉|垂下|低下头|低头|声音发颤|哽咽|红了眼|眼眶|抽泣|吸鼻子/, { sad: .7 }],
    [/发抖|缩成一团|往后缩|躲到|吓得/, { fear: .7 }],
    [/揪着|攥紧|咬着?嘴唇|别过脸|扭过头/, { hesitant: .4, sulk: .3 }],
    [/脸红|耳尖红|红着脸|捂脸|害羞/, { shy: .75 }],
    [/鼓起腮帮|嘟嘴|哼了一声|叉腰/, { sulk: .7 }],
    [/眯眼笑|笑出声|笑得|咯咯笑|捂嘴笑/, { amuse: .7, joy: .5 }],
    [/眼睛一亮|眼睛发光|蹦起来|跳起来|摇尾巴|尾巴摇/, { excite: .7, joy: .5 }],
    [/歪头|眨眨眼|凑近|盯着/, { curious: .5 }],
    [/蹭|抱住|靠在|依偎|贴贴/, { affection: .7, gentle: .3 }],
    [/叹气|叹了口气|揉眼睛|打哈欠/, { weary: .5, sleepy: .2 }],
    [/瞪|咬牙|握拳|炸毛/, { anger: .65 }],
    [/愣住|僵住|瞪大眼|吓了一跳/, { surprise: .7 }],
    [/轻轻|温柔|摸摸|拍拍/, { gentle: .6 }],
    [/埋在|颈窝|缠得|搂住|圈住|抱紧|按在你心口|握住你|往怀里/, { affection: .75 }],
    [/声音发闷|指尖轻颤|轻颤|微微发抖/, { shy: .4, hesitant: .35 }],
    [/尾巴晃得更欢|尾巴晃得快|尾巴摇得|晃得更欢|尾巴竖/, { excite: .55, joy: .5 }],
    [/占有欲|醋/, { affection: .5, sulk: .35 }],
    [/眼尾泛红|眼角泛红/, { shy: .5, affection: .3 }],
    [/舒展开|松了口气|放松下来|笑了笑/, { calm: .55, gentle: .35 }],
    [/刮你|捏你|揉你|弹你|戳你|轻刮/, { tease: .55, affection: .4 }],
    [/尾巴尖(轻轻)?(晃|扫)/, { affection: .25, calm: .25 }],
  ];
  // 嘴上 / 心里不一致：显出来的 → 被压住、会漏出来的
  const MASK = [
    [d => d.sulk > .3 && (d.affection > .2 || d.tease > .2), 'joy'],          // 假生气，其实在撒娇
    [d => d.gentle > .4 && d.sad > .2, 'sad'],                                  // 安慰别人，自己也难过
    [d => d.shy > .4 && d.joy + d.affection > .3, 'joy'],                       // 害羞里藏着高兴
    [d => d.joy > .4 && d.weary > .3, 'weary'],                                 // 强颜欢笑
    [d => d.anger > .3 && d.sad > .2, 'sad'],
  ];

  // ================================================================== ② 深浅层：招募表
  // 通道：归一化 −1..1（眉 / 眼 / 嘴 / 脸红 / 视线），角度单位度（head*/body*）；
  // energy 头动幅度倍率增减；blinkMul / awayMul 眨眼、移开视线的频率增减；breath 呼吸快慢增减。
  // 每行 [通道, 量, 门槛]：成分深浅 x 超过门槛后才开始招募这个部位，越深越满。
  // Blue cat 实测：笑眼只有眼睛半闭时才出现（所以开心要一起降 eyeOpen）；嘴型张嘴时最明显；眉毛隔着刘海要推大。
  const RECIPE = {
    joy:       [['mouthForm', .77, .1], ['eyeSmile', .4, .25], ['eyeOpen', -.26, .2], ['cheek', .2, .45], ['browY', -.12, 0],
                ['headY', 1.2, .4], ['headZ', 1.4, .55], ['mouthOpen', .1, .6], ['bodyY', .8, .6], ['energy', .35, .4], ['breath', .1, .5], ['earUp', .5, .3], ['tailHz', 0.84, .3], ['tailAmp', 0.193, .2], ['sway', .6, .5], ['hop', 1, .6]],
    amuse:     [['mouthForm', .82, .05], ['eyeSmile', .48, .2], ['eyeOpen', -.26, .15], ['mouthOpen', .14, .3], ['cheek', .22, .4], ['browY', -.1, 0],
                ['headY', 1.5, .4], ['energy', .45, .3], ['bodyY', .6, .6], ['earUp', .4, .3], ['tailHz', 0.98, .3], ['tailAmp', 0.22, .2], ['hop', .7, .7]],
    tease:     [['mouthForm', .45, 0], ['eyeSmile', .4, .1], ['eyeOpen', -.18, .1], ['browAsym', .55, .2], ['headZ', 4.2, .3],
                ['headX', 4, .45], ['headY', 2, .5], ['energy', .2, .4], ['earUp', .3, .2], ['earAsym', .5, .3], ['tailHz', 0.56, .2], ['tailAmp', 0.165, .2], ['sway', .7, .3]],
    affection: [['eyeSmile', .35, 0], ['eyeOpen', -.12, 0], ['mouthForm', .4, 0], ['headZ', -2.8, .3], ['cheek', .3, .4],
                ['browA', .3, .5], ['bodyZ', -1, .6], ['blinkMul', -.15, .3], ['earFlat', -.2, .2], ['tailHz', 0.28, .2], ['tailAmp', 0.165, .2], ['tailCurl', .3, .4], ['sway', .4, .4]],
    shy:       [['cheek', .9, 0], ['gazeY', -.32, .1], ['eyeOpen', -.25, .15], ['mouthForm', .2, .1], ['gazeX', .28, .25],
                ['headY', -6, .2], ['headZ', -2.8, .3], ['browA', .5, .4], ['awayMul', 1, 0], ['blinkMul', .6, .3],
                ['bodyY', -.8, .55], ['energy', -.25, .3], ['earFlat', .45, .2], ['earBack', .3, .4], ['tailCurl', .5, .3], ['tailAmp', -0.055, .3]],
    sad:       [['mouthForm', -.45, .1], ['browA', .5, .15], ['browF', -.3, .3], ['browY', -.15, 0], ['eyeOpen', -.4, 0], ['mouthOpen', .08, .3], ['gazeY', -.32, .3],
                ['headY', -3.5, .2], ['bodyY', -1.2, .55], ['energy', -.4, 0], ['breath', -.08, .3], ['earDroop', .8, .1], ['tailDroop', .8, .1], ['tailAmp', -0.083, .2], ['tailHz', -0.14, .2]],
    weary:     [['eyeOpen', -.4, 0], ['browA', .4, .2], ['headY', -5, .2], ['mouthForm', -.3, .3], ['headZ', -2.8, .4],
                ['bodyY', -1.4, .4], ['gazeY', -.22, .3], ['energy', -.5, 0], ['breath', -.08, .2], ['earDroop', .7, .1], ['tailDroop', .7, .2], ['tailAmp', -0.083, .2], ['tailHz', -0.14, .2]],
    sulk:      [['mouthForm', -.5, 0], ['browY', -.5, .1], ['browA', -.5, .1], ['eyeOpen', -.18, .15], ['browF', -.5, .2],
                ['headX', -9, .2], ['gazeX', .32, .2], ['headY', 3, .3], ['cheek', .45, .35], ['bodyX', -2, .5], ['earFlat', .5, .1], ['earBack', .5, .2], ['tailLash', .5, .3], ['tailHz', 0.35, .3]],
    anger:     [['browY', -.75, 0], ['browA', -.65, 0], ['browF', -.8, .1], ['eyeOpen', -.2, .1], ['mouthForm', -.45, 0],
                ['headY', -2, .3], ['bodyX', 2, .5], ['energy', -.35, .2], ['blinkMul', -.4, .3], ['breath', .15, .5], ['earFlat', 1, 0], ['earBack', .8, .2], ['tailLash', 1, .2], ['tailHz', 1.05, .3], ['tailAmp', 0.165, .3]],
    surprise:  [['browY', 1.25, 0], ['browA', .45, 0], ['eyeOpen', .25, 0], ['mouthOpen', .62, 0], ['mouthForm', -.3, 0], ['headY', 2.5, .1], ['energy', .7, .2],
                ['bodyY', 1.2, .4], ['blinkMul', -.5, 0], ['breath', .2, .5], ['earUp', 1, 0], ['tailPuff', 1, .2], ['tailAmp', -0.083, .2]],
    excite:    [['browY', .6, 0], ['eyeOpen', .3, 0], ['mouthForm', .6, 0], ['mouthOpen', .16, .3], ['headY', 3, .3],
                ['energy', .6, 0], ['bodyY', 1, .5], ['breath', .18, .3], ['earUp', .8, 0], ['tailHz', 1.26, .2], ['tailAmp', 0.275, .2], ['sway', .5, .4], ['hop', 1.2, .55]],
    curious:   [['browY', .5, 0], ['browAsym', .4, .1], ['eyeOpen', .2, .1], ['headZ', 4.9, .15], ['headX', 3, .4],
                ['mouthForm', -.1, .2], ['bodyY', .5, .5], ['blinkMul', -.2, .3], ['earUp', .7, 0], ['earAsym', .4, .2], ['tailCurl', .6, .2], ['tailHz', 0.21, .3]],
    doubt:     [['eyeOpen', -.35, 0], ['browAsym', .7, .1], ['browY', -.2, .1], ['headZ', -4.2, .15], ['mouthForm', -.35, .2],
                ['headY', -2, .3], ['headX', -3, .5], ['blinkMul', -.3, .3], ['earAsym', .7, .1], ['earBack', .3, .3], ['tailCurl', .3, .3], ['tailAmp', -0.055, .2]],
    worry:     [['browA', .9, 0], ['browY', .3, .1], ['browF', -.4, .2], ['mouthForm', -.45, .2], ['eyeOpen', .05, .3],
                ['headY', -2, .3], ['blinkMul', .4, .2], ['awayMul', .5, .3], ['earBack', .5, .1], ['earFlat', .3, .3], ['tailDroop', .3, .3], ['tailCurl', .3, .3]],
    gentle:    [['eyeSmile', .38, 0], ['eyeOpen', -.15, 0], ['mouthForm', .5, 0], ['browA', .35, .2], ['headZ', -3.5, .2],
                ['energy', -.3, 0], ['bodyZ', -1, .5], ['breath', -.05, .2], ['earFlat', -.1, .2], ['tailHz', -0.07, 0], ['tailAmp', 0.11, .2]],
    hesitant:  [['mouthForm', -.15, 0], ['browA', .3, .2], ['awayMul', 1.5, 0], ['headZ', 2.1, .3], ['gazeY', -.1, .3], ['earBack', .3, .2], ['earAsym', .3, .3], ['tailCurl', .3, .3]],
    calm:      [['eyeSmile', .18, 0], ['eyeOpen', -.08, 0], ['mouthForm', .25, 0], ['energy', -.3, 0], ['breath', -.05, 0], ['tailAmp', 0.055, 0], ['tailHz', -0.07, 0]],
    fear:      [['browY', .9, 0], ['browA', .65, 0], ['eyeOpen', .45, 0], ['mouthForm', -.55, 0], ['mouthOpen', .7, 0],
                ['headY', -2, .3], ['bodyY', -.8, .4], ['bodyX', -2, .5], ['energy', .4, .2], ['breath', .25, .3], ['earFlat', .9, 0], ['earBack', 1, .1], ['tailPuff', .8, .2], ['tailCurl', .6, .3]],
    sleepy:    [['eyeOpen', -.6, 0], ['browA', .2, .2], ['headZ', -4.2, .2], ['headY', -4, .3], ['energy', -.6, 0], ['breath', -.08, 0], ['earDroop', .6, .1], ['tailDroop', .5, .1], ['tailHz', -0.175, 0]],
  };
  // 起得快慢 / 退得快慢（秒）
  const TIMING = {
    surprise: [.1, 1.2], fear: [.15, 1.5], anger: [.3, 2], sulk: [.35, 1.8], joy: [.2, 1.4], amuse: [.15, 1.0],
    excite: [.2, 1.2], tease: [.3, 1.2], affection: [.6, 2], shy: [.5, 2.5], sad: [.9, 2.5], weary: [.8, 2.5],
    worry: [.5, 1.8], gentle: [.7, 2], curious: [.25, 1], doubt: [.3, 1.2], hesitant: [.3, .8], calm: [.8, 2], sleepy: [1, 2],
  };
  const CH = ['eyeOpen', 'eyeSmile', 'squeeze', 'browY', 'browA', 'browF', 'browAsym', 'mouthForm', 'mouthOpen', 'cheek',
    'headX', 'headY', 'headZ', 'bodyX', 'bodyY', 'bodyZ', 'gazeX', 'gazeY', 'energy', 'blinkMul', 'awayMul', 'breath',
    'earUp', 'earFlat', 'earDroop', 'earBack', 'earAsym', 'earL', 'earR', 'tailHz', 'tailAmp', 'tailCurl', 'tailDroop', 'tailPuff', 'tailLash', 'sway', 'hop'];
  // 漏出来的微表情长什么样（Yan 2013：< 0.5 秒）
  const LEAK = {
    joy: { mouthForm: .45, eyeSmile: .35, eyeOpen: -.12 }, sad: { browA: .6, mouthForm: -.4, eyeOpen: -.1 },
    weary: { eyeOpen: -.25, browA: .35, mouthForm: -.25 }, anger: { browY: -.4, browA: -.5, mouthForm: -.3 },
  };
  // 挑眉幅度倍率；生气 / 闹别扭时重音改成压眉
  const FLASH_GAIN = { excite: 1.3, surprise: 1.3, curious: 1.2, joy: 1, amuse: 1, tease: 1.1, calm: .8, gentle: .7,
    shy: .6, worry: .8, sad: .4, weary: .35, sleepy: .3, fear: .9, doubt: .5, hesitant: .7, affection: .8 };
  const PRESS_BROW = { anger: 1, sulk: .7, doubt: .5 };

  const IDS = {
    browLY: ['ParamBrowLY'], browRY: ['ParamBrowRY'], browLA: ['ParamBrowLAngle'], browRA: ['ParamBrowRAngle'],
    browLF: ['ParamBrowLForm'], browRF: ['ParamBrowRForm'], eyeLOpen: ['ParamEyeLOpen'], eyeROpen: ['ParamEyeROpen'],
    eyeLSmile: ['ParamEyeLSmile'], eyeRSmile: ['ParamEyeRSmile'], eyeBallX: ['ParamEyeBallX'], eyeBallY: ['ParamEyeBallY'],
    mouthForm: ['ParamMouthForm'], mouthOpen: ['ParamMouthOpenY'], cheek: ['ParamCheek'],
    angleX: ['ParamAngleX'], angleY: ['ParamAngleY'], angleZ: ['ParamAngleZ'],
    bodyX: ['ParamBodyAngleX'], bodyY: ['ParamBodyAngleY'], bodyZ: ['ParamBodyAngleZ'], breath: ['ParamBreath'],
    // 猫耳 / 尾巴：每个模型不一样，由通用适配器（neko-face-adapter.js）按模型认出来，经 opts.ids / opts.profile 传入
    earLFlat: [], earRFlat: [], earLUp: [], earRUp: [], earLBack: [], earRBack: [],
    s_tear: [], s_star: [], s_heart: [], s_swirl: [], s_money: [], s_anger: [], s_gloom: [], s_flower: [], s_fog: [], s_tongue: [],
    s_paw: [], s_doll: [], s_game: [], s_snack: [], mouthUp: [], mouthDown: [],
    tail0: [], tail1: [], tail2: [], tail3: [], tail4: [], tail5: [], tail6: [], tail7: [], tail8: [],
  };
  const SIGN = {};

  // ================================================================== 小工具
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  const rnd = (a, b) => a + Math.random() * (b - a);
  const gauss = () => { let u = 0; for (let i = 0; i < 6; i++) u += Math.random(); return (u - 3) / 0.707; };
  const degCurve = u => Math.pow(Math.max(0, Math.min(1, u)), 0.75);
  const approach = (c, t, tau, dt) => c + (t - c) * (1 - Math.exp(-dt / Math.max(1e-4, tau)));
  const smooth01 = x => { x = clamp(x, 0, 1); return x * x * (3 - 2 * x); };
  const pick = a => a[Math.floor(Math.random() * a.length)];
  function pulse(age, a, h, r) {
    if (age < 0) return 0;
    if (age < a) return smooth01(age / a);
    if (age < a + h) return 1;
    if (age < a + h + r) return 1 - smooth01((age - a - h) / r);
    return 0;
  }
  function makeSlow() {     // 很慢的平滑起伏（0.1~0.3 Hz）
    const k = [rnd(.09, .13), rnd(.15, .21), rnd(.23, .3)], p = k.map(() => rnd(0, 6.283));
    return t => Math.sin(t * k[0] * 6.283 + p[0]) * .5 + Math.sin(t * k[1] * 6.283 + p[1]) * .32 + Math.sin(t * k[2] * 6.283 + p[2]) * .18;
  }
  function makeNoise() {
    const k = [rnd(.13, .21), rnd(.29, .43), rnd(.61, .83)], p = k.map(() => rnd(0, 6.283));
    return t => Math.sin(t * k[0] * 6.283 + p[0]) * .55 + Math.sin(t * k[1] * 6.283 + p[1]) * .3 + Math.sin(t * k[2] * 6.283 + p[2]) * .15;
  }
  const zeroDims = () => { const d = {}; DIMS.forEach(k => { d[k] = 0; }); return d; };
  const addDims = (d, src, k = 1) => { for (const n in src) d[n] = Math.max(d[n] || 0, src[n] * k); };

  // 字在句子里的时间：标点、省略号占的时间比字长
  const clean = t => String(t || '').replace(/<[^>]+>/g, '').replace(/[\uE000-\uE002]/g, '');   // 私用区的括号标记（桥接按括号栈加的）不进分析
  function timeAt(s, idx) {
    const t = clean(s.text), w = ch => (/[，,、]/.test(ch) ? 2.2 : /[。！？!?；]/.test(ch) ? 2.8 : ch === '…' ? 2 : 1);
    let tot = 0, before = 0;
    for (let i = 0; i < t.length; i++) { const x = w(t[i]); if (i < idx) before += x; tot += x; }
    return s.start + (tot ? before / tot : 0) * Math.max(0.05, s.end - s.start);
  }

  // ================================================================== 读一句话 → 计划
  const _descRun = { key: null, n: 0 };
  function analyze(s, prevDims) {
    const say = String(s.say || ''), text = clean(s.text);
    const desc = (say.match(/\[([^\]]+)\]/g) || []).map(x => x.slice(1, -1).toLowerCase()).join(', ');
    // 三路来源分开算：语音标签（drama3 按整段随机挑的，最不可靠）/ 括号里的动作描写 / 文字本身
    const dd = zeroDims();
    for (const [rx, add] of DESC) if (rx.test(desc)) addDims(dd, add);
    const lab = LABEL[s.mood];
    if (lab) addDims(dd, lab, clamp(0.55 + 0.3 * (s.weight || 0), 0.4, 1.1));
    const sd = zeroDims();
    // 动作描写：一句里成对的括号，或者桥接标出来的旁白段（括号跨了好几句，每句单独看不成对）
    const stage = ((say + ' ' + String(s.text || '')).match(/\uE000[^\uE001]*\uE001|[（(][^）)]{2,40}[）)]/g) || []).join(' ');
    if (stage) for (const [rx, add] of STAGE) if (rx.test(stage)) addDims(sd, add);
    // 按分句读文字：否定只管它自己那一句（「之前不开心，但现在很开心」后半句的开心不被抹掉）
    const textDims = zeroDims(), negAt = {}, posAt = {};
    //  中文的转折词留在后半句里（「不过……」要靠它认出犹豫）；「不但」「不过分」不是转折，不切
    String(text || '').split(/[,，、;；]|\bbut\b|\bhowever\b|(?<!不)(?=但)|(?=可是|不过(?!分))|でも|けど|하지만/i).forEach((c, ci) => {
      if (!c.trim()) return;
      const cd = zeroDims();
      for (const [rx, add] of TEXT) if (rx.test(c)) addDims(cd, add);
      for (const [rx, ks] of TEXT_NOT) if (rx.test(c)) for (const k of ks) { cd[k] = 0; negAt[k] = ci; }
      for (const k of DIMS) if (cd[k] > 0) { textDims[k] = Math.max(textDims[k], cd[k]); posAt[k] = ci; }
    });
    // 同一个标签连着用在好几句上（drama3 一段只打一次）：第二句起标签只信一半、再往后更少
    const key = (s.mood || '') + '|' + desc.split(',').slice(0, 2).join(',').replace(/\b(very|a little|slightly|really)\b/g, '').trim();   // 后半截是随机挑的修饰，不算
    if (key === _descRun.key) _descRun.n++; else { _descRun.key = key; _descRun.n = 0; }
    let wDesc = _descRun.n === 0 ? 1 : _descRun.n === 1 ? .55 : .35;
    // 文字自己有明确情绪、而且和标签正负相反：信文字
    const val = x => (x.joy + x.amuse + x.affection + x.excite + x.gentle + x.tease * .5) - (x.sad + x.anger + x.fear + x.worry + x.sulk * .7 + x.weary * .6);
    const tMax = Math.max(...DIMS.map(k => textDims[k])), sMax = Math.max(...DIMS.map(k => sd[k]));
    if (tMax >= .5 && val(textDims) * val(dd) < 0) wDesc *= .35;
    if (sMax >= .5) wDesc *= .7;                  // 有动作描写就以描写为主
    const d = zeroDims();
    for (const k of DIMS) d[k] = Math.max(dd[k] * wDesc, sd[k], textDims[k]);
    const denied = k => k in negAt && !(posAt[k] > negAt[k]);         // 被否定、后面也没再说回来
    for (const k in negAt) if (denied(k)) d[k] = 0;                    // 标签 / 描写给的这项也去掉
    if (textDims.worry >= .5 || textDims.gentle >= .5) d.anger = Math.min(d.anger, .3);   // 心疼的唠叨不是生气
    const fromDesc = DIMS.some(k => dd[k] > 0);
    // 程度词
    let gain = 1;
    if (/\bvery\b|extremely|so much|really/.test(desc)) gain = 1.15;
    if (/a little|slightly|a bit|faint/.test(desc)) gain = 0.6;
    for (const k of DIMS) d[k] = clamp(d[k] * gain, 0, 1);
    // 笑的种类：尴尬的笑、讽刺的笑里「好笑 / 开心」是假的，压下去
    if (d.hesitant > .5 || d.shy > .6) { d.amuse *= .45; d.joy *= .6; }
    if (d.tease > .5 && (d.doubt > .3 || d.weary > .25)) { d.amuse *= .6; d.joy *= .5; }
    // 什么都没读出来：接上一句的余味
    const empty = !DIMS.some(k => d[k] > 0.05);
    if (empty && prevDims) for (const k of DIMS) d[k] = denied(k) ? 0 : prevDims[k] * 0.6;
    // 被压住的情绪
    let leak = null;
    for (const [test, what] of MASK) if (test(d)) { leak = what; break; }
    // 事件
    const ev = [];
    const lower = say.toLowerCase();
    const laughRx = /(哈|嘿|嘻|呵){2,}/g; let m;
    while ((m = laughRx.exec(text))) ev.push({ kind: 'laugh', i: m.index, n: m[0].length });
    if (!ev.length && /\[laughs?\]|\[giggles?\]|\[chuckles?\]/.test(lower)) ev.push({ kind: 'laugh', i: 0, n: 3 });
    if (/\[sighs?\]/.test(lower) || /^(唉|哎)/.test(text)) ev.push({ kind: 'sigh', i: 0 });
    if (/\[takes a deep breath\]|\[deep breath\]|\[inhales?\]/.test(lower)) ev.push({ kind: 'inhale', i: 0 });
    if (/\[hesitates?\]/.test(lower) || /^(嗯|唔)……/.test(text)) ev.push({ kind: 'hesitate', i: 0 });
    let k2 = text.indexOf('……'); while (k2 >= 0) { ev.push({ kind: 'hesitate', i: k2 }); k2 = text.indexOf('……', k2 + 2); }
    if (/^(诶|欸|咦|啊)/.test(text)) ev.push({ kind: 'startle', i: 0 });
    if (/roll(?:ing|s)? (?:her |his )?eyes|eye.?roll|sarcas/.test(desc)) ev.push({ kind: 'eyeroll', i: Math.max(0, text.length - 4) });
    const hm = text.indexOf('哼'); if (hm >= 0) ev.push({ kind: 'huff', i: hm });
    const em = say.match(/<emphasis>([^<]+)<\/emphasis>/); if (em && text.indexOf(em[1]) >= 0) ev.push({ kind: 'emph', i: text.indexOf(em[1]) });
    // 高点：第一个有分量的事件或关键词；没有就句子前 30%
    const keyIdx = ev.length ? Math.min(...ev.map(e => e.i)) : Math.floor(text.length * 0.3);
    return { dims: d, leak, ev, apexIdx: keyIdx, desc };
  }

  // ================================================================== 摇头：只在真的否定 / 拒绝 / 不信的时候，按场合分种类
  //   「不」字大多不是否定动作：不好意思、不错、不过、不管、好不好、是不是、对不起、看不懂、特别、别人……
  const SHAKE_EXCLUDE = new RegExp([
    '不错', '不好意思', '不过', '不管', '不论', '不然', '不如', '不久', '不断', '不少', '不仅', '不得了', '了不起', '不禁', '忍不住',
    '舍不得', '对不起', '差不多', '不得不', '不停', '来不及', '不一定', '不知道', '不客气', '不用谢', '没关系', '没事', '没问题',
    '好不好', '是不是', '对不对', '要不要', '能不能', '会不会', '行不行', '可不可以', '有没有', '想不想', '去不去', '吃不吃',
    '特别', '别人', '分别', '区别', '告别', '别的', '级别', '性别',
    '[看听吃睡想做走跑说记找拿写算猜认买]不[到懂下着完了起见清住动出过]', '[看听吃睡想做走跑说记找拿写算猜认买]得[到懂下着完了起见清住动出过]',
  ].join('|'), 'g');
  const SHAKE_RULES = [   // [正则, 类别]；按顺序，一句只取第一个
    [/才(没|不)|不是啦|不是的|没有啦|哪有|胡说|不对不对|才怪/, 'deny'],
    [/不要|不行|不可以|不准|不许|不用了|算了|别(这样|闹|碰|过来|看|说了|乱)/, 'refuse'],
    [/天哪|天啊|不会吧|怎么可能|真是的|受不了|服了|拿你没办法/, 'exasperate'],
    [/不是|没有|不对|不会/, 'plain'],
  ];
  const COMFORT = /别(担心|怕|哭|难过|在意|着急)|不用(担心|怕|着急)|不会的|没事的|不怕/;
  function planShake(text, d, ev) {
    text = clean(text);
    if (COMFORT.test(text)) return null;                                 // 安慰人：点头 / 歪头，不摇
    if ((ev || []).some(e => e.kind === 'huff')) return null;            // 「哼」已经扭头了
    const masked = text.replace(SHAKE_EXCLUDE, m => '　'.repeat(m.length));
    let hit = null;
    for (const [rx, kind] of SHAKE_RULES) { const m = rx.exec(masked); if (m) { hit = { kind, i: m.index, word: m[0] }; break; } }
    if (!hit) return null;
    const rhetorical = /[？?]\s*$/.test(text) && /吗|呢|吧/.test(text);    // 反问：「你不是说好八点回来吗？」—— 歪头，不摇
    const sadish = Math.max(d.sad, d.weary) > .45 && d.sad + d.weary > d.anger + d.sulk + d.tease;
    let k = hit.kind;
    if (k === 'plain') {
      if (rhetorical || sadish || d.gentle > .5 || d.affection > .5) return null;    // 难过地说「没做出来」、温柔地说话：不摇
      if (Math.random() > .4) return null;                               // 平常的「不是…是…」只偶尔带一下
    }
    if (k === 'deny' && rhetorical) return null;
    if (k === 'exasperate' && (d.sad > .5 || Math.max(d.weary, d.amuse, d.sulk, d.anger, d.tease) < .3)) return null;   // 惊喜的「天哪」不摇，无奈 / 好笑 / 不满才摇
    // 种类 → 摇法（幅度°、频率、来回几次、附带的脸）
    let style;
    if (k === 'refuse' && sadish) style = { name: 'plead', amp: 2.2, hz: 1.6, cyc: 1, ch: { browA: .4, gazeY: -.15 } };         // 难过地「不要走」：慢、小
    else if ((k === 'deny' || k === 'refuse') && d.shy > .35) style = { name: 'shyDeny', amp: 3, hz: 3.4, cyc: 2, ch: { headY: -2.5, gazeY: -.3, eyeOpen: -.2, cheek: .3 } };   // 「不是啦」：快、小、低头
    else if ((k === 'refuse' || k === 'deny') && d.tease > .4 && d.tease >= d.sulk) style = { name: 'tease', amp: 3.5, hz: 2.8, cyc: 1.5, ch: { headZ: 4, mouthForm: .3 } };
    else if ((k === 'deny' || k === 'refuse') && (d.sulk > .35 || d.anger > .35)) style = { name: d.anger > .6 ? 'firm' : 'sulkDeny', amp: d.anger > .6 ? 5.5 : 4.5, hz: d.anger > .6 ? 2.2 : 2.5, cyc: 1.5, ch: { headY: 3, eyeOpen: -.1 } };
    else if (k === 'exasperate') style = { name: 'exasperate', amp: 3.5, hz: 1.5, cyc: 1.5, ch: { eyeOpen: -.35, browA: .2, mouthForm: d.amuse + d.joy > .4 ? .25 : -.1 } };   // 「真是的」：慢慢摇、半闭眼
    else if (k === 'deny' || k === 'refuse') style = { name: k, amp: 3.5, hz: 2.6, cyc: 1.5, ch: {} };
    else style = { name: 'plain', amp: 2, hz: 2.6, cyc: .75, ch: {} };   // 纠正：半个小摇
    const lvl = Math.max(d.anger, d.sulk, d.shy, d.tease, d.amuse, d.weary, .4);
    style.amp *= .75 + .4 * lvl;
    return Object.assign({ i: hit.i, word: hit.word, kind: k }, style);
  }

  // ================================================================== 主体
  class NekoFace {
    constructor(model, opts = {}) {
      this.model = model; this.opts = opts;
      this.core = model.internalModel.coreModel;
      this.getTime = opts.getTime || (() => 0);
      this.cfg = CFG; this.enabled = true; this.state = 'idle';
      this.events = [];
      this.stats = { stress: 0, stressFlash: 0, randFlash: 0, listenFlash: 0, nods: 0, blinks: 0, pauseBlinks: 0, leaks: 0, laughs: 0 };
      this._resolveParams();
      this.dim = zeroDims(); this.dimTarget = zeroDims(); this.base = zeroDims();
      this.ch = {}; CH.forEach(c => { this.ch[c] = 0; });
      this.pulses = []; this.cues = [];
      this.clock = 0; this.line = null; this.sentIdx = -1; this.speechEnd = null; this.plan = null; this.lastDims = null;
      this.audio = { meanEnv: 0, nEnv: 0, f0s: [], prev: [0, 0], lastFlash: -9, lastNod: -9, firstInSent: true, silentFor: 0, voicedFor: 0, lastT: -1 };
      this.blink = { next: rnd(1.5, 4), t0: -9, last: -9, double: false };
      this.gaze = { x: 0, y: 0, tx: 0, ty: 0, next: rnd(.5, 2), glanceUntil: -1, hx: 0, hy: 0 };
      this.micro = { next: rnd(...CFG.micro.idleEvery) };
      this.typing = { last: -9, keys: 0, armed: false };
      this.hm = { x: 0, y: 0, z: 0, vx: 0, vy: 0, vz: 0, tx: 0, ty: 0, tz: 0, next: 0, back: null };
      this.bm = { x: 0, z: 0, vx: 0, vz: 0, tx: 0, tz: 0, next: 0 };
      this.sym = {}; this.symPop = []; this.mood = zeroDims(); this.flush = 0; this.lastUser = 0; this.idleProp = null;
      Object.keys(CFG.sym.def).forEach(k => { this.sym[k] = 0; });
      this.br = { ph: 0 }; this.tl = { ph: 0 }; this.ear = { next: rnd(2, 6) }; this.hop = { last: -99 };
      this.nz = { yd: makeSlow(), hx: makeNoise(), hy: makeNoise(), hz: makeNoise(), b: makeNoise(), m: makeNoise(), lid: makeNoise(), asym: makeNoise() };
      this._lastNow = performance.now();
      this._added = {};
      // 宿主拿到表演锁之后才接管（opts.deferActive）；独立页面直接接管
      this._active = false;
      if (!opts.deferActive) this.setActive(true); else this.enabled = false;
      // 动作更新之前：撤销上一帧的叠加量；交还后要放回默认值的参数也在这里写（之后新持有者的动作会盖上去）
      this._onBefore = () => {
        this._flushReset();
        this._undoAdds();
      };
      this._onUpdate = () => this._tick();
      this._onFinal = () => {      // 物理算完之后：耳朵、尾巴的姿势和摆动；符号层；嘴微张和口型同步取大的
        if (this.enabled && this._post) this._writePost();
        if (this.enabled && this._symOut) this._writeSym();
        if (this.enabled) this._writeBig();
        this.lateWrite();
      };
      model.internalModel.on('beforeMotionUpdate', this._onBefore);
      model.internalModel.on('afterMotionUpdate', this._onUpdate);      // 在物理之前写：头发跟着动
      model.internalModel.on('beforeModelUpdate', this._onFinal);
    }

    // 接管 / 交还。接管时：真人没有「待机动作」——停掉模型的待机循环和运行库的呼吸摆动（呼吸我们自己推），
    // 运行库自带的眨眼也停（它在动作更新之后写眼睛，会盖掉表情层的睁闭眼），不自动看鼠标。交还时原样恢复
    setActive(on) {
      on = !!on; this.enabled = on;
      if (on === this._active) return;
      this._active = on;
      const im = this.model.internalModel;
      if (on) { if (this.opts.noIdle !== false) this._stripIdle(im); }
      else this._restoreIdle(im);
    }
    _stripIdle(im) {
      const S = this._stripped = {};
      try { S.breath = im.breath; im.breath = undefined; } catch (_) {}
      try { S.eyeBlink = im.eyeBlink; im.eyeBlink = undefined; } catch (_) {}
      try { const mm = im.motionManager; if (mm && mm.groups) { S.idle = mm.groups.idle; mm.groups.idle = '__no_idle__'; mm.stopAllMotions(); } } catch (_) {}
      try { if (this.model.autoFocus !== undefined) { S.autoFocus = this.model.autoFocus; this.model.autoFocus = false; } } catch (_) {}
    }
    // 交还时把表情层用绝对值写过的参数（眉、眼、笑眼、嘴角、眼珠、呼吸、符号、腮红……）放回默认值。
    //  运行库在动作更新之后保存参数并每帧恢复，不放回的话角色会停在最后一刻的表情上。
    //  下一帧的 beforeMotionUpdate 里写：新持有者的动作随后更新，会盖在默认值上
    _resetWritten() {
      const ids = new Set();
      for (const k in this.P) { const p = this.P[k]; if (p && p.i != null && !/^(angle|body)/.test(k)) ids.add(p.i); }
      for (const A of (this.anims || [])) if (A && A.i != null) ids.add(A.i);
      try { this._pendingReset = [...ids].map(i => [i, this._neutral({ i, min: -Infinity, max: Infinity, def: this.core.getParameterDefaultValue(i) })]); } catch (_) { this._pendingReset = null; }   // 换模型时旧模型可能已经销毁
    }
    _flushReset() { const R = this._pendingReset; this._pendingReset = null; if (R) for (const [i, v] of R) this.core.setParameterValueByIndex(i, v); }
    _restoreIdle(im) {
      const S = this._stripped; if (!S) return;
      this._resetWritten();
      this._stripped = null;
      try { if (S.breath !== undefined) im.breath = S.breath; } catch (_) {}
      try { if (S.eyeBlink !== undefined) im.eyeBlink = S.eyeBlink; } catch (_) {}
      try { const mm = im.motionManager; if (mm && mm.groups && S.idle !== undefined) mm.groups.idle = S.idle; } catch (_) {}
      try { if (S.autoFocus !== undefined) this.model.autoFocus = S.autoFocus; } catch (_) {}
      this._undoAdds();
    }
    // 嘴微张（惊讶 / 笑）和口型同步取大的。宿主如果在渲染前最后一刻还会写口型（主程序的口型覆盖），
    // 在它之后再调一次，保证情绪带出来的张嘴不被口型的 0 盖掉
    lateWrite(core) {
      const c = core || this.core, p = this.P.mouthOpen, b = this.enabled ? this._mouthBias || 0 : 0;
      if (!p || b <= 0.01) return;
      const cur = c.getParameterValueByIndex(p.i), want = p.min + clamp(b, 0, 1) * (p.max - p.min);
      if (want > cur) c.setParameterValueByIndex(p.i, want);
    }
    destroy() {
      try {
        const im = this.model.internalModel;
        im.off('afterMotionUpdate', this._onUpdate); im.off('beforeMotionUpdate', this._onBefore); im.off('beforeModelUpdate', this._onFinal);
        this._undoAdds();
        this.setActive(false);
        this._flushReset();        // 没有下一帧来写了：模型还在的话现在就放回去
      } catch (_) {}
    }
    _resolveParams() {
      const core = this.core, P = {};
      for (const [k, ids] of Object.entries(Object.assign({}, IDS, this.opts.ids || {}))) {
        for (const id of ids) {
          const i = core.getParameterIndex(id);
          if (i >= 0) { P[k] = { id, i, min: core.getParameterMinimumValue(i), max: core.getParameterMaximumValue(i), def: core.getParameterDefaultValue(i) }; break; }
        }
      }
      // 通用适配器的档案：符号 / 手势 / 道具 / 耳朵 / 尾巴
      const pr = this.opts.profile; this.prof = pr || null;
      const res = id => { const i = core.getParameterIndex(id); return i >= 0 ? { id, i, min: core.getParameterMinimumValue(i), max: core.getParameterMaximumValue(i), def: core.getParameterDefaultValue(i) } : null; };
      if (pr) {
        for (const g of ['sym', 'gestures', 'props']) for (const k in pr[g] || {}) { const r = res(pr[g][k].id); if (r) P['s_' + k] = r; }
        for (const e of pr.ears || []) { const r = res(e.id); if (r) P['ear:' + e.id] = r; }
        for (const t of pr.tails || []) for (const sg of t.segs) { const r = res(sg.id); if (r) P['tail:' + sg.id] = r; }
        if (pr.sym && pr.sym.blush) { const r = res(pr.sym.blush.id); if (r) P.cheek = r; }
      }
      this.P = P;
      this._resolveExps(res);
      this.bigOn = null; this.bigLast = -99;
      // 配套动画参数：范围决定动法
      this.anims = [];
      if (pr && pr.anims) for (const a of pr.anims) {
        const r = res(a.id); if (!r || (!P['s_' + a.for])) continue;
        const span = r.max - r.min, mode = a.for === 'sweat' && r.max > 2 ? 'drip' : span >= 90 ? 'spin' : r.min < 0 ? (a.for === 'coverMouth' ? 'pose' : 'osc') : 'seq';
        this.anims.push(Object.assign(r, { for: a.for, mode, t0: null, ph: Math.random() }));
      }
      this._animOut = [];
      this._coverPose = 1;
      this._idleMomentAt = null;
    }
    // 看图模型的回答晚到了：标签补在同一份档案上，只重算用哪些整套表情，不碰正在演的
    refreshExps() {
      const c = this.core;
      this._resolveExps(id => { const i = c.getParameterIndex(id); return i >= 0 ? { id, i, min: c.getParameterMinimumValue(i), max: c.getParameterMaximumValue(i), def: c.getParameterDefaultValue(i) } : null; });
    }
    _resolveExps(res) {
      const pr = this.prof;
      // 通用适配器：模型自带的大表情（打好情绪标签、而且符号层没有逐个参数驱动的）→ 情绪高峰时整套淡入
      this.bigExps = [];
      const blockedIds = new Set((pr && pr.blockedIds) || []);
      if (pr && pr.exps) for (const X of pr.exps) {
        if (!X.label || X.covered || X.kind === 'costume' || X.params.some(([id]) => blockedIds.has(id))) continue;   // 连着被屏蔽参数（换装 / 水印 / 常驻开关）的整套不用
        const ps = X.params.map(([id, v, b]) => { const r = res(id); return r && { ...r, v: +v, b: b || 'Add' }; }).filter(Boolean);
        if (ps.length) this.bigExps.push({ name: X.name, emo: X.label.emo, deg: X.label.deg || .7, gesture: X.kind === 'gesture', ps });
      }
      // 用户在模型管理里给情绪绑定的表情（{ happy: [表情名…] }）：认得出参数的都收下，不管我们自己有没有给它打上标签，
      // 碰到换装、帽子这类开关的也收：是用户自己选的，主程序原来也照放
      this.mapExps = {};
      const MX = this.opts.mapExps || {};
      if (pr && pr.exps) for (const g in MX) {
        const names = new Set((MX[g] || []).map(String)), L = [];
        for (const X of pr.exps) {
          if (![X.name, X.alias, ...(X.aliases || [])].some(n => n != null && names.has(String(n)))) continue;
          const ps = X.params.map(([id, v, b]) => { const r = res(id); return r && { ...r, v: +v, b: b || 'Add' }; }).filter(Boolean);
          if (ps.length) L.push({ name: X.name, emo: g, deg: .8, ps, mapped: true });
        }
        if (L.length) this.mapExps[String(g).toLowerCase()] = L;
      }
    }
    // 中性值：用户在参数编辑器里存过的值（宿主经 opts.neutral 给，随时可能改），没存过就是模型默认值
    _neutral(p) {
      let v; try { v = this.opts.neutral ? this.opts.neutral(p.i) : undefined; } catch (_) {}
      return Number.isFinite(v) ? clamp(v, p.min, p.max) : p.def;
    }
    _setN(k, n) {
      const p = this.P[k]; if (!p) return;
      n = clamp(n * (SIGN[k] || 1), -1, 1);
      const d = this._neutral(p);
      this.core.setParameterValueByIndex(p.i, n >= 0 ? d + n * (p.max - d) : d + n * (d - p.min));
    }
    _set01(k, n) {
      const p = this.P[k]; if (!p) return;
      const d = this._neutral(p), lo = Math.abs(d - p.def) > 1e-4 ? d : p.min;     // 用户存过值：从那个值往上推
      this.core.setParameterValueByIndex(p.i, lo + clamp(n, 0, 1) * (p.max - lo));
    }
    // 运行库每帧 save/load 参数，直接加会累积：记下加了多少，下一帧动作更新前减回去
    _addDeg(k, d) {      // 记实际加上去的量：到了参数边界会被截断，按请求量减回去会把基础姿态挪走
      const p = this.P[k]; if (!p || !d) return;
      const before = this.core.getParameterValueByIndex(p.i);
      this.core.addParameterValueByIndex(p.i, d);
      const got = this.core.getParameterValueByIndex(p.i) - before;
      if (got) this._added[k] = (this._added[k] || 0) + got;
    }
    _undoAdds() {
      for (const k in this._added) { const p = this.P[k]; if (p && this._added[k]) this.core.addParameterValueByIndex(p.i, -this._added[k]); }
      this._added = {};
    }
    _addPost(k, n) {          // 物理之后加（−1..1 → 参数范围），不会累积：物理每帧重写这些参数
      const p = this.P[k]; if (!p || !n) return;
      const cur = this.core.getParameterValueByIndex(p.i);
      this.core.setParameterValueByIndex(p.i, clamp(cur + n * (n >= 0 ? p.max - p.def : p.def - p.min), p.min, p.max));
    }
    _authorGroup(dom) {
      return { joy: 'happy', excite: 'happy', amuse: 'happy', affection: 'happy', tease: 'happy', sad: 'sad', weary: 'sad',
        anger: 'angry', sulk: 'angry', surprise: 'surprised', fear: 'surprised', worry: 'surprised', shy: 'shy' }[dom] || null;
    }
    _authorCombo(groups, g) {     // 从作者在这一组里用过的组合挑一个（用得多的更常出）；只要模型里真有的
      const L = ((groups || {})[g] || []).filter(c => c.length && c.every(k => this.P['s_' + k]));
      return L.length ? L[Math.floor(Math.random() * L.length)] : null;
    }
    _popCombo(combo, at, hold, d) {
      for (const k of combo) {
        if (k === 'coverMouth') this._coverPose = d && (d.surprise > .5 || d.fear > .4) && this._valence(d) < .3 ? -1 : 1;   // 吃惊捂嘴 / 偷笑捂嘴
        this._pop(k, 1, at, hold);
      }
    }
    _bigExprCue(d, apex, s) {   // 情绪够深（≥ .65）、离上次 ≥ 12 秒才放；一次一个；手势表情只配对应的情绪
      if (this.clock - this.bigLast < CFG.bigExp.gap) return;
      let dom = null, dv = 0; for (const k of DIMS) if (d[k] > dv) { dv = d[k]; dom = k; }
      // 用户自己绑定的表情最优先
      const mg = this._authorGroup(dom), ml = mg && (this.mapExps || {})[mg];
      if (ml && dv >= CFG.bigExp.min) { this._startBig(ml[Math.floor(Math.random() * ml.length)], apex, dv); return; }
      // 模型作者在情绪动作里配好的组合（星星眼 + 齿口 + 捂嘴……）：按作者的用法出
      const au = this.prof && this.prof.author;
      if (au && dv >= CFG.bigExp.min) {
        let g = this._authorGroup(dom); if (g === 'shy' && !(au.groups.shy || []).length) g = 'happy';
        const combo = g && this._authorCombo(au.groups, g);
        if (combo) {
          this._popCombo(combo, apex - .1, CFG.bigExp.hold[0] + (CFG.bigExp.hold[1] - CFG.bigExp.hold[0]) * dv, d);
          this.bigLast = this.clock; this._log('author:' + g, { combo: combo.join('+'), w: +dv.toFixed(2) });
          return;
        }
      }
      if (!this.bigExps.length) return;
      const alias = { amuse: ['joy', 'amuse'], joy: ['joy', 'amuse'], affection: ['affection', 'joy'], worry: ['worry', 'fear'], fear: ['fear', 'worry'], weary: ['weary', 'doubt'], doubt: ['doubt', 'weary'], dizzy: ['dizzy'] };
      const want = alias[dom] || [dom];
      const cands = this.bigExps.filter(X => want.includes(X.emo) && dv >= CFG.bigExp.min + (X.deg - .7) * .3);
      if (!cands.length) return;
      this._startBig(cands[Math.floor(Math.random() * cands.length)], apex, dv);
    }
    _startBig(X, apex, dv, hold) {
      const B = CFG.bigExp, w = X.mapped ? 1 : clamp(.55 + (dv - B.min) * 1.3, .55, 1);      // 用户自己绑定的照文件里的值完整显示：帽子、眼镜这类开关只开七成会半透明
      this.bigOn = { X, at: this.clock + (apex - this.getTime()) - B.a * .5, a: B.a, h: hold || B.hold[0] + (B.hold[1] - B.hold[0]) * dv, r: B.r, w };   // 用一直往前走的时钟：说完话语音时间归零也能淡出
      this.bigLast = this.clock; this._log('expr:' + X.name, { emo: X.emo, w: +w.toFixed(2), mapped: !!X.mapped });
    }
    // 情绪余味：主程序给的情绪（回合的情绪分析）在说完 / 没在说话时用模型自己的大表情挂几秒再慢慢落下（原来的表情系统会一直挂到下一次情绪）
    _linger(label) {
      if (!label || this.clock - this.bigLast < CFG.bigExp.linger.gap || (this.bigOn && this.clock < this.bigOn.at + this.bigOn.a + this.bigOn.h)) return;
      const g = String(label).toLowerCase(), B = CFG.bigExp;
      let L = (this.mapExps || {})[g];
      if (!L) {
        const d = LABEL[g]; if (!d) return;
        let dom = null, dv = 0; for (const k in d) if (d[k] > dv) { dv = d[k]; dom = k; }
        const alias = { amuse: ['joy', 'amuse'], joy: ['joy', 'amuse'], affection: ['affection', 'joy'], worry: ['worry', 'fear'], fear: ['fear', 'worry'], weary: ['weary', 'doubt'], doubt: ['doubt', 'weary'] };
        const want = alias[dom] || [dom];
        L = (this.bigExps || []).filter(X => want.includes(X.emo) && !X.gesture && X.deg <= .85);    // 余味用不夸张的那几套
      }
      if (!L || !L.length) {
        // 没有可挂的整套表情：挂模型作者在这种情绪动作里用的符号组合（嘟嘴 + 无语、星星眼……），不挥手
        const au = this.prof && this.prof.author;
        const C = ((au && au.groups[g]) || []).map(c => c.filter(k => this.P['s_' + k] && !/^wave/.test(k))).filter(c => c.length);   // 挥手去掉，其余照用
        if (g === 'neutral' || !C.length) return;
        const combo = C[Math.floor(Math.random() * C.length)];
        this._popCombo(combo, null, rnd(B.linger.hold[0], B.linger.hold[1]), Object.assign(zeroDims(), LABEL[g] || {}));
        this.bigLast = this.clock; this._log('linger', { label: g, combo: combo.join('+') });
        return;
      }
      const X = L[Math.floor(Math.random() * L.length)];
      this._startBig(X, this.getTime() + .35, B.linger.w, rnd(B.linger.hold[0], B.linger.hold[1]));
      this.bigOn.w = X.mapped ? 1 : B.linger.w; this.bigOn.r = B.linger.r; this.bigOn.at = this.clock + .35 - B.a * .5;
      this._log('linger', { label: g, name: X.name });
    }
    _writeBig() {
      const O = this.bigOn; if (!O) return;
      const age = this.clock - O.at, v = pulse(age, O.a, O.h, O.r) * O.w;
      if (age > O.a + O.h + O.r) { this.bigOn = null; return; }
      if (v <= 0) return;
      for (const p of O.X.ps) {     // 和 Live2D 表情一样的三种混合，按权重淡入淡出
        const cur = this.core.getParameterValueByIndex(p.i);
        const tgt = p.b === 'Multiply' ? cur * (1 + (p.v - 1) * v) : p.b === 'Overwrite' ? cur + (p.v - cur) * v : cur + p.v * v;
        this.core.setParameterValueByIndex(p.i, clamp(tgt, p.min, p.max));
      }
    }
    _writeSym() {         // 符号写在物理之后（有的模型符号是物理输出）；只往「开」的方向推，不压掉手动切的表情
      for (const [p, val] of this._animOut) this.core.setParameterValueByIndex(p.i, clamp(val, p.min, p.max));
      for (const k in this._symOut) {
        const v = this._symOut[k], p = k === '__cheek' ? this.P.cheek : this.P['s_' + k]; if (!p || v < .002) continue;
        const sp = this.prof && (this.prof.sym[k] || this.prof.gestures[k] || this.prof.props[k] || (k === '__cheek' && this.prof.sym.blush));
        const on = sp && sp.on != null ? sp.on : p.max, want = p.def + (on - p.def) * clamp(v, 0, 1), cur = this.core.getParameterValueByIndex(p.i);
        this.core.setParameterValueByIndex(p.i, on >= p.def ? Math.max(cur, want) : Math.min(cur, want));
      }
    }
    _writePost() {
      if (this.prof) return this._writePostGeneric();
      const C = this._post, dt = this._dtLast || 0.016, Tc = CFG.tail;
      // 猫耳
      const asym = C.earAsym * .5;
      this._addPost('earLUp', clamp(C.earUp * (1 + asym), -1, 1)); this._addPost('earRUp', clamp(C.earUp * (1 - asym), -1, 1));
      this._addPost('earLFlat', clamp(-C.earFlat * (1 + asym) + C.earDroop * .8 + C.earL, -1, 1));
      this._addPost('earRFlat', clamp(-C.earFlat * (1 - asym) + C.earDroop * .8 + C.earR, -1, 1));
      this._addPost('earLBack', clamp(C.earBack + asym * .4, -1, 1)); this._addPost('earRBack', clamp(C.earBack - asym * .4, -1, 1));
      // 尾巴：按节延迟的波浪；开心快摇、难过垂着、惊讶炸毛卷起、生气尾巴尖甩
      const hz = clamp(Tc.baseHz + C.tailHz, 0.08, 3.2), puff = clamp(C.tailPuff, 0, 1);
      this.tl.ph += dt * hz * 6.283;
      const amp = clamp(Tc.baseAmp + C.tailAmp, 0.03, 0.9) * (1 - puff * .7), bias = C.tailCurl * .55 + puff * .8 - C.tailDroop * .7;
      for (let i = 0; i < Tc.segs; i++) {
        const f = i / (Tc.segs - 1), lash = C.tailLash * (f > .5 ? 1.2 : .3);
        const w = Math.sin(this.tl.ph - i * Tc.phase) * (amp * (0.35 + 0.65 * f) + lash * .5);
        this._addPost('tail' + i, clamp(bias * (0.5 + 0.5 * f) + w, -1, 1));
      }
    }
    _writePostGeneric() {  // 通用：耳朵 / 尾巴按校准量出的方向推
      const C = this._post, dt = this._dtLast || 0.016, Tc = CFG.tail, pr = this.prof;
      const pose = C.earUp - C.earDroop * .9 - C.earFlat * .75 - C.earBack * .3, asym = C.earAsym * .4;
      for (const e of pr.ears) {
        const p = this.P['ear:' + e.id]; if (!p) continue;
        const side = e.side === 'L' ? 1 : e.side === 'R' ? -1 : 0, tw = e.side === 'L' ? C.earL : e.side === 'R' ? C.earR : (C.earL + C.earR) / 2;
        const dir = e.up || 0;
        const v = dir ? dir * (pose + asym * side) * .8 + tw * dir : tw * .7;     // 方向量不出的只抖不摆
        this._addPostP(p, clamp(v, -1, 1));
      }
      const hz = clamp(Tc.baseHz + C.tailHz, 0.08, 3.2), puff = clamp(C.tailPuff, 0, 1);
      this.tl.ph += dt * hz * 6.283;
      const amp = clamp(Tc.baseAmp + C.tailAmp, 0.03, 0.9) * (1 - puff * .7), down = C.tailDroop * .7 - C.tailCurl * .55 - puff * .8;
      pr.tails.forEach((t, ti) => {
        const n = t.segs.length, ph = this.tl.ph + ti * 1.3;
        // Blue cat 的尾巴大半藏在身后，手调的幅度放到露在外面的尾巴上太大；×.45，再按量出来的扫幅拉齐（15 ≈ 半推时尾巴重心移动身高的 15%）
        const tg = .45 * clamp(15 / Math.max(.5, t.sweep || 15), .4, 2.2);
        t.segs.forEach((sg, i) => {
          const p = this.P['tail:' + sg.id]; if (!p) return;
          // 有的模型尾巴物理很灵，点头 / 蹦一下就甩成一圈：物理的结果先往静止拉一半，再加我们的
          const c0 = this.core.getParameterValueByIndex(p.i), d0 = this._neutral(p); this.core.setParameterValueByIndex(p.i, d0 + (c0 - d0) * (CFG.tail.physDamp));
          const f = n > 1 ? i / (n - 1) : 1, lash = C.tailLash * (f > .5 ? 1.2 : .3);
          const w = Math.sin(ph - i * Tc.phase * 9 / Math.max(3, n)) * (amp * (0.35 + 0.65 * f) + lash * .5);
          this._addPostP(p, clamp(((sg.down ? down * sg.down * (0.5 + 0.5 * f) : 0) + w) * tg, -1, 1));
        });
      });
    }
    _addPostP(p, n) {
      if (!n) return;
      const cur = this.core.getParameterValueByIndex(p.i);
      this.core.setParameterValueByIndex(p.i, clamp(cur + n * (n >= 0 ? p.max - p.def : p.def - p.min), p.min, p.max));
    }
    _log(type, extra) {
      this.events.push(Object.assign({ type, t: this.clock, at: this.getTime() }, extra || {}));
      if (this.events.length > 400) this.events.splice(0, 100);
    }

    // ---------------------------------------------------------------- 外部接口
    setState(s) {
      if (s === this.state) return;
      const prev = this.state; this.state = s; this.stateAt = this.clock; this._log('state', { s });
      if (prev === 'idle') this._endIdleMoments();
      if (s !== 'idle') this.lastUser = this.clock;
      if (s === 'thinking') {
        const side = Math.random() < .5 ? -1 : 1;
        if (Math.random() < CFG.gaze.thinkAwayProb) { this.gaze.tx = side * CFG.gaze.think.x; this.gaze.ty = CFG.gaze.think.y; this._maybeGazeBlink(1); }
        else { this.gaze.tx = side * rnd(.05, .15); this.gaze.ty = rnd(-.12, .02); }
        this.gaze.next = this.clock + rnd(1.2, 2.5);
        this.base = Object.assign(zeroDims(), { hesitant: .25, calm: .15 });
      } else if (s === 'listening') {
        this.gaze.tx = rnd(-.05, .05); this.gaze.ty = rnd(0, .06); this._maybeGazeBlink(.6);
        this.base = Object.assign(zeroDims(), { gentle: .38, curious: .2 });       // 专注地听：眼神柔和、身体略前倾；真人倾听时嘴角平时 .23（比说话时高）
        this.typing.keys = 0;
      } else {
        if (s === 'speaking' && prev === 'thinking') { this.gaze.tx = rnd(-.05, .05); this.gaze.ty = rnd(0, .06); this._maybeGazeBlink(.6); }
        this.base = zeroDims();
      }
    }
    // 直接给一个情绪（调试 / 没有逐句信息时）：label 可以是主程序的情绪标签
    setMood(label, weight = 1) {
      const d = zeroDims(); addDims(d, LABEL[label] || {}, clamp(0.55 + 0.3 * weight, 0.4, 1.15));
      for (const k of DIMS) d[k] = clamp(d[k], 0, 1);
      this.dimTarget = d; this.lastDims = d; this.plan = null; this._log('mood', { label });
    }
    // 主程序自己算出的情绪（任何语言都有）：没读出情绪的句子用它兜底；没在说话时直接作为余味
    hostMood(label) {
      label = String(label || '').toLowerCase();
      if (/^(neutral|calm|normal)$/.test(label) && !(this.mapExps || {})[label]) { this.hostLabel = null; this._log('hostMood', { label }); return; }   // 平静：清掉之前的兜底情绪；用户给平静绑了表情的照挂
      if (!LABEL[label] && !(this.mapExps || {})[label]) return;
      this.hostLabel = label; this.hostAt = this.clock; this._log('hostMood', { label });
      if (!LABEL[label]) { if (this.state === 'idle') this._linger(label); return; }   // 只有用户绑定的表情，没有对应成分：直接挂表情
      if (this.state === 'speaking' && this.plan && !DIMS.some(k => this.plan.dims[k] > .05)) {
        const d = zeroDims(); addDims(d, LABEL[label], .7); for (const k of DIMS) d[k] = clamp(d[k], 0, 1);
        this.plan.dims = d; this.lastDims = d;
      } else if (this.state !== 'speaking') {
        const d = zeroDims(); addDims(d, LABEL[label], .7); for (const k of DIMS) d[k] = clamp(d[k], 0, 1);
        this.lastDims = d; this.speechEnd = this.clock;      // 新情绪从现在开始淡，不按上次说完的时刻算
        for (const k of DIMS) this.mood[k] = Math.max(this.mood[k] || 0, d[k] * .6);
        if (this.state === 'idle') this._linger(label);       // 在想 / 在听的时候先不挂，等说完再挂
      }
    }
    // 被用户点了一下（没配触摸反应的普通单击）：先轻轻一愣、看向你，再按情况笑一下 / 害羞 / 歪头好奇；
    // 短时间里接连被点（不算连击的那种间隔）：第三下起有点嗔怪
    poke() {
      if (!this.enabled) return;
      const now = this.clock, real = (typeof performance !== 'undefined' ? performance.now() : Date.now()) / 1000;
      const P = this.pokes = (this.pokes || []).filter(t => real - t < 15);    // 按真实时间过期（页面藏起来时 clock 不走）
      P.push(real); this.lastUser = now;
      const side = Math.random() < .5 ? -1 : 1, g = this.gaze;
      this._startle();
      if (Math.random() < .5) this._blink();
      g.tx = rnd(-.03, .03); g.ty = rnd(0, .04); g.glanceUntil = now + 2.4;          // 看向你
      if (this.P.earL || this.P.earR || Object.keys(this.P).some(k => k.startsWith('ear:'))) { if (Math.random() < .7) this._earTwitch(); }
      let kind;
      if (P.length >= 3) {
        kind = 'pout';
        this._push({ kind: 'pokePout', a: .25, h: rnd(1.2, 1.8), r: .9, t0off: .3, ch: { browA: .35, browY: -.15, mouthForm: -.25, cheek: .4, headX: side * 6, headZ: side * 3, earBack: .5, tailLash: .6 } });
        this._push({ kind: 'peek', a: .12, h: .45, r: .2, t0off: 1.3, ch: { gazeX: -side * .4 } });
      } else {
        const r = Math.random(), mood = this.lastDims || {};
        kind = (mood.sad || 0) + (mood.weary || 0) > .5 ? 'soft' : r < .45 ? 'smile' : r < .8 ? 'shy' : 'curious';
        if (kind === 'smile') this._push({ kind: 'pokeSmile', a: .25, h: rnd(1, 1.8), r: .9, t0off: .3, ch: { eyeSmile: .45, mouthForm: .45, browY: .15, headZ: side * 4, earUp: .35, tailHz: .5 } });
        else if (kind === 'shy') this._push({ kind: 'pokeShy', a: .3, h: rnd(1.2, 2), r: 1, t0off: .3, ch: { eyeSmile: .3, mouthForm: .25, cheek: .6, headY: -2.5, gazeY: -.15, eyeOpen: -.1, earDroop: .25 } });
        else if (kind === 'curious') this._push({ kind: 'pokeCurious', a: .25, h: 1.2, r: .8, t0off: .3, ch: { browY: .35, eyeOpen: .12, headZ: side * 5, earUp: .5 } });
        else this._push({ kind: 'pokeSoft', a: .35, h: 1.4, r: 1, t0off: .3, ch: { eyeSmile: .2, mouthForm: .15, browA: .2, headZ: side * 2 } });   // 心情低落时：只是淡淡一笑
      }
      // 模型自带的符号 / 手势：按作者在情绪动作里的用法挑（被点一下不挥手），没有作者用法就只用单个符号
      const au = this.prof && this.prof.author, hold = rnd(1.2, 2), S = k => this.P['s_' + k];
      const pick = (g, keep) => { const L = ((au && au.groups[g]) || []).map(c => c.filter(k => S(k) && keep.includes(k))).filter(c => c.length); return L.length ? L[Math.floor(Math.random() * L.length)] : null; };   // 组合里不合适的那项（挥手、捂嘴）去掉，其余照用
      let combo = null;
      if (kind === 'smile' && Math.random() < .55) combo = pick('happy', ['squeeze', 'star', 'teeth', 'coverMouth', 'heartHands']) || (S('squeeze') && Math.random() < .5 ? ['squeeze'] : null);
      else if (kind === 'shy' && Math.random() < .6) combo = pick('shy', ['squeeze', 'coverMouth']) || (S('coverMouth') ? ['coverMouth'] : S('squeeze') ? ['squeeze'] : null);
      else if (kind === 'pout') { combo = pick('angry', ['pout', 'speechless', 'halfLid']); if (S('pout') && (!combo || (!combo.includes('pout') && Math.random() < .6))) combo = ['pout'].concat(combo && combo.includes('speechless') ? ['speechless'] : []); }
      if (combo) { this._popCombo(combo, null, hold, { surprise: 0, fear: 0 }); this.lastPokeCombo = combo.join('+'); }
      this._log('poke', { kind, n: P.length, combo: combo ? combo.join('+') : '' });
    }
    // 新的一个回合：上一回合的情绪标签不再兜底
    newTurn() { this.hostLabel = null; }
    speak(line) {
      this.line = line; this.sentIdx = -1; this.speechEnd = null; this.cues = []; this.plan = null;   // 没有文字的语音不重演上一条回复
      Object.assign(this.audio, { meanEnv: 0, nEnv: 0, f0s: [] });
      this.setState('speaking');
    }
    endSpeech() {
      this.speechEnd = this.clock; this.setState('idle'); this._log('end');
      if (this.hostLabel && this.clock - (this.hostAt || -99) < 90) this._linger(this.hostLabel);
      // 说完之后的那一下：问句 → 看着你等回答；闹别扭 → 扭开头再偷瞄回来；难过 → 眼神落下、呼一口气
      const P = this.plan, d = (P && P.dims) || zeroDims(), txt = P ? clean(P.s.text) : '';
      if (/[？?]\s*$/.test(txt)) {
        this._push({ kind: 'expect', a: .3, h: rnd(1.4, 2.4), r: .8, ch: { browY: .25, headZ: (Math.random() < .5 ? -1 : 1) * 3.5, headY: 1.5, earUp: .4 } });
        this.gaze.tx = rnd(-.04, .04); this.gaze.ty = rnd(0, .05); this.gaze.glanceUntil = this.clock + 1.8;
      } else if (d.sulk > .4) {
        const side = Math.random() < .5 ? -1 : 1;
        this._push({ kind: 'turnAway', a: .35, h: 1.4, r: .9, t0off: .2, ch: { headX: side * 9, headY: 2.5, gazeX: -side * .1 } });
        this._push({ kind: 'peek', a: .12, h: .45, r: .2, t0off: 1.2, ch: { gazeX: -side * .45 } });
      } else if (d.sad > .4 || d.weary > .4) {
        this._push({ kind: 'settle', a: .5, h: 1.2, r: 1, ch: { gazeY: -.25, bodyY: -1.2, headY: -2.5, breath: -.4 } });
      } else if (d.joy + d.amuse > .5) {
        this._push({ kind: 'afterglow', a: .3, h: 1.5, r: 1.2, ch: { eyeSmile: .25, mouthForm: .2, headZ: 2 } });
      } else if (Math.random() < .5) this._nod(rnd(1.5, 2.5));
    }
    userKey() {
      if (this.state === 'speaking' || this.state === 'thinking') return;
      if (this.state !== 'listening') this.setState('listening');
      this.lastUser = this.clock; this.typing.last = this.clock; this.typing.keys++; this.typing.armed = this.typing.keys >= 3;
      if (Math.random() < .06) this._earTwitch();
      if (Math.random() < CFG.listen.keyNod) this._nod(rnd(1.5, 2.5));
    }
    test(k, n, secs = 1.2) { this._test = { k, n, until: this.clock + secs }; }

    // ---------------------------------------------------------------- 语音特征（每帧）
    onAudio(f) {
      if (this.state !== 'speaking') return;
      // 用页面时钟：audio.currentTime 更新比帧粗，同一个值会连着几帧，导致漏峰
      const now = performance.now() / 1000, A = this.audio, F = CFG.flash, dtA = A.lastT < 0 ? 0.016 : Math.min(.1, Math.max(0, now - A.lastT));
      A.lastT = now;
      if (f.voiced) {
        A.nEnv++; A.meanEnv += (f.env - A.meanEnv) / Math.min(A.nEnv, 90);
        if (f.f0 > 0) { A.f0s.push(f.f0); if (A.f0s.length > 240) A.f0s.shift(); }
        A.voicedFor += dtA; A.silentFor = 0; A.paused = false;
      } else {
        A.silentFor += dtA;
        if (A.silentFor > 0.18 && !A.paused && A.voicedFor > 0.4) {
          A.voicedFor = 0; A.paused = true; this._log('pause');
          if (Math.random() < CFG.blink.pauseProb && this.clock - this.blink.last > CFG.blink.minGap) { this._blink(); this.stats.pauseBlinks++; }
          this._push({ kind: 'inhale', a: .18, h: .05, r: .35, ch: { bodyY: .35, breath: .4 } });   // 停顿里换一口气
        }
      }
      // 和帧率无关：包络先按时间平滑（τ 40ms），音节峰之间至少 0.14 秒（汉语约 5~6 字/秒）
      A.sm = (A.sm == null ? f.env : A.sm + (f.env - A.sm) * (1 - Math.exp(-dtA / .02)));
      A.pk = Math.max(A.pk || 0, f.env);                              // 原始包络的峰值，用来和均值比（平滑会压低峰）
      const [p2, p1sm] = A.prev, e = A.sm; A.prev = [p1sm, e];
      if (p1sm > p2 && p1sm >= e && A.nEnv > 10 && now - (A.lastPeak ?? -1) > .12) {   // 音节峰
        A.lastPeak = now; const p1 = A.pk; A.pk = 0;
        if (Math.random() < CFG.corner.prob) {                         // 嘴角随音节小动（细节）
          const dom = this._dominant(), sgn = (RECIPE[dom] || []).some(r => r[0] === 'mouthForm' && r[1] < 0) ? -1 : 1;
          this._push({ kind: 'corner', a: .07, h: .05, r: .13, ch: { mouthForm: sgn * CFG.corner.amp * rnd(.5, 1.1) } });
        }
        if (p1 > A.meanEnv * F.peakRatio) {                            // 重音
          const med = this._median(A.f0s), pitchUp = f.f0 > 0 && med > 0 && f.f0 > med * F.pitchRatio;
          if (Math.random() < CFG.lidTight.prob) this._push({ kind: 'lid', a: .06, h: .08, r: .18, ch: { eyeOpen: -CFG.lidTight.amp } });
          if (pitchUp) {
            this.stats.stress++; this._stressAt = this.clock;
            const pr = A.firstInSent ? F.firstProb : F.prob;
            if (this.clock - A.lastFlash > F.refractory && Math.random() < pr) { this._flash(1); this.stats.stressFlash++; A.firstInSent = false; }
            else if (Math.random() < CFG.nod.prob) this._nod();
            else if (Math.random() < CFG.head.stressBeat) this._headBeat();
          } else if (Math.random() < CFG.nod.prob * 0.5) this._nod();
          else if (Math.random() < CFG.head.stressBeat * 0.5) this._headBeat();
        }
      }
      if (Math.random() < F.randRate * dtA && this.clock - A.lastFlash > F.refractory) { this._flash(0.7); this.stats.randFlash++; this._log('randFlash'); }
      if (Math.random() < CFG.furrow.rate / 60 * dtA) this._furrow(rnd(.6, 1), 'rand');
    }
    _furrow(k, why) {      // 皱一下眉（想词 / 强调 / 专心）：压眉 + 眉头往里 + 眼皮微收；和挑眉错开
      const Fu = CFG.furrow, A = this.audio || {};
      if (this.clock - (this._lastFurrow || -99) < Fu.gap || this.clock - (A.lastFlash || -99) < 1) return;
      const pos = this.dim.joy + this.dim.amuse + this.dim.excite;
      if (pos > 1.2) return;                         // 真人开心聊天时也会皱（开心档压眉也有 .17），只是浅一些
      this._lastFurrow = this.clock; this.stats.furrow = (this.stats.furrow || 0) + 1;
      const a = Fu.amp * k * (1 - .4 * clamp(pos, 0, 1));
      this._push({ kind: 'furrow', a: Fu.a, h: Fu.h * rnd(.6, 1.6), r: Fu.r, ch: { browY: -a, browA: -a * .45, eyeOpen: -a * .15 } });
      this._log('furrow', { why });
    }
    _median(a) { if (!a.length) return 0; const s = a.slice().sort((x, y) => x - y); return s[s.length >> 1]; }

    // ---------------------------------------------------------------- 句子 → 计划（含义 + 时间）
    _startSentence(s) {
      // 句子本身读不出情绪时，才用主程序最近给的情绪标签（20 秒内）兜底；句子自己有情绪就不掺
      const host = this.hostLabel && this.clock - this.hostAt < 20 && !s.mood ? this.hostLabel : null;
      const run = { key: _descRun.key, n: _descRun.n };
      let P = analyze(s, null);                              // 先看句子自己有没有情绪（不带上一句的余味）
      if (!DIMS.some(k => P.dims[k] > .05)) {
        _descRun.key = run.key; _descRun.n = run.n;          // 第二次分析同一句：别让「同一标签连用」的计数多算一次
        P = host ? analyze(Object.assign({}, s, { mood: host, weight: .4 }), this.lastDims) : analyze(s, this.lastDims);
      }
      this.plan = Object.assign(P, { s, apexAt: timeAt(s, P.apexIdx) });
      this.lastDims = P.dims;
      this.audio.firstInSent = true;
      { const Fu = CFG.furrow, d = P.dims, txt = clean(s.text);
        const hes = P.ev.find(e => e.kind === 'hesitate');
        if (hes && Math.random() < Fu.hesProb) this._cue(timeAt(s, hes.i), () => this._furrow(rnd(.7, 1), 'hesitate'));
        else if (txt.length > 22 && Math.random() < Fu.longProb) this._cue(timeAt(s, 0) + .15, () => this._furrow(rnd(.5, .8), 'long'));
        else if ((d.worry + d.doubt + d.sad * .5 + d.anger * .5) > .5 && Math.random() < Fu.negProb) this._cue(timeAt(s, P.apexIdx), () => this._furrow(rnd(.7, 1), 'neg')); }
      const top = DIMS.filter(k => P.dims[k] > .05).sort((a, b) => P.dims[b] - P.dims[a]).slice(0, 4)
        .map(k => k + ':' + P.dims[k].toFixed(2));
      this._log('plan', { text: s.text, dims: top.join(' '), leak: P.leak, ev: P.ev.map(e => e.kind).join(',') });
      // ③ 时间层的动作
      for (const e of P.ev) {
        const at = timeAt(s, e.i);
        if (e.kind === 'laugh') this._planLaugh(s, e, P.dims);
        else if (e.kind === 'sigh') this._cue(at - 0.55, () => this._sigh());
        else if (e.kind === 'inhale') this._cue(at - 0.6, () => this._inhale());
        else if (e.kind === 'hesitate') this._cue(at, () => this._hesitate(e.i === 0 ? rnd(.6, 1) : rnd(.5, .9)));
        else if (e.kind === 'startle') this._cue(at - 0.05, () => this._startle());
        else if (e.kind === 'huff') this._cue(at - 0.05, () => this._huff());
        else if (e.kind === 'eyeroll') this._cue(at, () => this._eyeroll());
        else if (e.kind === 'emph') this._cue(at - 0.05, () => { this._flash(1.2); this._push({ kind: 'widen', a: .08, h: .2, r: .3, ch: { eyeOpen: .2 } }); });
      }
      // 漏情：句子后半段，0.3~0.45 秒
      if (P.leak && LEAK[P.leak]) {
        const at = s.start + (s.end - s.start) * rnd(.55, .85);
        this._cue(at, () => this._leak(P.leak));
      }
      // 问句句尾：歪头 + 挑眉
      if (/[？?]\s*$/.test(s.text)) this._cue(s.end - 0.35, () => this._tilt(Math.random() < .5 ? -1 : 1));
      this._headCues(s);
      this._symCues(s, P);
    }
    _cue(at, fn) { this.cues.push({ at, fn }); }
    _runCues() {
      const now = this.getTime();
      for (const c of this.cues) if (!c.done && now >= c.at) { c.done = true; try { c.fn(); } catch (_) {} }
      if (this.cues.length > 60) this.cues = this.cues.filter(c => !c.done);
    }

    // 「哈哈哈」：每个「哈」一下 —— 眼睛挤成 ^ ^、嘴张、头后仰、身体颠；笑完睁开带着笑意
    _planLaugh(s, e, dims) {
      const Lg = CFG.laugh, t0 = timeAt(s, e.i), t1 = timeAt(s, e.i + e.n);
      const n = e.n, syl = clamp((t1 - t0) / n, 0.12, 0.26);
      // 尴尬 / 逗弄 / 开心的笑不一样：真开心眼睛挤得最紧、头仰得最多；尴尬的笑眼睛不挤、眼神躲开
      const genuine = clamp(dims.joy + dims.amuse * .6 - dims.hesitant * .8 - dims.shy * .4 - dims.doubt * .6 - dims.weary * .6 - dims.tease * .3, 0.1, 1);   // 真笑眼睛才挤（Duchenne）
      const tease = dims.tease;
      this._cue(t0 - 0.06, () => {
        this.stats.laughs++; this._log('laugh', { n, genuine: +genuine.toFixed(2) });
        const dur = n * syl;
        this._push({ kind: 'laugh', a: .08, h: Math.max(0, dur - .05), r: .45,
          ch: { squeeze: Lg.squeeze * genuine, mouthOpen: .22 + .15 * genuine, headY: Lg.headBack * genuine, cheek: .2 * genuine,
            headZ: tease * 5, gazeY: -.25 * (1 - genuine) } });
        if (genuine < .45) { this.gaze.tx = rnd(.3, .5) * (Math.random() < .5 ? -1 : 1); this.gaze.ty = -.2; this.gaze.glanceUntil = this.clock + dur + .3;
          this._pop('sweat', .7, null, dur + .4); if (dims.shy > .4 || dims.hesitant > .4) this._pop('coverMouth', 1, null, dur); }   // 尴尬地笑：冒汗、捂嘴
        else if (genuine > .65) { this._pop('squeeze', 1, null, Math.max(.2, dur - .1), .06, .25); if (genuine > .85 && n >= 3) this._pop('teeth', 1, null, dur * .8); }   // 真笑：＞＜、露齿
      });
      for (let i = 0; i < n; i++) {
        this._cue(t0 + i * syl, () => this._push({ kind: 'bounce', a: syl * .35, h: 0, r: syl * .6,
          ch: { headY: -Lg.bounce * genuine * rnd(.7, 1.2), bodyY: Lg.bodyBounce * genuine * rnd(.7, 1.2), mouthOpen: .12 } }));
      }
    }
    _sigh() {      // 先吸气抬肩，再呼气：肩塌、头低、眼皮垂
      this._push({ kind: 'sighIn', a: .35, h: .1, r: .3, ch: { bodyY: 1.4, headY: 2, browY: .2, breath: .6, eyeOpen: .05 } });
      this._push({ kind: 'sighOut', a: .4, h: .5, r: .9, t0off: .45, ch: { bodyY: -1.8, headY: -5, eyeOpen: -.25, breath: -.5, browA: .3 } });
      this._log('sigh');
    }
    _inhale() {
      this._push({ kind: 'inhaleBig', a: .45, h: .15, r: .4, ch: { bodyY: 1.6, headY: 2, browY: .3, eyeOpen: .1, breath: .7 } });
      this._log('inhale');
    }
    _hesitate(dur) {   // 欲言又止：眼神往上 / 旁边飘，抿嘴，眉心一紧，歪一点头
      const side = Math.random() < .5 ? -1 : 1;
      this.gaze.tx = side * rnd(.35, .55); this.gaze.ty = rnd(.1, .3); this.gaze.glanceUntil = this.clock + dur;
      this._push({ kind: 'hesitate', a: .2, h: dur, r: .35, ch: { mouthForm: -.2, browA: .3, headZ: side * 3, browY: .1 } });
      if (this.dim.shy + this.dim.hesitant + this.dim.worry > .8) this._pop('sweat', .6, null, dur);
      this._log('hesitate');
    }
    _startle() { this._push({ kind: 'startle', a: .06, h: .14, r: .35, ch: { eyeOpen: .3, browY: .5, headY: 2, bodyY: .6 } }); this._log('startle'); }
    _eyeroll() {   // 翻白眼：眼珠往上一圈、眼皮半垂、头微微一偏
      const side = Math.random() < .5 ? -1 : 1, g = this.gaze;
      g.tx = side * .35; g.ty = .75; g.glanceUntil = this.clock + .55;
      this._push({ kind: 'eyeroll', a: .15, h: .35, r: .3, ch: { eyeOpen: -.2, headZ: side * 3, headY: 1.5, browY: .15 } });
      this._pop('speechless', .9, null, .9); this._pop('halfLid', .8, null, 1.2);
      this._log('eyeroll');
    }
    _huff() {      // 「哼」：扭头、下巴抬、眼睛偷偷瞟回来
      const side = Math.random() < .5 ? -1 : 1;
      this._push({ kind: 'huff', a: .18, h: 1.1, r: .7, ch: { headX: side * 10, headY: 4, gazeX: -side * .35, cheek: .35, eyeOpen: -.15 } });
      this._log('huff');
    }
    _earTwitch() {     // 单只耳朵抖一下（偶尔连抖两下）
      const side = Math.random() < .5 ? 'earL' : 'earR', a = (Math.random() < .5 ? -1 : 1) * rnd(.5, .9);
      this._push({ kind: 'twitch', a: .045, h: .03, r: .12, ch: { [side]: a } });
      if (Math.random() < .3) this._push({ kind: 'twitch', a: .045, h: .03, r: .12, t0off: .2, ch: { [side]: a * .8 } });
      this._log('earTwitch');
    }
    _hops(level) {     // 开心到高点：蹦两三下，头和耳朵靠物理跟着颠
      const H = CFG.hop, n = Math.round(rnd(H.n[0], H.n[1] + .49)), gap = 1 / H.hz;
      for (let i = 0; i < n; i++) this._push({ kind: 'hop', a: gap * .35, h: 0, r: gap * .55, t0off: i * gap,
        ch: { bodyY: H.amp * level * (i === 0 ? 1 : .8), headY: -1.2 * level, bodyZ: (i % 2 ? 1 : -1) * .8 * level } });
      this.hop.last = this.clock; this._log('hop', { n });
    }
    _leak(what) {  // 被压住的情绪漏出来：总长 0.3~0.45 秒，起势 < 0.26 秒（Yan 2013）
      const d = rnd(.3, .45);
      this._push({ kind: 'leak', a: d * .3, h: d * .25, r: d * .45, ch: LEAK[what] });
      this.stats.leaks++; this._log('leak', { what });
    }

    // ---------------------------------------------------------------- 瞬时动作
    _push(p) { p.t0 = this.clock + (p.t0off || 0); this.pulses.push(p); }
    _flash(scale) {
      const g = this._dominant(), F = CFG.flash;
      if (PRESS_BROW[g]) { this._push({ kind: 'press', a: .1, h: .2, r: .3, ch: { browY: -.28 * PRESS_BROW[g] * scale } }); this._log('press'); }
      else {
        const amp = F.amp * (FLASH_GAIN[g] == null ? 1 : FLASH_GAIN[g]) * scale;
        this._push({ kind: 'flash', a: F.a, h: F.h + Math.random() * F.hj, r: F.r, ch: { browY: amp, browAsym: rnd(-.15, .15), eyeOpen: amp * .15 } });
        this._log('flash', { amp: +amp.toFixed(2) });
      }
      this.audio.lastFlash = this.clock;
    }
    _nod(amp) {
      const N = CFG.nod;
      if (this.clock - this.audio.lastNod < N.refractory) return;
      this._push({ kind: 'nod', a: N.a, h: .02, r: N.r, ch: { headY: -(amp || N.amp) * rnd(.7, 1.1) } });
      this.audio.lastNod = this.clock; this.stats.nods++; this._log('nod');
    }
    _tilt(dir) { this._push({ kind: 'tilt', a: .25, h: .5, r: .6, ch: { headZ: dir * rnd(4, 6), browY: .3 } }); this._log('tilt'); }
    _blink(isDouble) {
      this.blink.t0 = this.clock; this.blink.last = this.clock; this.stats.blinks++;
      this.blink.double = !isDouble && Math.random() < CFG.blink.doubleProb; this._log('blink');
    }
    _maybeGazeBlink(p) { if (Math.random() < CFG.blink.gazeProb * p && this.clock - this.blink.last > CFG.blink.minGap) this._blink(); }
    _headBeat() {
      const H = this.hm, B = CFG.head.beat, sgn = Math.random() < .5 ? -1 : 1;
      const back = { x: H.tx, y: H.ty, at: this.clock + rnd(B.back[0], B.back[1]) };
      if (Math.random() > B.yawProb) { H.ty -= B.pitch * rnd(.6, 1.2); H.back = back; }      // 重音上点一下再回来
      else { H.tx += sgn * B.yaw * rnd(.6, 1.2); }          // 偶尔往一边带，不弹回（弹回就是半个摇头）
      this._log('beat');
    }
    _headCues(s) {
      const Cf = CFG.head, P = this.plan, d = (P && P.dims) || zeroDims(), text = clean(s.text);
      // 摇头：按意思和场合
      const sh = planShake(text, d, P && P.ev);
      if (sh && this.clock - (this._lastShake || -99) > Cf.shakeGap) {
        this._lastShake = this.clock + 1;
        this._cue(timeAt(s, sh.i) - .08, () => {
          if (this.state !== 'speaking') return;
          const dur = sh.cyc / sh.hz;
          this._push({ kind: 'shake', osc: sh.hz * rnd(.92, 1.08), a: .06, h: Math.max(.05, dur - .2), r: .2, ch: { headX: sh.amp * rnd(.85, 1.1) } });
          if (Object.keys(sh.ch).length) this._push({ kind: 'shakeFace', a: .1, h: dur, r: .35, ch: sh.ch });
          if (sh.name === 'shyDeny') this._pop('squeeze', 1, null, dur, .06, .3);
          if (sh.name === 'exasperate') this._pop('speechless', .9, null, dur + .5);
          this._lastShake = this.clock; this._log('shake', { style: sh.name, word: sh.word });
        });
      }
      const calm = Math.max(d.sad, d.weary) < .45;
      // 「全部 / 一直 / 每次」：头往一边带过去一下（单向，不来回）
      const one = (rx, fn, prob) => { rx.lastIndex = 0; const m = rx.exec(text); if (m && Math.random() < prob) this._cue(timeAt(s, m.index) - .08, fn); };
      if (!sh && calm) one(Cf.inc, () => { this._push({ kind: 'sweep', a: .35, h: .3, r: .6, ch: { headX: (Math.random() < .5 ? -1 : 1) * rnd(2.5, 4) } }); this._log('sweep'); }, 0.35);
      // 「可能 / 也许 / 不知道」：歪头 + 眉一挑，不摇
      if (!sh) one(Cf.unc, () => { this._tilt(Math.random() < .5 ? -1 : 1); this._push({ kind: 'unsure', a: .2, h: .5, r: .4, ch: { mouthForm: -.15, browA: .2 } }); this._log('unsure'); }, 0.6);
    }
    // ---------------------------------------------------------------- ⑥ 符号层
    _pop(name, amp, at, hold, a, r) {    // 符号冒一下：at 是语音时间；a / r 不给就用这个符号的 on / off
      if (name === 'wave') name = this.P.s_waveR && (!this.P.s_waveL || Math.random() < .6) ? 'waveR' : 'waveL';
      if (name === 'tear' && !this.P.s_tear && this.P.s_tearful) name = 'tearful';
      const D = CFG.sym.def[name]; if (!D || !CFG.accent.enabled || !this.P['s_' + name]) return;
      const go = () => { this.symPop.push({ name, amp: clamp(amp, 0, 1), t0: this.clock, a: a != null ? a : D.on * 1.5, h: hold, r: r != null ? r : D.off }); this._log('sym', { name, amp: +amp.toFixed(2) }); };
      if (at == null) go(); else this._cue(at, go);
    }
    // 离开空闲：还在演的待机小表情（半睁眼、捂嘴……）从现在开始收，不叠到对话上
    _endIdleMoments() {
      const now = this.clock;
      for (const L of [this.symPop, this.pulses]) for (const p of L) if (p.idle) { const age = now - p.t0; if (age < p.a + p.h) { p.h = Math.max(0, age - p.a); if (age < p.a) { p.a = Math.max(.01, age); p.h = 0; } } }
      this._idleMomentAt = null;
    }
    _valence(d) {
      d = d || this.dim;
      return (d.joy + d.excite + d.amuse * .7 + d.affection * .7 + d.curious * .4) - (d.fear + d.anger + d.sad + d.sulk * .7 + d.worry * .7 + d.weary * .5);
    }
    _symCues(s, P) {   // 一句话里：关键词处冒对应符号；高点处按成分冒；惊讶按好坏分开
      const d = P.dims, text = clean(s.text), Sy = CFG.sym;
      let used = 0;
      for (const [rx, name, amp, dur, need] of Sy.words) {
        rx.lastIndex = 0; const m = rx.exec(text); if (!m) continue;
        const lvl = Math.max(...need.map(k => d[k] || 0));
        if (lvl < .35) continue;
        this._pop(name, amp * clamp(.55 + .5 * lvl, .5, 1), timeAt(s, m.index) - .08, dur * (.7 + .4 * lvl));
        if (++used >= 2) break;            // 一句最多两个，多了就闹
      }
      const apex = P.apexAt != null ? P.apexAt : timeAt(s, P.apexIdx);
      // 高点：没有关键词也按成分冒（只在够深时）
      if (!used) {
        if (d.affection > .75 && d.affection >= d.shy) this._pop('heart', (d.affection - .5) * 2, apex, 1.2);
        else if (d.excite > .7 || (d.surprise > .6 && this._valence(d) > .3)) this._pop('star', .5 + .4 * Math.max(d.excite, d.surprise), apex, .9);
        else if (d.doubt > .55 && d.surprise > .45) this._pop('swirl', .7, apex, 1.0);
        else if (d.fear > .6 || (d.worry > .7 && d.weary > .4)) this._pop('gloom', .25 + .3 * Math.max(d.fear, d.worry), apex, .8);
      }
      if (d.anger > .7) this._pop('teeth', 1, apex, .7);          // 吼出来的那一下
      this._bigExprCue(d, apex, s);
      // 惊讶 / 一惊：开心的惊讶冒星星，害怕的惊讶脸上发黑、尾巴炸毛
      for (const e of P.ev) if (e.kind === 'startle') {
        const v = this._valence(d), at = timeAt(s, e.i);
        if (v > .3) this._pop('star', .7, at + .05, .6);
        else if (v < -.3) { this._pop('gloom', .5, at + .05, .5, .08, .9); this._pop('panic', 1, at, .7); this._pop('sweat', .8, at + .1, 1.2); this._cue(at, () => this._push({ kind: 'puff', a: .06, h: .5, r: .8, ch: { tailPuff: .8, earBack: .5 } })); }
        else this._cue(at, () => this._push({ kind: 'puff', a: .06, h: .3, r: .6, ch: { tailPuff: .5, earUp: .6 } }));
      }
      // 逗人的句子：句尾吐一下舌头
      if (d.tease > .55 && d.sad < .3 && /(啦|呀|笨蛋|嘛|略)[。！!~～]?\s*$/.test(text) && Math.random() < .6)
        this._cue(s.end - .2, () => { this._pop('tongue', 1, null, .5); this._push({ kind: 'bleh', a: .1, h: .45, r: .2, ch: { mouthOpen: .3, headZ: 4, eyeOpen: -.25 } }); });
      // 生气：重音上怒筋跳一下（漫画里那种一鼓一鼓）
      this._veinThrob = d.anger > .4 || d.sulk > .5;
    }
    _symTick(t, dt, C, lid, sq) {
      const Sy = CFG.sym, D = Sy.def, d = this.dim, M = this.mood;
      // 情绪记忆
      for (const k of DIMS) M[k] = approach(M[k], d[k], d[k] > M[k] ? Sy.mood.up : Sy.mood.down, dt);
      const g = (x, a, b) => smooth01((x - a) / (b - a));
      const tgt = {};
      Object.keys(D).forEach(k => { tgt[k] = 0; });
      // 按程度的常驻部分（只到中等，满格留给关键词 / 高点）
      tgt.tear = Math.max(.6 * g(Math.max(d.sad, M.sad * 1.15), .45, 1), .3 * g(d.fear, .6, 1), .25 * g(d.weary, .75, 1));
      tgt.anger = Math.max(.75 * g(d.anger, .35, 1), .45 * g(d.sulk, .55, 1));
      tgt.gloom = Math.max(.25 * g(d.fear, .75, 1), .2 * g(Math.max(d.weary, M.weary), .8, 1));   // 常驻只给一点阴影；整片发黑只在一惊 / 关键词时闪一下
      tgt.flower = .75 * g(Math.max(Math.min(d.gentle, .6) + d.joy * .5 + d.affection * .4, M.gentle * .9), .55, 1.1);
      tgt.fog = .4 * g(Math.max(d.weary, M.weary) * (d.sad > .3 ? 1.1 : .8), .6, 1);
      tgt.star = .35 * g(d.excite, .75, 1);
      // 有泪眼图层的模型：难过的前半段用泪眼，真哭才用流泪
      if (this.P.s_tearful) { tgt.tearful = Math.min(1, tgt.tear * 1.6); tgt.tear = this.P.s_tear ? Math.max(0, tgt.tear - .45) * 1.8 : 0; }
      tgt.sweat = Math.max(.6 * g(d.worry, .5, 1), .5 * g(d.hesitant * (d.shy > .3 ? 1.3 : 1), .5, 1), .5 * g(d.fear, .55, 1));
      tgt.halfLid = Math.max(.7 * g(d.doubt, .6, 1) * (d.surprise > .4 ? .3 : 1), .6 * g(d.weary, .7, 1), .8 * g(d.sleepy, .5, 1), .5 * g(d.sulk, .6, 1));
      tgt.pout = this.state === 'speaking' && this.audio.voicedFor > 0 ? 0 : .9 * g(Math.max(d.sulk, d.anger * .6), .4, .9);   // 嘟嘴只在不出声时
      tgt.sleep = this.state === 'idle' ? g(d.sleepy, .75, 1) : 0;
      tgt.doll = g(Math.max(M.sad, M.fear * 1.1), .62, .8);      // 抱娃娃要难过 / 害怕持续一阵（情绪记忆），一句话不会
      if (d.shy > .85 && d.affection < .5) tgt.doll = Math.max(tgt.doll, .6);      // 太害羞：抱着娃娃挡一下
      // 想了好一会儿还没开口：头顶冒「……」
      if (this.state === 'thinking' && this.P.s_ellipsis && t - (this.stateAt != null ? this.stateAt : t) > Sy.think.ellipsisAfter) tgt.ellipsis = 1;
      // 空闲时偶尔做作者的待机小表情（捂嘴偷笑、半睁眼、无语……），有人说话就停
      const au = this.prof && this.prof.author, AU = Sy.author;
      if (au && this.state === 'idle' && !this.idleProp) {
        if (this._idleMomentAt == null) this._idleMomentAt = t + rnd(...AU.idleEvery);
        if (t > this._idleMomentAt) {
          this._idleMomentAt = t + rnd(...AU.idleEvery);
          const g = (au.groups.idle || []).some(c => c.length) ? 'idle' : 'neutral', combo = t - this.lastUser > 8 && this._authorCombo(au.groups, g);
          if (combo) {
            const hold = rnd(...AU.idleHold), flat = combo.includes('speechless') || combo.includes('halfLid');
            this._coverPose = 1;
            const n0 = this.symPop.length;
            for (const k of combo) this._pop(k, 1, null, hold);
            for (let i = n0; i < this.symPop.length; i++) this.symPop[i].idle = true;       // 待机来的：有人说话就收
            this._push({ kind: 'idleMoment', idle: true, a: .5, h: hold, r: .8, ch: flat ? { mouthForm: -.1, headZ: 2 } : { mouthForm: .3, eyeSmile: .25, headZ: 2.5 } });
            this._log('authorIdle', { combo: combo.join('+') });
          }
        }
      } else if (this.state !== 'idle') this._idleMomentAt = null;
      // 冒一下的部分
      this.symPop = this.symPop.filter(p => {
        const age = t - p.t0, v = pulse(age, p.a, p.h, p.r) * p.amp;
        if (v > tgt[p.name]) tgt[p.name] = v;
        return age < p.a + p.h + p.r;
      });
      if (this.state === 'speaking' && this.audio.voicedFor > 0) tgt.pout = 0;     // 冒出来的（点击、作者组合）也一样：出声时不嘟嘴
      // 生气时说到重音：怒筋鼓一下
      if (this._veinThrob && this.state === 'speaking' && this._stressAt && t - this._stressAt < .25) tgt.anger = Math.min(1, tgt.anger + .3);
      // 很久没人理：拿游戏机 / 鱼干；有人说话、打字、开口就收
      if (this.state === 'idle' && !this.idleProp && t - this.lastUser > (this._idleWait || (this._idleWait = rnd(...Sy.idle.after))) && this._valence() > -.3) {
        const have = ['game', 'snack'].filter(k => this.P['s_' + k]);
        if (have.length) { this.idleProp = { name: pick(have), until: t + rnd(...Sy.idle.hold) }; this._log('idleProp', { name: this.idleProp.name }); } else this.lastUser = t;
      }
      if (this.idleProp) {
        if (this.state !== 'idle' || t > this.idleProp.until) { this.idleProp = null; this.lastUser = t; this._idleWait = rnd(...Sy.idle.after); }
        else tgt[this.idleProp.name] = 1;
      }
      if (!CFG.accent.enabled) Object.keys(tgt).forEach(k => { tgt[k] = 0; });
      // 同组只亮一个：最强的那个上，其余快速退
      const win = {};
      for (const k in D) { const gr = D[k].group; if (!win[gr] || tgt[k] > tgt[win[gr]]) win[gr] = k; }
      if (win.hand && tgt[win.hand] > .3) win.handR = win.handL = '';      // 双手的手势（比心、抱娃娃……）在的时候不单独挥手
      for (const k in D) {
        const Dk = D[k], want = win[Dk.group] === k ? Math.min(tgt[k], Dk.cap || 1) : 0;
        const tau = want > this.sym[k] ? Dk.on : (win[Dk.group] === k ? Dk.off : .2);
        this.sym[k] = approach(this.sym[k], want, tau, dt);
      }
      // 写参数：眼睛上的符号被眼皮盖住（眨眼 / 笑成 ^ ^ 时看不到）
      const eyeVis = clamp(lid, 0, 1) * (1 - clamp(sq * 1.4, 0, 1));
      const out = this._symOut || (this._symOut = {});
      for (const k in D) {
        let v = this.sym[k];
        if (D[k].group === 'eye' || k === 'squeeze') v *= (D[k].group === 'eye' ? eyeVis : 1);
        const sp = this.prof && this.prof.sym[k];
        if (D[k].gate || (sp && sp.fade === false)) v = v > (D[k].gate || .5) ? 1 : 0;      // 开关型图层：过门槛才切
        if (k === 'snack' && v > 0) this._mouthBias = 0;       // 叼着东西不说话
        out[k] = v;
      }
      // 脸红：慢慢涌上来、慢慢退
      this.flush = approach(this.flush, clamp(C.cheek, 0, 1), C.cheek > this.flush ? Sy.flush.on : Sy.flush.off, dt);
      // 作者让这张模型平时就带一点脸红（情绪动作里一直开着）：按作者的量留一个底
      let base = 0;
      if (au && au.cheek && this.P.cheek) {
        const sp = this.prof.sym && this.prof.sym.blush, on = sp && sp.on != null ? sp.on : this.P.cheek.max, raw = au.cheek.idle != null ? au.cheek.idle : au.cheek.neutral;
        if (raw != null && on) base = clamp(raw / on, 0, 1) * AU.cheekBase;
      }
      out.__cheek = Math.max(this.flush, clamp(C.cheek, 0, 1) * .5, base);
      // 配套动画：符号 / 手势开着时让它动起来
      const A = Sy.anim; this._animOut.length = 0;
      for (const a of this.anims) {
        const v = out[a.for] || 0;
        if (v < .05) { a.t0 = null; continue; }
        if (a.t0 == null) a.t0 = t;
        const age = t - a.t0, span = a.max - a.min; let val;
        if (a.mode === 'spin') val = a.min + (age * A.spin) % span;
        else if (a.mode === 'osc') val = Math.sin(2 * Math.PI * A.osc * age + a.ph * 6.283) * Math.min(a.max, -a.min) * .9;
        else if (a.mode === 'pose') val = (this._coverPose > 0 ? a.max : a.min) * clamp(v, 0, 1);
        else if (a.mode === 'drip') {        // 汗滴：滑到脸颊 → 停一下 → 滑落 → 再来一滴
          const [d1, h, d2, gap] = A.drip, ph = age % (d1 + h + d2 + gap), mid = a.min + span * .5;
          val = ph < d1 ? a.min + (mid - a.min) * smooth01(ph / d1) : ph < d1 + h ? mid : ph < d1 + h + d2 ? mid + (a.max - mid) * smooth01((ph - d1 - h) / d2) : a.min;
        } else val = span <= 2 ? a.min + span * Math.min(1, age / .3) : a.min + span * Math.min(1, (age / A.seq) % 1.15);   // 省略号一个个冒出来
        this._animOut.push([a, val]);
      }
    }
    _accent(key, dur, word) {
      const defs = (this.model.internalModel.settings && this.model.internalModel.settings.expressions) || [];
      const d = defs.find(e => (e.Name || e.name || '').includes(key) || (e.File || e.file || '').includes(key));
      if (!d) return;
      try {
        this.model.expression(d.Name || d.name);
        this._log('accent', { key, word }); this._bigLast = this.clock;
        clearTimeout(this._accentTimer);
        this._accentTimer = setTimeout(() => { try { this.model.internalModel.motionManager.expressionManager.resetExpression(); } catch (_) {} }, (dur || 2) * 1000);
      } catch (_) {}
    }
    _dominant() {
      let best = 'neutral', bw = 0.12;
      for (const k of DIMS) if (this.dim[k] > bw) { best = k; bw = this.dim[k]; }
      return best;
    }

    // ---------------------------------------------------------------- 每帧
    _tick() {
      const now = performance.now(), dt = clamp((now - this._lastNow) / 1000, 0, 0.1);
      this._lastNow = now; this.clock += dt;
      if (!this.enabled) return;
      const t = this.clock;

      // 句子时间轴
      if (this.line && this.state === 'speaking') {
        const at = this.getTime() + CFG.lead, S = this.line.sentences || [];
        let k = -1; for (let i = 0; i < S.length; i++) if (at >= S[i].start) k = i;
        if (k !== this.sentIdx && k >= 0) { this.sentIdx = k; this._startSentence(S[k]); }
        this._runCues();
      }
      // ③ 成分目标：高点前 0.7，高点 1，之后退到 0.72（余味）
      if (this.plan && this.state === 'speaking') {
        const P = this.plan, now2 = this.getTime(), since = now2 - P.apexAt;
        const env = since < 0 ? 0.7 : since < .5 ? 1 : 0.72 + 0.28 * Math.exp(-(since - .5) / 1.3);
        for (const k of DIMS) this.dimTarget[k] = P.dims[k] * env;
      } else if (this.speechEnd != null) {
        const A = CFG.after, since = t - this.speechEnd, src = this.lastDims || zeroDims();
        let f = since < A.hold ? 0.72 : A.fadeTo + (0.72 - A.fadeTo) * Math.exp(-(since - A.hold) / A.fadeTau);
        if (since > A.clear) f *= Math.exp(-(since - A.clear) / 5);
        for (const k of DIMS) this.dimTarget[k] = src[k] * f;
      }
      for (const k of DIMS) {
        // 余韵：说完以后，前面一段对话的情绪记忆还压在底下（难过过后安静时也带点低落，二三十秒才散）
        const resid = this.state === 'speaking' ? 0 : (this.mood[k] || 0) * .35;
        const tgt = Math.max(this.dimTarget[k], this.base[k] || 0, resid), cur = this.dim[k], [on, off] = TIMING[k];
        this.dim[k] = approach(cur, tgt, tgt > cur ? on : off, dt);
      }
      // ② 招募：成分深浅 → 各部位
      const tgtCh = {}; CH.forEach(c => { tgtCh[c] = 0; });
      // 主情绪定基调，次要情绪按比例减弱，只添味道（否则眯眼的怀疑和睁大的好奇会互相抵消）
      let xmax = 0.01; for (const k of DIMS) xmax = Math.max(xmax, this.dim[k]);
      for (const k of DIMS) {
        const x = this.dim[k]; if (x < 0.01) continue;
        const sal = Math.pow(x / xmax, 1.3);
        for (const [c, amt, thr] of RECIPE[k]) tgtCh[c] += amt * sal * degCurve((x - thr) / Math.max(0.3, 1 - thr));   // 程度曲线照真人（Seamless：轻度就有八成的形）
      }
      CH.forEach(c => { this.ch[c] = approach(this.ch[c], tgtCh[c], 0.09, dt); });

      this._gazeLife(t, dt);
      this._headLife(t, dt);
      this._bodyLife(t, dt);
      this._listenLife(t);

      // 瞬时动作
      const add = {}; CH.forEach(c => { add[c] = 0; });
      this.pulses = this.pulses.filter(p => {
        const age = t - p.t0, v = pulse(age, p.a, p.h, p.r);
        if (v > 0) for (const c in p.ch) add[c] += p.ch[c] * v * (p.osc ? Math.sin(age * p.osc * 6.283) : 1);
        return age < p.a + p.h + p.r;
      });
      const C = {}; CH.forEach(c => { C[c] = this.ch[c] + add[c]; });
      // 专心的底色：说话 / 听 / 想的时候眉头轻轻压着一点（真人压眉平时 .17~.21）；开心时没有
      { const Fb = CFG.furrow.base, pos = clamp(this.dim.joy + this.dim.amuse + this.dim.excite + this.dim.affection, 0, 1);
        const b = (this.state === 'speaking' ? Fb.speak : this.state === 'listening' ? Fb.listen : this.state === 'thinking' ? Fb.think : 0) * (1 - .5 * pos);
        this._conc = approach(this._conc || 0, b, .8, dt); C.browY -= this._conc; C.browA -= this._conc * .4; }
      this._post = C; this._dtLast = dt;
      // 身体：开心 / 调皮左右摇；开心到高点蹦一蹦
      if (C.sway > 0.05) { const sw = Math.sin(t * CFG.sway.hz * 6.283); C.bodyZ += sw * CFG.sway.amp * C.sway; C.headZ -= sw * .8 * C.sway; C.bodyX += sw * .6 * C.sway; }
      if (C.hop > 0.45 && t - this.hop.last > CFG.hop.refractory && this.state !== 'thinking') this._hops(clamp(C.hop, .5, 1.2));
      // 耳朵偶尔抖
      if (t >= this.ear.next) { this._earTwitch(); const r = CFG.ear.twitchEvery[this.state] || CFG.ear.twitchEvery.idle; this.ear.next = t + rnd(r[0], r[1]); }

      // 眨眼（频率随情绪）
      const B = CFG.blink;
      if (t >= this.blink.next) {
        this._blink();
        const r = B[this.state] || B.idle, mul = clamp(1 + C.blinkMul, 0.35, 2.2);
        const lo = r[0] * .5, m = (r[0] + r[1]) / 2 * 1.3;   // ×1.3：截掉长尾后均值会变短，补回来   // 真人眨眼间隔是长尾（近似指数），均值不变
        this.blink.next = t + (Math.random() < B.burstProb ? rnd(B.burst[0], B.burst[1]) : Math.min(r[1] * 2.2, lo - Math.log(1 - Math.random()) * (m - lo)) / mul);   // 眨眼成串，间隔不均匀（真人 CV≈1）
      }
      let lid = 1; const bAge = t - this.blink.t0;
      if (bAge >= 0 && bAge < B.close + B.closed + B.open) lid = bAge < B.close ? 1 - bAge / B.close : bAge < B.close + B.closed ? 0 : (bAge - B.close - B.closed) / B.open;
      else if (this.blink.double && bAge >= B.close + B.closed + B.open + 0.05) { this.blink.double = false; this._blink(true); }

      // 视线
      const Gz = CFG.gaze, g = this.gaze;
      g.x = approach(g.x, g.tx + C.gazeX, Gz.tau, dt); g.y = approach(g.y, g.ty + C.gazeY, Gz.tau, dt);
      g.hx = approach(g.hx, g.x, Gz.headTau, dt); g.hy = approach(g.hy, g.y, Gz.headTau, dt);

      // ---------------- 写参数
      const N = CFG.noise;
      const bn = this.nz.b(t) * N.brow, asym = C.browAsym;
      const bg = (this.prof && this.prof.gains.brow) || 1, mg = (this.prof && this.prof.gains.mouth) || 1;   // 眉被刘海挡得多的模型推大一点
      this._setN('browLY', (C.browY + bn + asym) * bg); this._setN('browRY', (C.browY + bn - asym * 0.5) * bg);
      this._setN('browLA', C.browA * bg); this._setN('browRA', C.browA * bg);
      this._setN('browLF', C.browF * bg); this._setN('browRF', C.browF * bg);
      // 眼睛：笑眼只在两种状态好看 —— 睁开带笑意，或挤成 ^ ^；中间那段（像困了）只能快速经过
      let open = 1 + C.eyeOpen + this.nz.lid(t) * N.lid, smile = clamp(C.eyeSmile, 0, 1);
      const sq = clamp(C.squeeze, 0, 1);
      if (smile > 0.35 && sq < 0.5) open = Math.max(open, 0.6 + 0.15 * (1 - smile));
      open = open * (1 - sq) ; smile = Math.max(smile, sq);
      open = clamp(open, 0, 1.45) * lid;
      const sa = this.nz.asym(t) * 0.06;            // 左右眼笑意不完全一样
      // 在「闭眼端」和默认（睁眼）之间插值：大多数模型闭眼是最小值，也有反过来（默认 0、闭眼 1）的
      ['eyeLOpen', 'eyeROpen'].forEach(k => { const p = this.P[k]; if (!p) return; const shut = (p.def - p.min) >= (p.max - p.def) ? p.min : p.max; this.core.setParameterValueByIndex(p.i, clamp(shut + (p.def - shut) * open, p.min, p.max)); });
      this._set01('eyeLSmile', smile * (1 + sa)); this._set01('eyeRSmile', smile * (1 - sa));
      const mfv = (C.mouthForm + this.nz.m(t) * N.mouth) * mg;
      this._setN('mouthForm', mfv);
      if (this.P.mouthUp && this.P.mouthDown) { this._set01('mouthUp', Math.max(0, mfv)); this._set01('mouthDown', Math.max(0, -mfv)); }   // 嘴角上扬 / 下垂分成两个参数的模型
      this._mouthBias = clamp(C.mouthOpen, 0, 0.6);
      if (this.opts.pointerFollow && this.opts.pointerFollow()) {     // 宿主开了鼠标跟随：眼珠让给它，只叠一点我们的视线
        // 刚切过来：我们之前直接写的眼珠值已经被运行库存成了底值，先放回默认，不然鼠标跟随会一直叠在偏的那一侧
        if (!this._ptrFollow) { this._ptrFollow = true; this._setN('eyeBallX', 0); this._setN('eyeBallY', 0); }
        for (const [k, v] of [['eyeBallX', g.x], ['eyeBallY', g.y]]) { const p = this.P[k]; if (p) this._addDeg(k, v * .3 * (p.max - p.min) / 2); }   // 记下加的量，下一帧先减回去，不会越叠越多
      } else { this._ptrFollow = false; this._setN('eyeBallX', g.x); this._setN('eyeBallY', g.y); }
      this._symTick(t, dt, C, lid, sq);
      const H = this.hm, en = clamp(1 + C.energy, 0.35, 1.8);
      const yd = this.nz.yd(t) * (this.state === 'speaking' ? CFG.drift.yaw.talk : CFG.drift.yaw.quiet);
      this._addDeg('angleX', C.headX + g.hx * Gz.headFollowX + H.x * en + yd + this.nz.hx(t) * N.head);
      this._addDeg('angleY', C.headY + g.hy * Gz.headFollowY + H.y * en + this.nz.hy(t) * N.head * .7);
      this._addDeg('angleZ', C.headZ + H.z * en + this.nz.hz(t) * N.head * .8);
      const Bm = this.bm;
      this._addDeg('bodyX', C.bodyX + Bm.x + g.hx * 2 + H.x * en * 0.22);
      // 呼吸：快慢深浅随情绪；吸气时肩膀微抬
      const Br = CFG.breath, rate = Br.rate * clamp(1 + C.breath * 1.5, 0.6, 1.9);
      this.br.ph += dt * rate * 6.283;
      const bth = 0.5 + 0.5 * Math.sin(this.br.ph);
      this._set01('breath', clamp(bth * Br.depth * clamp(1 + C.breath, .6, 1.6) + Math.max(0, C.breath) * 0.3, 0, 1));
      this._addDeg('bodyY', C.bodyY + (bth - .5) * 0.5);
      this._addDeg('bodyZ', C.bodyZ + Bm.z);

      const T = this._test;
      if (T && t < T.until) {
        if (T.k.startsWith('angle') || T.k.startsWith('body')) this._addDeg(T.k, T.n * 15);
        else if (T.k === 'cheek' || T.k.endsWith('Smile')) this._set01(T.k, Math.abs(T.n));
        else this._setN(T.k, T.n);
      }
    }

    _headLife(t, dt) {
      const H = this.hm, Cf = CFG.head, S = this.state === 'speaking' ? Cf.talk : Cf.quiet;
      if (H.back && t >= H.back.at) { H.tx = H.back.x; H.ty = H.back.y; H.back = null; }
      if (t >= H.next) {
        if (!H.back && Math.random() < S.beatProb) this._headBeat();
        else { H.ty = .35 * H.ty + gauss() * S.pitch; H.tz = .35 * H.tz + gauss() * S.roll; }
        H.next = t + rnd(S.hold[0], S.hold[1]) * (Math.random() < .15 ? 2.2 : 1);
      }
      if (t >= (H.yawNext || 0)) {            // 左右朝向：慢慢换，大多留在同一边附近，不一左一右来回翻
        let nx = .6 * H.tx + gauss() * S.yaw * .6;
        if (Math.sign(nx) !== Math.sign(H.tx) && Math.abs(nx - H.tx) > 4) nx = H.tx + (nx - H.tx) * .45;
        H.tx = clamp(nx, -S.yaw * 1.6, S.yaw * 1.6);
        H.yawNext = t + rnd(...Cf.yawHold);
      }
      const w = Cf.w;
      for (const [k, v, tk] of [['x', 'vx', 'tx'], ['y', 'vy', 'ty'], ['z', 'vz', 'tz']]) { const ww = k === 'x' ? CFG.drift.w : w; H[v] += (ww * ww * (H[tk] - H[k]) - 2 * ww * H[v]) * dt; H[k] += H[v] * dt; }
    }
    _bodyLife(t, dt) {      // 身体慢慢换重心（细节）
      const B = this.bm, Cf = CFG.body;
      if (t >= B.next) { B.tx = gauss() * Cf.x; B.tz = gauss() * Cf.z; B.next = t + rnd(...Cf.hold); }
      const w = Cf.w;
      B.vx += (w * w * (B.tx - B.x) - 2 * w * B.vx) * dt; B.x += B.vx * dt;
      B.vz += (w * w * (B.tz - B.z) - 2 * w * B.vz) * dt; B.z += B.vz * dt;
    }
    _gazeLife(t, dt) {
      const Gz = CFG.gaze, g = this.gaze;
      // 按次数率移开视线（真人），害羞 / 犹豫 / 担心时更多
      const rate = Gz.awayRate[this.state];
      if (rate && g.glanceUntil < 0 && this.state !== 'thinking') {
        const mul = clamp(1 + this.ch.awayMul, 0.4, 3);
        if (Math.random() < rate * mul / 60 * dt) {
          const a = rnd(...Gz.awayAmp), down = this.dim.shy > .3 || this.dim.sad > .3;
          const ang = down ? rnd(3.6, 5.8) : Math.random() < .7 ? (Math.random() < .5 ? 0 : Math.PI) + rnd(-.6, .6) : rnd(0, 6.283);
          g.tx = Math.cos(ang) * a; g.ty = clamp(Math.sin(ang) * a * .7 - .1, -.5, .5);
          g.glanceUntil = t + rnd(...Gz.awayDur); this._maybeGazeBlink(.5); this._log('away');
        }
      }
      if (this.state === 'thinking') return;
      if (g.glanceUntil > 0 && t > g.glanceUntil) { g.glanceUntil = -1; g.tx = rnd(-.05, .05); g.ty = rnd(-.02, .06); this._maybeGazeBlink(.25); }
      if (t >= g.next && g.glanceUntil < 0) {
        if (this.state === 'idle' && Math.random() < Gz.glanceProb) {
          g.tx = rnd(-1, 1) * Gz.glanceAmp; g.ty = rnd(-.5, .7) * Gz.glanceAmp; g.glanceUntil = t + rnd(...Gz.glanceDur); this._maybeGazeBlink(1);
        } else {
          const base = this.state === 'idle' ? 0.15 : 0;
          g.tx = clamp(g.tx * .5 + rnd(-1, 1) * (Gz.saccadeAmp + base), -.6, .6);
          g.ty = clamp(g.ty * .5 + rnd(-1, 1) * (Gz.saccadeAmp + base) * .6, -.4, .4);
        }
        g.next = t + rnd(...Gz.saccade);
      }
      // 空闲 / 倾听时偶尔一闪的自发微表情（细节）
      if ((this.state === 'idle' || this.state === 'listening') && t >= this.micro.next) {
        // 真人安静时最多的是嘴角：抿一下、微微一笑、嘴角一沉；偶尔眉 / 眼皮
        const k = pick([{ mouthForm: .3, eyeSmile: .2 }, { mouthForm: -.25 }, { mouthForm: .24 }, { mouthForm: -.22, browA: .2 }, { mouthForm: .2, browY: .1 },
          { mouthForm: -.2 }, { browY: -.1, browA: -.3 }, { browY: .2 }, { eyeOpen: -.15 }]);
        const d = rnd(...CFG.micro.dur);
        this._push({ kind: 'micro', a: d * .3, h: d * .3, r: d * .4, ch: k }); this._log('micro');
        this.micro.next = t + rnd(...(this.state === 'listening' ? CFG.micro.listenEvery : CFG.micro.idleEvery));
      }
    }
    _listenLife(t) {
      if (this.state !== 'listening' || !this.typing.armed) return;
      if (t - this.typing.last > CFG.listen.pauseGap) {
        this.typing.armed = false; this.typing.keys = 0;
        const L2 = CFG.listen;
        if (Math.random() < CFG.furrow.listenProb * .5) this._furrow(rnd(.5, .8), 'listen');
        if (Math.random() < L2.flashProb) { this._push({ kind: 'listenFlash', a: .12, h: .2, r: .3, ch: { browY: L2.amp } }); this.stats.listenFlash++; this._log('listenFlash'); }
        else if (Math.random() < L2.nodProb / (1 - L2.flashProb)) this._nod(2.5);
      }
    }
  }

  NekoFace.CFG = CFG; NekoFace.RECIPE = RECIPE; NekoFace.DIMS = DIMS; NekoFace.IDS = IDS; NekoFace.SIGN = SIGN; NekoFace.analyze = analyze; NekoFace.planShake = planShake;
  global.NekoFace = NekoFace;
})(typeof window !== 'undefined' ? window : globalThis);
