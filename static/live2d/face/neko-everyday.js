// Short, reversible gestures for the pet host. The existing face timeline is the
// only clock. No messages, timers, saved positions, audio nodes or model calls.
(function (global) {
  'use strict';

  const lengths = { a: 3.33, b: 3.20, c: 3.28, aside: 4.8, giggle: 1.36, cushion: 2.57, story: 1.86 };
  // Seconds between starts. Deliberate actions can follow sooner than
  // inferred gestures. Keep the independent idle-tap safeguard unchanged.
  const quietPeriod = { general: 2.5, gentle: 8, touch: 16, spontaneous: 6 };
  const negative = d => !!d && [d.anger, d.worry, d.fear, d.sad, d.weary, d.sulk].some(v => v > .32);
  const smooth = x => (x = Math.max(0, Math.min(1, x)), x * x * (3 - 2 * x));
  // One short reaction to a confirmed story line. Use the ordinary face
  // clock and calibrated joints, including in silence. No camera or audio.
  const storyPoses = new Set(['listen','shy','peek','bounce','ask','giggle','lean','nod','surprise','aside','blush']);
  function storyBeat(pose, t, dir) {
    const rise = (a, b) => smooth((t - a) / (b - a));
    const pulse = (peak, width) => smooth(1 - Math.abs(t - peak) / width);
    const first = pulse(.31, .30), settle = rise(.22, .82), late = pulse(.97, .43);
    const b = {
      look: rise(0, .18) * (1 - rise(1.16, lengths.story)), gaze: 1, gx: 0, gy: 0,
      headX: 0, headY: 0, tilt: 0, blink: 0, soft: .30, smile: .26, corner: .22,
      flush: 0, brow: 0, ears: 0, earSide: 0
    };
    switch (pose) {
      case 'listen':
      case 'ask': {
        const ask = pose === 'ask';
        b.tilt = dir * (ask ? -7 : 6) * settle;
        b.headY = 3 * first + (ask ? 3 : -3) * late;
        b.brow = ask ? .34 * settle : .17 * first;
        b.ears = .20 * first; b.earSide = dir * (ask ? -.15 : .30) * settle;
        break;
      }
      case 'shy':
      case 'blush': {
        const warm = pose === 'blush';
        const away = rise(.14,.55) * (1 - rise(.86,1.36));
        b.gaze = 1 - away; b.gx = -dir * .46; b.gy = -.43;
        b.headY = -5 * away; b.tilt = -dir * 6 * away;
        b.blink = .71 * pulse(.55,.17); b.ears = -.21 * away;
        b.flush = (warm ? .84 : .43) * rise(.16, .94);
        b.corner = .16 - .32 * away + .44 * settle; b.smile += .29 * settle;
        break;
      }
      case 'peek':
      case 'aside': {
        const peek = pose === 'peek';
        const side = (peek ? dir : -dir) * (1 - rise(.62,1.19));
        b.gaze = 1 - Math.abs(side); b.gx = .65 * side; b.gy = peek ? -.29 : .15;
        b.headX = 8 * side * rise(.04,.36); b.tilt = (peek ? 6 : -4) * side;
        b.earSide = .18 * side; b.corner += .26 * late;
        break;
      }
      case 'lean':
        b.headX = 6 * dir * settle; b.headY = -3.1 * settle; b.tilt = 5 * dir * settle;
        b.bodyX = .20 * dir * settle; b.bodyY = -.16 * settle;
        b.soft += .38 * late; b.corner += .32 * settle; b.flush = .28 * settle;
        break;
      case 'bounce':
      case 'nod': {
        const nod = pose === 'nod';
        const dip = pulse(.42, .29) - .36 * pulse(.78, .23);
        b.headY = (nod ? -8 : 7) * dip; b.bodyY = (nod ? -.12 : .36) * dip;
        b.blink = nod ? .64 * pulse(.39, .17) : 0;
        b.ears = .32 * dip; b.smile += (nod ? .12 : .41) * settle;
        break;
      }
      case 'giggle': {
        const chuckle = pulse(.31, .20) + .71 * pulse(.64, .21);
        b.headY = -4 * chuckle; b.tilt = 5 * dir * settle; b.bodyY = .2 * chuckle;
        b.blink = .82 * pulse(.43,.34); b.smile = .87; b.corner = .74; b.ears = .22 * chuckle;
        break;
      }
      case 'surprise':
        b.headY = 8 * first - 2.5 * late; b.ears = .48 * first; b.brow = .59 * first;
        b.soft -= .91 * first; b.blink = .79 * pulse(.67,.15); b.smile = .12 + .37 * late;
        break;
    }
    return b;
  }

  function camera(kind, t, dir) {
    const span = (a, b, c, d) => smooth((t - a) / (b - a)) * (1 - smooth((t - c) / (d - c)));
    if (kind === 'aside') return { side: dir * span(.075, .82, 3.81, 4.8), near: 0 };
    if (kind === 'cushion') {
      // Shift her weight left and right, two little dips then a smaller rebound.
      const first = span(.11, .4, .4, .73), second = span(.65, .96, .96, 1.27);
      const spring = span(.44, .6, .6, .85) + .8 * span(1.02, 1.21, 1.21, 1.48);
      return { near: .16 * span(.28, .75, 1.5, 2.43),
        bob: .84 * first + .72 * second - .46 * spring + .17 * span(1.27, 1.4, 1.4, 1.65),
        side: dir * .15 * (first - second) };
    }
    if (kind === 'giggle') {
      const k = span(0, .23, .7, 1.36);
      return { side: dir * .13 * Math.sin(9 * t) * k, near: .18 * k, bob: .27 * Math.sin(15 * t) * k };
    }
    const b = kind === 'b', c = kind === 'c';
    const end = lengths[kind], at = b ? .15 : c ? .31 : .24;
    const lean = span(at, c ? 1.1 : .91, end - .88, end - .035);
    // Shoulder before chin, loose hair after the stop. Don't enlarge the head alone.
    return { near: lean * (b ? .71 : c ? 1 : .89),
      side: dir * (b ? .43 : .24) * span(at - .065, c ? .97 : .79, end - .93, end - .13) };
  }

  // Only unambiguous, *complete first-person performances* from the actor. These
  // optional explicit cues never read the user's text. An occurrence of a word
  // in a question, quote, discussion, partial instruction or object name is not
  // an instruction to move the pet. Ordinary speech also has an acoustic path.
  const aside = /^(?:(?:好[的啦呀啊]?|行|那|嗯)[，, ]*)?(?:我(?:这就|這就|先|再|马上|馬上|来|來)?(?:(?:往|向)?(左|右|旁|一|边|邊)(?:边上?|邊上?|侧|側|上)?(?:挪一挪|挪挪|挪|移)|挪一挪|挪挪|让开|讓開|让一让|讓一讓)(?:一下|一点点?|一點點?|点儿|點兒|一点儿|一點兒)?|我给你让(?:个|出点|出个)?位置|我給你讓(?:個|出點|出個)?位置)(?:啦|了|哦|喔|呀|吧)?$/u;
  const otherAside = /^(?:i(?:'ll| will)? (?:scoot|step|move|slide) (?:over|aside|out of (?:the|your) way)|(?:じゃあ[、, ]*)?(?:ちょっと|少し)?(?:横にずれる|(?:横に)?よける)(?:ね|よ)?|(?:(?:조금|잠깐|살짝) )?(?:옆으로 )?(?:비킬게|비켜 ?줄게)요?|(?:я )?(?:подвинусь|отодвинусь|отойду в сторону)|(?:ya )?me (?:aparto|muevo a un lado)|(?:eu )?vou (?:dar licença|sair da frente|pro lado|para o lado))$/iu;
  const nearer = /^(?:我(?:靠|凑|湊|挨|贴|貼)近(?:你|一?点儿?|一?點兒?|一些|一点点|一點點)?(?:了|啦|哦|喔|呀)?|i(?:'m| am) leaning closer)$/iu;
  // A brief acknowledgement before a complete listening clause is
  // common in conversation. Require a boundary on both sides so a
  // reference to listening to a song or recording stays ordinary speech.
  const acknowledgement = /^(?:嗯+|唔|好呀?|好啊|うん|はい|ええ|응|네|그래|yeah|yes|okay|ok|mm+h?m*|угу|да|sí|vale|sim|tá)[,，、…\s]+/iu;
  const listening = [
    /^(?:我(?:一直|正|也|有)?(?:在[听聽](?:[着著])?|[听聽][着著])(?:你[说說])?(?:呢|呀|啊|的|哦|喔|啦)?|我(?:会|會)(?:[认認]真|好好)[听聽](?:你[说說])?)$/u,
    /^(?:i(?:'m| am) (?:still |right here )?listening(?: (?:to you|carefully|closely))?|i(?:'m| am) all ears)$/iu,
    /^(?:(?:ちゃんと|ずっと|今も)?聞いて(?:い)?る(?:よ|から|ね)?|(?:ちゃんと)?聞いて(?:い)?ます(?:よ)?)$/u,
    /^(?:나 |저 )?(?:(?:잘|계속|가만히) )?듣고 있(?:어|어요|을게|을게요)$/u,
    /^(?:я )?(?:внимательно )?(?:тебя |вас )?слушаю(?: тебя| вас)?$/iu,
    /^(?:(?:yo )?te (?:escucho(?: con atención)?|estoy escuchando)|(?:eu )?(?:tô|estou) (?:te )?(?:ouvindo|escutando)(?: você)?)$/iu,
  ];
  function listeningClause(text) {
    const direct = text.replace(acknowledgement, '');
    const [, head, rest] = /^([^,，、]+)(?:[,，、](.*))?$/u.exec(direct) || [];
    return !!head && !mentioned(rest || '') && listening.some(re => re.test(head.trim()));
  }

  // A role-play action can be qualified by a manner or a second pose.
  // Parse the entire parenthesis. A different subject, object, destination,
  // negation, or unexplained trailing verb must not become a movement.
  // A motion and a pose can occur in either order. Keep every clause
  // accountable: "I lean towards the lamp" or "she leans in" is not the actor.
  const chinesePose = /^(?:歪(?:了歪|着|著)?[头頭]|[侧側][着著]?[头頭]|探[头頭]|俯身|[脸臉][红紅]|[红紅][着著][脸臉]|眨(?:眨|了眨)?眼|眯起?眼睛?|抬眼|[轻輕]笑|小[声聲]|[压壓]低[声聲]音|抿[着著]?嘴笑(?:了笑)?|(?:把)?[头頭](?:微微)?一?偏)$/u;
  const earPose = /^(?:[竖豎]起(?:猫|貓)?耳朵?|(?:把)?[猫貓]?耳朵?(?:[向往]前|[唰刷嗖]地?|一下子|突然|悄悄|[轻輕][轻輕])?(?:[竖豎立]起(?:[来來])?|支[棱楞](?:起[来來])?|[动動]了?[动動]?))$/u;
  const tailPose = /^尾巴(?:尖[儿兒]?)?(?:[轻輕]{1,2}|慢慢|微微|悄悄)?(?:[摇搖晃摆擺动動]了?[摇搖晃摆擺动動]?|[翘翹]起[来來]?)$/u;
  const zhManner = /^(?:[轻輕][轻輕]|悄悄|慢慢|偷偷|微微|稍微|小心(?:翼翼)?|好奇|害羞|不好意思|有[点點]害羞)地?/u;
  const zhTarget = /^(?:[向朝往]你(?:[这這那][边邊儿兒]|[耳身嘴][边邊]|面前)?|把?(?:[脸臉]|[脑腦]袋|[头頭]|耳朵?|身子|上半身))/u;
  const zhStep = /^(?:[凑湊靠挨贴貼]近(?:了?你)?|[凑湊靠挨贴貼]了?[过過][来來去]|[凑湊靠挨贴貼]到你(?:[耳身嘴][边邊旁]|[面眼]前)|[轻輕]?靠在你(?:肩上|肩膀上|身[边邊]))(?:了?(?:一小步|一?[点點]{1,2}[儿兒]?|一些))?$/u;
  function chineseStep(text) {
    const body = text.replace(zhManner, '');
    const tail = body.replace(zhTarget, '').replace(zhManner, '');
    return zhStep.test(tail) || tail !== body && /^([凑湊靠挨])了\1$/u.test(tail)
      || /^[凑湊靠挨贴貼]得?(?:[离離]你)?(?:很|[这這那][么麼]|特[别別]|更|好|有[点點])近$/u.test(tail);
  }
  function chineseAction(raw) {
    const text = raw.replace(/^我/u, '').replace(zhManner, '');
    const parts = text.split(/[\s,，、]+/u);
    const pose = part => chinesePose.test(part) || earPose.test(part) || tailPose.test(part);
    if (parts.length > 3) return null;
    if (parts.every(part => pose(part) || chineseStep(part))) {
      if (parts.some(chineseStep)) return 'c';
      if (parts.some(part => earPose.test(part))) return 'b';
    }
    // A written comma is optional between two physical actions.
    if (parts.length === 1) {
      for (let i = 2; i <= text.length - 2; i++) {
        const left = text.slice(0, i), right = text.slice(i);
        if (pose(left) && chineseStep(right) || chineseStep(left) && pose(right)) return 'c';
      }
    }
    return null;
  }
  const approaches = [
    // Accept an optional head or ear movement, then an intransitive step
    // towards the listener. No unconstrained prefix or trailing object.
    /^(?:i )?(?:(?:tilt|tip|turn|lower) (?:my )?head(?: to (?:one|the) side)?(?:,? and |, ))?(?:(?:slowly|quietly|gently|shyly|slightly) )?(?:leans?|moves?|steps?|scoots?) (?:a (?:little|bit) )?(?:in|closer)(?: (?:to(?:wards?)? you|to your ear|a (?:little|bit)|slightly|shyly|gently))?(?:,? (?:and )?tilt(?:ing|s)? (?:my |her )?head)?$/iu,
    /^(?:(?:ちょっと|少し|ぴんと)?(?:耳を立てて|首をかしげて|顔を傾けて)[、, ]*)?(?:そっと|少し|ちょっと|ゆっくり|照れながら)?(?:(?:きみ|君|あなた)の(?:ほうに|方に|耳元に)?)?(?:耳元に)?(?:そっと)?(?:近づく|近寄る|顔を(?:近づける|寄せる)|身を(?:乗り出す|寄せる))$/u,
    /^(?:(?:귀를 (?:쫑긋 )?세우고|고개를 기울이고) )?(?:(?:네 |너의 )?(?:귓가에|쪽으로|곁으로) )?(?:(?:조금|살짝|조용히|수줍게|천천히) )?(?:가까이 )?(?:다가간다|다가온다|몸을 기울인다|얼굴을 가까이 한다)$/u,
    /^(?:(?:навострив (?:уши|ушки)|наклонив голову),? )?(?:я )?(?:(?:слегка|тихо|чуть|медленно|смущённо) )?(?:наклоняюсь|наклоняется|приближаюсь|подвигаюсь|подаюсь)(?: (?:к тебе|(?:чуть )?ближе|впер[её]д))?(?: к тебе)?$/iu,
    /^(?:yo )?(?:inclino (?:un poco )?la cabeza y )?me (?:acerco|inclino)(?: (?:un (?:poquito|poco)|despacio|tímidamente|más))?(?: (?:a ti|hacia ti|a tu oído))?$/iu,
    /^(?:eu )?(?:inclino (?:um pouco )?a cabeça e )?(?:me (?:aproximo|inclino|aconchego)|chego)(?: (?:um pouquinho|um pouco|devagar|de leve))?(?: mais)?(?: perto)?(?: (?:de você|para perto de você|na sua direção|ao seu lado))?$/iu,
  ];
  // Silent role-play needs no voice contour. Only complete, bracketed
  // performances qualify. In particular, never match a verb inside
  // ordinary speech, another actor's action or a hypothetical question.
  const stageCues = [
    ['a', [
      /^(?:我)?(?:好奇地?|悄悄|忽然|突然)?(?:探出[头頭](?:[来來])?|探[头頭]看你|往前探(?:了探)?身(?:子)?|探[过過][头頭][来來])$/u,
      /^(?:i )?(?:peek(?:s)? (?:out|over)|lean(?:s)? forward)(?: a little)?$/iu,
      /^(?:ひょこっと|そっと)?(?:顔を出す|のぞき込む|覗き込む)$/u,
      /^(?:살짝 )?(?:고개를 내민다|몸을 앞으로 기울인다)$/u,
      /^(?:я )?(?:слегка )?(?:выглядываю|подаюсь вперёд)$/iu,
      /^(?:(?:yo )?(?:asomo la cabeza|me inclino hacia delante)|(?:eu )?(?:espio|me inclino para a frente))$/iu,
    ]],
    ['b', [
      /^(?:我)?(?:安[静靜]地?|[认認]真地?|[轻輕]{1,2}地?)?(?:[侧側]耳(?:[倾傾]?[听聽])?|[歪偏][着著][头頭][听聽]|[倾傾][听聽]|(?:[竖豎]起|支起)[猫貓]?耳朵[听聽])$/u,
      /^(?:i )?(?:listen(?:s)?(?: (?:closely|carefully|quietly))?|perk(?:s)? (?:up )?(?:(?:my|her) )?ears(?: up)?)$/iu,
      /^(?:じっと|そっと)?(?:耳を澄ます|耳を傾ける|耳をぴんと立てる|耳を立てる)$/u,
      /^(?:가만히 )?(?:귀를 기울인다|귀를 쫑긋 세운다|경청한다)$/u,
      /^(?:я )?(?:прислушиваюсь|навострила уш(?:и|ки)|внимательно слушаю)$/iu,
      /^(?:(?:yo )?(?:escucho con atención|aguzo las orejas)|(?:eu )?(?:escuto com atenção|ergo as orelhas))$/iu,
    ]],
    ['giggle', [
      /^(?:我)?(?:高[兴興]地?|[开開]心地?|雀[跃躍]地?|[轻輕]{1,2}地?)?(?:蹦(?:了蹦|起[来來]|了?一下)|跳(?:了跳|起[来來]|了?一下)|捂[着著]?嘴(?:偷笑|笑(?:出[声聲])?))$/u,
      /^(?:i )?(?:giggle(?:s)?(?: softly)?|bounce(?:s)?(?: in place)?|hop(?:s)? (?:up|in place)|jump(?:s)? (?:up|for joy))$/iu,
      /^(?:ぴょんと|嬉しそうに)?(?:跳ねる|飛び跳ねる|くすっと笑う)$/u,
      /^(?:신나게 )?(?:폴짝 뛴다|깡충 뛴다|키득거린다)$/u,
      /^(?:я )?(?:подпрыгиваю(?: от радости)?|хихикаю)$/iu,
      /^(?:(?:yo )?doy un saltito|(?:eu )?(?:dou um pulinho|pulo de alegria))$/iu,
    ]],
    ['aside', [
      /^(?:我)?(?:乖乖地?|悄悄|[轻輕]{2})?(?:往|向)?(?:旁[边邊]|一旁|[边邊]上)(?:挪了?挪?|移了?|[让讓]了?[让讓]?)(?:一?[点點]|一步|一下)?$/u,
      /^(?:i )?(?:step|move|slide|scoot)s? (?:to (?:one|the) side|aside|over|out of (?:your|the) way)$/iu,
      /^(?:すっと|少し)?(?:横にずれる|脇に寄る|横によける)$/u,
      /^(?:살짝 )?(?:옆으로 비킨다|옆으로 물러선다)$/u,
      /^(?:я )?(?:отхожу в сторону|отодвигаюсь|подвигаюсь)$/iu,
      /^(?:(?:yo )?me (?:hago a un lado|aparto)|(?:eu )?(?:saio da frente|dou um passo para o lado))$/iu,
    ]],
  ];
  function performed(text) {
    for (const [kind, variants] of stageCues) if (variants.some(re => re.test(text))) return kind;
    if (approaches.some(pattern => pattern.test(text))) return 'c';
    return /[\u4e00-\u9fff]/u.test(text) ? chineseAction(text) : null;
  }
  // In conversational Chinese, a completed action can be a short spoken
  // response without a stage direction. Do not carry it over a question.
  function completedApproach(text) {
    const match = /^([^\s，,。？！?!]+?)(?:了[啦呀哦喔哟唷呢啊嘛哩]?|啦|喽|囉|咯)(?:[，,。！!~～\s]+(.*))?$/u.exec(text);
    if (!match || mentioned(match[2] || '')
        || /^我?(?:也|才)?(?:没|沒|并没有|並沒有|不)/u.test(match[2] || '')) return false;
    const action = match[1].replace(/^(?:那|好[的呀啦]?|嗯+)?(?:我(?:[这這]就|先|就|也|[来來])?)?/u, '');
    return chineseStep(action);
  }

  // A cue can be the subject of a definition, quotation or retraction. Check
  // its immediate grammatical continuation, leaving free dialogue alone.
  const continuations = [
    /^(?:是|不是|指|表示|意思|的意思|这个|這個|才怪|才不|并非|並非)/u,
    /^(?:は(?!い)|とは|という|って|なんて|なんか|の意味|じゃない|ではない)/u,
    /^(?:은|는|을|를|이?란|이?라는|이?라고|아니야|아니에요)(?!\p{L})/u,
    /^(?:means?|refers to|stands for|is(?:n't)?|e\.g\.|just kidding|i won't|i will not)(?!\p{L})/iu,
    /^(?:это|означает|значит|шучу|не буду|не стану)(?!\p{L})/iu,
    /^(?:significa|quiere decir|quer dizer|es|é|no voy a|não vou)(?!\p{L})/iu,
  ];
  function mentioned(tail) {
    const next = tail.replace(/^[\s,:，、：—–-]+/u, '');
    return continuations.some(re => re.test(next));
  }
  const closers = { '(':')', '（':'）', '[':']', '［':'］', '【':'】', '〔':'〕', '〈':'〉', '*':'*' };
  const delimiters = /[（）()\uE000\uE001\[\]【】［］〔〕〈〉*]/u;
  function explicit(raw) {
    if (!raw || raw.length > 160 || /["“”‘«»「」『』\uE002]/u.test(raw)) return null;
    const s = raw.trim().replace(/’/g, "'");
    // Roleplay may wrap an action in parentheses, CJK brackets or inline
    // asterisks. The bridge also marks the outer pair for the speech clock.
    // Require the matching closer and a single, complete direction.
    const start = s.startsWith('\uE000') ? 1 : 0;
    const opener = s[start];
    const closer = closers[opener];
    let direction;
    if (closer) {
      const stop = s.indexOf(closer, start + 1);
      if (stop < 0 || (start && s[stop + 1] !== '\uE001')) return null;
      const action = s.slice(start + 1, stop).trim();
      const rest = s.slice(stop + 1 + start).trim();
      if (!action || action.length > 76 || delimiters.test(action) || delimiters.test(rest) || mentioned(rest)) return null;
      direction = action;
    } else if (delimiters.test(s)) return null;
    const content = (direction || s).trim().replace(/[。.!！~～]+$/u, '');
    if (direction) {
      const kind = performed(content);
      if (kind) return { kind };
    } else if (completedApproach(content)) return { kind: 'c' };
    if (nearer.test(content) || listeningClause(content)) return { kind: 'b' };
    // Spoken directions can be a complete first-person clause followed
    // by dialogue. Never infer an action from a fragment inside the clause.
    const boundary = !direction && /[，,、]/u.exec(content);
    if (boundary && !mentioned(content.slice(boundary.index + 1))
        && nearer.test(content.slice(0, boundary.index).trimEnd())) return { kind: 'b' };
    const match = aside.exec(content);
    if (match || otherAside.test(content)) {
      return { kind: 'aside', dir: match?.[1] === '左' ? -1 : match?.[1] === '右' ? 1 : 0 };
    }
    return null;
  }

  function create(manager, { face, canPlay, now, moodOf, hasShortFollowup, claimGesture }) {
    const im = manager.currentModel.internalModel;
    const turns = new Map();
    let active = null, live = null, lastStart = -Infinity, tapIndex = 0, dead = false;
    let pendingTap = false, waiting = false, lastStory;
    const seenPlans = new WeakSet();
    let lastGentle = -Infinity, lastTap = -Infinity, drafting = null;
    // Hosts without the current settings store can still respect a saved opt-out.
    let legacyEnabled = true;
    try { legacyEnabled = global.localStorage?.getItem('neko.live2d.presence.enabled') !== '0'; }
    catch (_) { /* Local storage is optional on isolated hosts. */ }
    const reduce = global.matchMedia?.('(prefers-reduced-motion: reduce)');
    // The face queue must continue even if an optional host is unavailable.
    function allowed() {
      try {
        return !dead && manager._isModelReadyForInteraction !== false
          && global.NEKO_FACE_DISABLED !== true && !reduce?.matches && !global.document?.hidden
          && !global.nekoTheaterRuntime?.blocksOrdinaryChat?.()
          && (global.NekoSettingsStore?.get?.('live2dPresenceEnabled') ?? legacyEnabled) !== false;
      } catch (_) { return false; }
    }
    function overlay() {
      try { return !!global.AvatarPopupUI?.hasVisibleOverlay?.('live2d'); }
      catch (_) { return true; }
    }
    function available() {
      try {
        return allowed() && face.enabled && !(face.clock < face._test?.until)
          && !manager._isMouseOverButtons
          && !manager._freezeFloatingButtonsPosition && canPlay();
      } catch (_) { return false; }
    }
    function clear() { active = live = drafting = null; pendingTap = false; }
    const motion = global.NekoLive2DPresenceMotion.create(manager, { canPlay: available, onCancel: clear });
    function stop() { clear(); motion.reset(); }
    // A natural reply change can land during a held lean. Pull back over
    // a quarter second using the last rendered pose, without borrowing any
    // words or mood from the new line. Explicit cancellation remains immediate.
    function handoff(id, successor) {
      const record = turns.get(id);
      if (active?.id === id && active.shot && active.kind !== 'aside' && record?.chat &&
          successor && turns.get(successor)?.chat !== false) {
        active.release = { at: now(), successor, cue: live };
      } else if (active?.id === id) stop();
      if (record) record.chat = false;
      end(id);
    }
    function retire(ids) {
      waiting = false;
      // A late packet may belong to a cancelled audio fallback. Keep its tombstone.
      for (const id of ids) if (id) observe(id, 'cancelled');
      for (const info of turns.values()) info.spent = true;
    }
    function cancel(...ids) {
      stop();
      retire(ids);
    }
    // Only a pulse from the ordinary chat composer is eligible. No draft,
    // length, key or microphone samples leave the input surface. Every edit
    // still gives the user the camera back immediately.
    function mayListen() {
      return !global.NekoYui15?.active && !global.NekoYui15Schedule?.active &&
        !global.newUserIcebreaker?.getActiveSession?.() && !global.nekoWindowRole?.leaving &&
        !global.appState?.isSwitchingCatgirl && !global.appState?.isRecording && !global.appState?.voiceChatActive;
    }
    function typing(ordinary, ...ids) {
      const previous = drafting;
      cancel(...ids);
      if (!ordinary || !available() || overlay() || !mayListen()) return;
      const at = now();
      const continued = previous && at >= previous.last && at - previous.last <= .8;
      drafting = { first: continued ? previous.first : at, last: at, edits: continued ? previous.edits + 1 : 1 };
    }
    function listenForPause(id, time) {
      if (!drafting) return;
      const { first, last, edits } = drafting;
      const gap = time - last;
      if (id || waiting || active || !allowed() || !mayListen() || face.state !== 'listening' || gap < 0 || gap > 1.25) {
        drafting = null;
        return;
      }
      if (gap < .9) return;
      drafting = null;
      if (edits < 3 || last - first < 1.5 || time - lastGentle < quietPeriod.gentle) return;
      const stillWriting = () => face.state === 'listening' && !waiting && mayListen();
      start({ kind:'b', draft:true, weight:.4, valid:stillWriting }, null, true, time);
    }
    function cancelSpeech(detail, ...ids) {
      // /speak first interrupts the previous audio. That cancellation must
      // retire every ordinary turn. A new, separately owned silent gesture
      // survives only its own command's interruption and queue flush.
      const key = active?.replacement;
      const replacing = key && detail?.icebreakerRequestId === key && validRoute(active.valid)
        && ['user_activity', 'user_activity_delayed', 'clear_audio_queue_without_decoder_reset'].includes(detail.source);
      if (!replacing) stop();
      retire(ids);
    }
    function observe(id, origin, text) {
      if (!id || dead) return;
      if (active?.story && origin === 'chat') stop();
      let record = turns.get(id);
      if (!record) {
        record = { spent: false, chat: origin === 'chat', energy: 0, samples: 0, sentences: 0 };
        turns.set(id, record);
        if (turns.size > 12) turns.delete(turns.keys().next().value);
      }
      // Do not keep any words in this table. A quote or a code block may
      // open in one text delta and span several planned sentences.
      // A chunk boundary need not be a word boundary (I + 'm). The only
      // context we carry between chunks is whether the preceding character was a letter.
      const delta = typeof text === 'string' ? text : '';
      const quote = /["“”‘«»「」『』„‹›\x60]|\s'|^\s*>/mu.test(delta)
        || !record.insideWord && delta.startsWith("'");
      if (delta) record.insideWord = /\p{L}$/u.test(delta);
      if (origin !== 'chat' || !allowed() || quote) {
        record.chat = false;
        if (active?.id === id || active?.release?.successor === id) stop();
      }
      if (record.chat && !record.spent) waiting = true;
    }
    function planned(id, sentence) {
      const turn = turns.get(id);
      if (turn?.chat && !turn.spent && !turn.direction) turn.direction = explicit(sentence)?.kind;
    }
    // Use the same decision for claiming the animation slot and spending it.
    // The default emotion motion remains available when an approach is on cooldown.
    function subdued(id) {
      const mood = id && moodOf?.(id);
      return mood === 'angry' || mood === 'sad';
    }
    function ready(kind, id, natural, time, directed = false) {
      const interval = natural ? quietPeriod.spontaneous : quietPeriod.general;
      if (kind !== 'story' && time - lastStart < interval) return false;
      if (!id && !directed && time - lastTap < quietPeriod.touch) return false;
      if (id && kind === 'b' && time - lastGentle < quietPeriod.gentle) return false;
      return (kind === 'aside' || !subdued(id)) && available() && !overlay()
        && motion.canStart?.() !== false;
    }
    function reserves(id) {
      const turn = turns.get(id);
      if (active) return (active.kind === 'aside' || !subdued(active.id))
        && motion.canStart?.() !== false;
      return !!(turn?.chat && !turn.spent && turn.direction && ready(turn.direction, id, false, now()));
    }
    function end(id) {
      const turn = turns.get(id);
      if (turn) turn.spent = true;
      waiting = [...turns.values()].some(item => item.chat && !item.spent);
    }
    // Read the clock only once per tick. A second performance.now() in start
    // could put the onset a few microseconds ahead of its own first frame.
    function start(gesture, id, natural, time = now()) {
      if (active || !ready(gesture.kind, id, natural, time, !!gesture.valid)) return false;
      if (claimGesture?.(id) === false) return false;
      const renderer = manager.pixi_app?.renderer;
      const view = global.getLive2DDesktopDefaultViewport?.(renderer) || renderer?.screen;
      const outward = (manager.getModelScreenBounds?.()?.centerX ?? manager.currentModel.x) >= (view?.width || 0) / 2 ? 1 : -1;
      const dir = gesture.dir || (gesture.kind === 'aside' ? outward : -outward);
      motion.reset();
      const firstBeat = natural && gesture.kind === 'a' ? turns.get(id)?.started : null;
      // Pick the delivery once. Later sentence boundaries must not switch the pose mid-gesture.
      const feeling = face.plan?.dims;
      let manner = null;
      if (id && gesture.kind === 'c') {
        const tentative = feeling?.hesitant > .2 && face.plan.s.est < 1.3;
        if (natural || tentative || feeling?.shy > .3) manner = 'bashful';
        else if (feeling?.curious > .28 || feeling?.excite > .26) manner = 'curious';
        else manner = feeling?.joy > .42 ? 'bashful' : 'soft';
      }
      active = { kind: gesture.kind, at: time, dir, id, lastCheck: time, natural, manner, draft:gesture.draft,
        valid: gesture.valid, replacement: gesture.replacement, story: gesture.story, weight: gesture.weight ?? 1, heardAt: firstBeat ?? time };
      // A small acknowledgement while drafting must not mute the actual
      // answer. It shares only the repeat limit for the same ear tilt.
      if (!gesture.draft && !gesture.story) lastStart = time;
      if (gesture.kind === 'b' && (id || gesture.draft)) lastGentle = time;
      if (!id && !gesture.valid) lastTap = time;
      return true;
    }
    function validRoute(check) {
      try { return check() === true; } catch (_) { return false; }
    }
    function playIcebreakerReaction(kind, valid, requestId) {
      // The host has already accepted the choice. Do not turn a choice into
      // a chat delta, or retain a text or recording in order to play it.
      if (kind !== 'invite' && kind !== 'cushion' || typeof valid !== 'function') return false;
      if (dead || active || !validRoute(valid)) return false;
      const replacement = typeof requestId === 'string' && requestId.length <= 64 ? requestId : null;
      return start({ kind: kind === 'invite' ? 'c' : 'cushion', valid, replacement }, null, false);
    }
    function playStoryReaction(pose, valid, requestId) {
      if (dead || waiting || !storyPoses.has(pose) || !validRoute(valid)) return false;
      const replacement = typeof requestId === 'string' && requestId.length <= 64 ? requestId : null;
      if (replacement && replacement === lastStory) return false;
      // A quick choice can retire a line before the next frame. Only the
      // previous line's own liveness check may hand its slot to its successor.
      if (active?.story && !validRoute(active.valid)) stop();
      if (!start({kind:'story', story:pose, valid, replacement}, null, false)) return false;
      lastStory = replacement;
      return true;
    }
    // Compare the first voiced beat after a measured pause with the preceding
    // speech. A single frame on the attack or a later tail cannot claim a turn.
    function softerBeat(turn, audio, frame, time) {
      if (!audio || time - turn.started >= 2.15) return false;
      if (audio.paused) {
        if (!turn.breath && audio.nEnv >= 12 && audio.meanEnv > .12 && turn.samples) {
          turn.breath = { reference: turn.energy / turn.samples, power: 0, pitched: 0 };
        }
        return false;
      }
      const beat = turn.breath;
      if (!frame?.voiced || audio.silentFor > .18) {
        if (beat) turn.breath = null;
        return false;
      }
      // The face clock counts voiced samples across the turn, including the
      // preceding sentence. Freeze that reference while judging this resumption.
      const env = frame.env;
      turn.energy += env * env;
      turn.samples++;
      if (!beat) return false;
      // Integrate the envelope over time. A gap in rendering is not evidence
      // of a sustained low voice, nor is the decay after a full-volume vowel.
      beat.start ??= time;
      const dt = time - (beat.last ?? time);
      const elapsed = time - beat.start;
      // Only integrate the first 140 ms. At 24 Hz the confirming frame
      // arrives after 166 ms and may already contain the next syllable.
      const duration = .14;
      const span = Math.max(0, dt - Math.max(0, elapsed - duration));
      const end = span < dt ? beat.previous + (env - beat.previous) * span / dt : env;
      if (dt < 0 || dt > .06 || elapsed > .2 || end * end >= beat.reference) {
        turn.breath = null;
        return false;
      }
      beat.power += span * ((beat.previous ?? end) ** 2 + end * end) / 2;
      beat.previous = env;
      beat.last = time;
      // Require an independent first pitched frame. A recheck can supply
      // the second frame, never two votes from the same sample window.
      if (env > .065 && (frame.f0 > 0 || (beat.pitched === 1 && frame.tailPitch?.() > 0))) {
        beat.pitched++;
        if (env < .69 * audio.meanEnv) beat.soft = true;
      }
      if (elapsed < duration) return false;
      turn.breath = null;
      return env > .065 && beat.soft && beat.pitched >= 2
        && beat.power < duration * .69 ** 2 * beat.reference;
    }
    // Compare the voice to its own first beat. Use elapsed, continuously
    // voiced time rather than requiring a fixed number of render frames.
    // Store only running measurements. A transient, an octave hop, or a pause
    // cannot stand in for a sustained lift in the voice.
    function inflection(turn, frame, time) {
      if (!frame?.voiced || !(frame.f0 > 0 && frame.env > .065)) {
        turn.contour = null;
        return null;
      }
      let wave = turn.contour;
      if (!wave || time < wave.last || time - wave.last > .08) {
        wave = turn.contour = { start: time, last: time, pitch:frame.f0, level:frame.env, lift:0, fall:0 };
      }
      const dt = time - wave.last;
      wave.last = time;
      if (time - wave.start < .11) {
        const mix = 1 - Math.exp(-dt * 22);
        wave.pitch += (frame.f0 - wave.pitch) * mix;
        wave.level += (frame.env - wave.level) * mix;
        return null;
      }
      if (time - wave.start > .86) return null;
      const pitch = frame.f0 / wave.pitch, gain = frame.env / wave.level;
      wave.lift = pitch > 1.14 && pitch < 1.75 && gain > .93 ? wave.lift + dt : 0;
      wave.fall = pitch < .95 && pitch > .64 && gain < .87 ? wave.fall + dt : 0;
      return wave.lift >= .09 ? 'up' : wave.fall >= .10 ? 'down' : null;
    }
    // Laughs and exclamations are events from the face timeline. A syllable
    // embedded in a longer word, a quotation or an explanation is not a beat.
    function openingBeat(plan) {
      const text = plan.s.text;
      const sound = plan.ev?.find(e => e.i === 0 && e.n);
      if (!sound) return null;
      let end = sound.n;
      const syllable = text.slice(0, end).toLowerCase();
      while (end < text.length && syllable.includes(text[end].toLowerCase())) end++;
      const tail = text.slice(end);
      if (tail && !/^[，,、。.!！?？…~～\s]/u.test(tail)) return null;
      if (mentioned(tail)) return null;
      return sound.kind;
    }
    function gestureFor(plan, audio, frame, turn, time, softer, tone) {
      const text = plan.s.text, d = plan.dims;
      if (!d || negative(d) || turn.direction || d.doubt > .4 || d.sleepy > .4 ||
          /[\uE000\uE002()（）「」“"«*【】\[\]]/u.test(text)) return null;
      if (frame && !frame.voiced) return null;
      const length = plan.s.est;
      const beat = turn.opening;
      const question = d.curious > .15 || /[?？؟]/u.test(text);
      const voiced = audio && frame?.voiced && frame.f0 > 0 && !audio.paused && !(audio.silentFor > .18);
      // Expression, timing and prosody are independent evidence. No new
      // language-specific trigger words or extra inference pass are needed.
      if (beat === 'laugh' && d.amuse > .45 && !question && d.hesitant < .3 && length < 3.2) {
        return { kind: 'giggle', natural: true };
      }
      if (beat === 'cheer' && d.joy >= .45 && d.excite >= .45 && !question && length < 2.7) {
        return { kind: 'giggle', natural: true, weight: .84 };
      }
      if (length >= 2.7 || time - turn.started >= 3.1) return null;
      if (beat === 'startle' && d.surprise >= .45 && !question && d.excite >= .25) {
        return { kind: 'a', natural: true, weight: .64 };
      }
      const tentative = d.hesitant >= .3 && !d.amuse && !d.excite;
      if (d.shy > .5 && tentative && !question) return { kind: 'c', natural: true, weight: .74 };
      // softerBeat already requires multiple pitched samples. The confirming
      // frame may land on an unpitched consonant, especially at lower FPS.
      if (softer && !question && frame?.voiced && audio && !audio.paused && !(audio.silentFor > .18) &&
          !beat && d.excite < .25 && d.amuse < .15 && (d.joy > .42 || d.shy > .52) &&
          audio.nEnv >= 12 && audio.meanEnv > .12) return { kind: 'c', natural: true };
      if (!voiced) return null;
      if (question) {
        const call = turn.secondQuestion && turn.hello && time - turn.started < 1.9 && length < 2.1;
        if (call || beat === 'hesitate') return { kind: 'a', natural: true };
        if (tone === 'up' && d.surprise > .4) return { kind: 'a', natural: true, weight: .57 };
        return null;
      }
      // A tiny voiced acknowledgement or a quieter falling hesitation reads
      // as listening. A longer, hesitant remark should not pull her forward.
      if (beat === 'hesitate' && tentative && d.joy < .35 && d.shy < .3 &&
          (length < 1.08 || tone === 'down')) return { kind: 'b', natural: true, weight: .62 };
      // A soft, pitched acknowledgement with a falling tail can yield
      // the floor, including languages with no matching interjection.
      if (tone === 'down' && d.excite < .15 && d.surprise < .15 && d.amuse < .15 &&
          d.shy < .3 && d.joy < .35 && (length <= 1.12 || (tentative && length <= 1.85))) {
        return { kind: 'b', natural: true, weight: .41 };
      }
      if (tone === 'up' && d.joy > .45 && d.excite > .24 && d.hesitant < .3) {
        return { kind: 'giggle', natural: true, weight: .64 };
      }
      if (tone === 'down' && tentative && d.joy > .4 && length < 1.9) {
        return { kind: 'c', natural: true, weight: .58 };
      }
      return null;
    }
    function update(id, current, frame, finalSentence, atPenultimate) {
      if (dead) return;
      if ((waiting || active) && !allowed()) { cancel(); return; }
      const time = now();
      if (pendingTap) {
        pendingTap = false;
        if (!id && start({kind:['a','b','c'][tapIndex % 3]}, null, false, time)) tapIndex++;
      }
      listenForPause(id, time);
      const turn = id && turns.get(id);
      if (active?.release) {
        const { at, successor, cue } = active.release;
        const phase = (time - at) / .26;
        if (phase >= 0 && phase < 1 && (!id || id === successor) && available() &&
            !subdued(successor) && !overlay()) {
          const k = 1 - smooth(phase);
          const { near, side, bob = 0 } = active.shot;
          if (!motion.apply({near:near*k, side:side*k, bob:bob*k})) return stop();
          live = cue ? { ...cue, weight:cue.weight*k, voiced:false } : null;
          return;
        }
        stop();
      }
      if (active?.valid) {
        // Prerecorded speech may start without a mirrored text turn.
        // A new ordinary chat, input, loss of the route or a host veto wins.
        if (!validRoute(active.valid) || turn?.chat || active.draft && id) stop();
      } else if (id && active && active.id !== id) stop();
      const plan = face.plan;
      if (turn?.chat && !turn.spent && plan && plan.s === current && face.state === 'speaking') {
        if (!seenPlans.has(plan)) {
          seenPlans.add(plan);
          turn.started ??= time;
          turn.sentences++;
          turn.secondQuestion = turn.sentences === 2 && turn.shortQuestion;
          turn.breath = null;
          turn.key = explicit(plan.s.text);
          turn.opening = openingBeat(plan);
          turn.contour = null;
        }
        // The first syllable and the answer to a call are separate plans in
        // many languages. Carry one voiced interrogative beat into its immediate
        // neighbour only. A sentence ending in a question mark is not enough.
        if (turn.sentences === 1 && !finalSentence && frame?.voiced && frame.f0 > 0
            && plan.dims?.curious > .15 && !negative(plan.dims) && plan.s.est <= 1.05
            && !/[\uE000\uE002()（）]/u.test(plan.s.text)) turn.shortQuestion = true;
        const softer = softerBeat(turn, face.audio, frame, time);
        const tone = inflection(turn, frame, time);
        if (turn.shortQuestion && turn.sentences === 1 && (plan.dims?.joy > .42
            || plan.ev?.some(e => e.kind === 'hesitate' || e.kind === 'startle'))) turn.hello = true;
        // The second question can be over by the time the speech estimator
        // moves to it. Look one sentence ahead only in a complete, short pair.
        // This neither advances the lip-sync clock nor waits for another frame.
        if (atPenultimate && turn.sentences === 1 && turn.shortQuestion && !turn.direction
            && turn.pair == null) turn.pair = !!hasShortFollowup?.();
        const greeting = atPenultimate && turn.pair && turn.hello && frame?.voiced && frame.f0 > 0
          && !face.audio?.paused && time - turn.started < 1.1;
        // A pair of ordinary work questions is not a call for attention.
        // A startled, voiced question can also be followed by a short
        // statement. Do not require a second question mark for that beat.
        const startled = turn.sentences === 1 && !turn.direction && (atPenultimate || finalSentence)
          && !negative(plan.dims) && plan.dims?.curious > .15 && plan.dims.surprise > .35
          && plan.s.est < 1.65 && plan.ev?.some(e => e.kind === 'startle' && e.i === 0
            && /\p{L}/u.test(plan.s.text.slice(e.n)))
          && !/[\uE000\uE002()（）]/u.test(plan.s.text) && time - turn.started < 1.2
          && frame?.voiced && frame.f0 > 0 && frame.env > .095 && !face.audio?.paused;
        const g = turn.key || (greeting && { kind: 'a', natural: true })
          || (startled && { kind: 'a', natural: true, weight: .73 })
          || (finalSentence && gestureFor(plan, face.audio, frame, turn, time, softer, tone));
        if (g) {
          end(id);
          if (g.kind === 'aside' || !negative(plan.dims)) start(g, id, !!g.natural, time);
        }
      }
      if (!active) return;
      if (!available()) return stop();
      if (time - active.lastCheck > .15) {
        active.lastCheck = time;
        if (overlay()) return stop();
      }
      const { kind, at, dir } = active;
      // Return before the existing typing-to-idle transition (2.5 seconds).
      let elapsedTime = (time - at) * (active.draft ? 2.6 : 1);
      const chatting = !!active.id;
      // Give a voiced phrase a moment to finish before the shy look away.
      // Slow only the contact beat. A pause lets her move straight through.
      if (active.manner === 'bashful') {
        const contact = Math.max(0, Math.min(.75, elapsedTime - 1.08));
        const voiced = id === active.id && frame?.voiced && !face.audio?.paused;
        const delta = contact - (active.contact || 0);
        active.contact = contact;
        active.linger = (active.linger || 0) + (voiced ? Math.max(0, delta) * .56 : 0);
        elapsedTime -= active.linger;
      }
      if (elapsedTime < 0 || elapsedTime >= lengths[kind]) return stop();
      // The chat emotion can arrive after speech has started. Let the first
      // syllable breathe before leaning in. Never hold back audio or an explicit step.
      if (kind !== 'aside' && (subdued(active.id)
          || active.id && id === active.id && negative(plan?.dims))) return stop();
      const gentle = active.id && (kind === 'b' || kind === 'a' && active.natural);
      // Give a late serious mood a chance to veto the bounce, without
      // holding the voice, lip sync, or the actor's ordinary expression.
      const bounce = active.id && kind === 'giggle' && active.natural;
      const elapsed = gentle ? Math.max(0, Math.min(elapsedTime, (time - active.heardAt - .46) * 1.52))
        : bounce ? Math.max(0, Math.min(elapsedTime, (elapsedTime - .36) * 1.65)) : elapsedTime;
      if (active.story) {
        live = {beat:storyBeat(active.story, elapsed, dir), elapsed, voiced:!!frame?.voiced};
        return;
      }
      const shot = camera(kind, elapsed, dir);
      if (active.manner === 'soft') {
        shot.near *= .83;
        shot.side *= 1.34;
      }
      shot.near *= active.weight;
      shot.side *= active.weight;
      if (shot.bob) shot.bob *= active.weight;
      if (!motion.apply(shot)) return stop();
      active.shot = shot;
      live = kind === 'aside' || kind === 'giggle' || gentle && elapsed === 0 ? null
        : { variant: kind, elapsed, side: dir, weight: Math.sqrt(active.weight),
            chat: chatting, manner: active.manner, voiced: !!frame?.voiced && id === active.id };
    }
    function draw() {
      if (active?.story && !validRoute(active.valid)) return stop();
      if (live && face.enabled) {
        try { global.NekoPresence.apply(face, live); } catch (_) { stop(); }
      }
    }
    // A hidden host may not tick at all before the user comes back.
    function recheck() {
      if (!dead && !allowed()) cancel();
    }
    const settingsEvent = 'neko:settings-changed';
    function destroy() {
      if (dead) return;
      dead = true;
      clear();
      turns.clear();
      // A Cubism emitter can fail during a model switch. Unhook each
      // owner independently, including a partially constructed controller.
      for (const release of [
        () => global.document?.removeEventListener?.('visibilitychange', recheck),
        () => global.removeEventListener?.(settingsEvent, recheck),
        () => reduce?.removeEventListener?.('change', recheck),
        () => im.off?.('beforeModelUpdate', draw),
        () => motion.reset(),
        () => motion.destroy()
      ]) {
        try { release(); } catch (_) { /* Disposed by its owner. */ }
      }
    }
    try {
      global.document?.addEventListener?.('visibilitychange', recheck);
      global.addEventListener?.(settingsEvent, recheck);
      reduce?.addEventListener?.('change', recheck);
      im.on('beforeModelUpdate', draw);
    } catch (error) {
      destroy();
      throw error;
    }
    return {
      observe, planned, reserves, update, end, handoff, stop, cancel, typing, cancelSpeech, playIcebreakerReaction, playStoryReaction,
      tap() { if (!dead) pendingTap = true; },
      destroy
    };
  }
  global.NekoEveryday = Object.freeze({ create });
  if (typeof module !== 'undefined' && module.exports) module.exports = { camera, explicit, create };
})(typeof window !== 'undefined' ? window : globalThis);
