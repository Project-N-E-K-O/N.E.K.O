/*!
 * vn-director.js — emotion inference and scene environment for the theater curtain's stage.
 *
 * Ported from the standalone theater player's director layer; only the two functions the
 * desktop stage (static/theater/curtain/stage.js) calls are kept:
 *   inferEmotion(text)    -> expression id for a line without an explicit emotion (or null)
 *   sceneEnv(scene, prev) -> { filter, particles, particleLayer, mood, setting, transition, ... }
 * Keyword rules keep the original Simplified Chinese alternatives first and add Traditional
 * Chinese / Japanese spellings and English whole words.
 *
 * Exports: window.DemoVNDirector = { inferEmotion, sceneEnv }
 * Pure data functions with no DOM dependency; can be required under Node for unit tests.
 */
(function (root) {
  'use strict';

  // Lookbehind is missing before Safari 16.4: there a word boundary stands in for it (same
  // result for the letter-initial English words used here); elsewhere the pattern is unchanged.
  var LOOKBEHIND = (function () { try { return new RegExp('(?<![a-z])a').test('a'); } catch (e) { return false; } })();
  // English alternatives match whole words only ("rain" but not "brain"), any case.
  function en(words) { return (LOOKBEHIND ? '(?<![a-z])' : '\\b') + '(?:' + words + ')(?![a-z])'; }
  // Extend a keyword regex with extra CJK alternatives and English words.
  function widen(re, cjk, english) {
    return new RegExp(re.source + (cjk ? '|' + cjk : '') + (english ? '|' + en(english) : ''), 'i');
  }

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

  var TRANSITIONS = { fade_black: 1, fade_white: 1, dissolve: 1, wipe_left: 1, iris: 1, flash_cut: 1 };

  // ================================================================== helpers
  function str(v) { return (v === null || v === undefined) ? '' : String(v); }
  function has(re, s) { return re.test(str(s)); }
  function inferEmotion(text) {
    var t = str(text);
    for (var i = 0; i < EMOTION_RULES.length; i++) {
      if (EMOTION_RULES[i][0].test(t)) return EMOTION_RULES[i][1];
    }
    return null;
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
    // The place text is read the same way: "the park after the rain" is not raining either.
    var rain = (has(RAIN, w) && !has(RAIN_STOP, w)) || (has(RAIN, where) && !has(RAIN_STOP, where) && !has(RAIN_STOP, w));
    var night = has(NIGHT, t);
    var env = { bg: null, dim: 1, fxbg: null, filter: 'none', particles: 'none', particleLayer: 'front',
                bgm: 'bgm_gentle', sfxRain: false, rainGain: 1, shelter: shelter, night: night,
                indoor: shelter === 'indoor' };

    if (has(CLASSROOM, where)) {
      env.bg = rain ? 'bg_classroom_rain' : 'bg_classroom_dusk';
      env.dim = rain ? 0.7 : 1;
    }
    // Rain volume follows shelter: faint indoors through the walls, slightly quieter under eaves.
    // No rain shader background indoors (it would make the whole screen rain).
    if (rain) {
      env.sfxRain = true;
      env.rainGain = shelter === 'indoor' ? 0.35 : (shelter === 'covered' ? 0.8 : 1);
    }
    if (!env.bg && !env.fxbg) env.fxbg = has(MEMORY_OR_DREAM, m) ? 'fog' : 'light';

    // Fields are joined with a space so English whole-word rules still match ("memory Home", not "memoryHome")
    if (has(MEMORY, str(m) + ' ' + str(sc.title))) env.filter = 'memory';
    else if (has(DREAM, m)) env.filter = 'dream';
    else if (has(NIGHT_FILTER, t)) env.filter = 'night';
    else if (has(TENSE, m)) env.filter = 'tension';
    else if (has(SAD, m)) env.filter = 'sad';
    // The sweet filter is only for explicit romantic highlights (confession / date); broader words like
    // "heart flutter" or "love" would tint ordinary shy passages pink.
    else if (has(SWEET, m)) env.filter = 'sweet';
    else if (has(DUSK, t) && env.bg !== 'bg_classroom_dusk') env.filter = 'dusk';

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
    } else if (has(SUNNY, w) && !night) {
      env.particles = 'dust';
      env.particleLayer = 'back';
    }

    if (has(QUIET_BGM, m) || rain) env.bgm = 'bgm_rain';

    if (sc.transition && TRANSITIONS[sc.transition]) env.transition = sc.transition;
    else if (!prev) env.transition = 'fade_black';
    else if (env.filter === 'memory' || prev.filter === 'memory') env.transition = 'fade_white';
    else if (sc.setting && samePlace(sc.setting, prev.setting) && !(env.night !== prev.night)) env.transition = 'dissolve';
    // Fade to black (anten) is only for time skips; a plain location change dissolves (the background
    // has its own slide / push entrance), so the screen does not keep going black.
    else if (sc.time && prev.time && sc.time !== prev.time && TIME_JUMP.test(sc.time)) env.transition = 'fade_black';
    else env.transition = 'dissolve';
    env.setting = sc.setting;
    env.samePlace = same;   // the director's own place rule (stage.js: no exit within one place)
    env.weather = w;
    env.place = placeKey(where);
    env.mood = moodCat(m);
    env.rain = !!(w && RAIN.test(w) && !RAIN_OVER.test(w));
    env.time = sc.time;
    return env;
  }

  var api = { inferEmotion: inferEmotion, sceneEnv: sceneEnv };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  root.DemoVNDirector = api;
})(typeof window !== 'undefined' ? window : globalThis);
