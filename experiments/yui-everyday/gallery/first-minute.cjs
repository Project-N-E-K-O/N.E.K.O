'use strict';
// Build from the original icebreaker options, real runtime examples and
// localized labels. The exported HTML only needs the adjacent video files.
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const read=file=>fs.readFileSync(path.join(__dirname,file),'utf8');
const load=file=>JSON.parse(read(file).replace(/^\uFEFF/,''));
const first=require('../runtime-proof/first-copy.cjs');
const live=require('../runtime-proof/movie/labels.cjs');
// The silent comparison shows the physical reaction. The voiced prototype
// below quotes the actual reply selected in the recorded branch.
const {explicit}=require('../../../static/live2d/face/neko-everyday.js');
const captions={
 "zh-CN":{
  "lead": "完成第 1 天教程后，如果有托盘提示，先关掉它。悠怡会小声问，她能坐在你身边的地毯上吗？",
  "first": "首日破冰",
  "meet": "座位命名",
  "live": "日常动作",
  "proto": "离线原型",
  "pick": "你说「过来坐」，她真往你身边挪了",
  "once": "首次聊到沙发时，点选一句或自己打字。应用认出你是在邀请她，还是提醒她别抓沙发，接上下一句后，你就能看出区别。恢复旧对话时不会补演。",
  "naming": "选一句回答，再给她在沙发上的位置取个名字。她会把名字缝在布牌上。本局结束就消失，不上传、不保存。",
  "question": "她怎么知道该靠近？",
  "origin": "片中用预设对白演示动作。平时可以问她「能让一让吗？」应用看她怎么回答，也会听她说话的语气。你照抄下面的台词不会直接触发，实际反应随对话而变。",
  "how": "在日常聊天里试试",
  "tap": "每隔 17 秒轻点一次",
  "tapBody": "等她说完，在没有自定义触摸动作的地方轻点一下。等 17 秒再试，有机会看到探身、侧耳、回望轮流出现。拖动或滚轮可以打断。",
  "gap": "两次动作之间",
  "gapBody": "动作写得明确时，间隔至少 2.5 秒。根据语气做出的反应至少隔 6 秒。两次侧耳至少隔 8 秒。",
  "enable": "没动的时候",
  "enableBody": "在支持的 Live2D 角色上打开下方开关。锁定、贴边探头、教程或剧场占用、系统减少动态效果时，先不演。",
  "back": "回放映页",
  "sample": "影片里的座位名",
  "open": "直接打开影片",
  "her": "她的回复",
  "silent": "静音对照",
  "real": "动作实测",
  "compare": "看看这两句",
  "prototypeNotice": "这是早期试播片。新版首日也能给沙发上的座位取名，台词以实机为准。",
  "motionTitle": "聊天里，她什么时候会动？",
  "motionLead": "试着叫她一声，或说「我有句话想告诉你」。应用会结合她的回复、声音和当前状态判断，一次回复至多触发一种动作。",
  "curious": "自动探身|她带着好奇短短地问一句，稍有迟疑或紧接着追问。应用检测到她在出声时，她可能探过身来看你。",
  "listening": "侧耳听|她说「我听着呢」时会偏偏头。你连续打字后停一停，她也可能侧耳等你。",
  "shy": "害羞凑近|她在角色扮演中写出「（凑近你）」，或说一句开心、害羞的短句，停顿后声音放轻，都可能让她悄悄靠近。",
  "aside": "给你让位|她自己明确说要挪开，才可能往旁边移几秒，再回到原处。",
  "giggle": "轻轻弹一下|她在回复的最后一句开头就笑出声，语气也轻快，身子可能跟着小幅弹动。",
  "watchCue": "看片段"
},
 "zh-TW":{
  "lead": "完成第 1 天教學，關掉系統匣提示後，悠怡才會小聲問，能不能坐在你身邊的地毯上。",
  "first": "首日破冰",
  "meet": "座位命名",
  "live": "日常動作",
  "proto": "離線原型",
  "pick": "你說「過來坐」，她真的往你身邊挪了",
  "once": "第一次聊到沙發時，點選一句或自己打字。應用程式辨識出你是在邀她坐下，還是提醒她別抓沙發，接上下一句後就看得出差別。恢復舊對話時不會補演。",
  "naming": "先選一句回答，再幫她在沙發上的位子取個名字。她會把名字縫在布牌上。只在這次體驗中顯示，不上傳、不儲存。",
  "question": "她怎麼知道該靠近？",
  "origin": "影片用預設對白示範動作。平常可以問她「可以讓一下嗎？」應用程式會看她怎麼回，也會聽她說話的語氣。照抄下方台詞不會直接觸發，反應會隨對話改變。",
  "how": "在平常聊天時試試",
  "tap": "每隔 17 秒輕點一次",
  "tapBody": "等她說完，在沒有自訂觸碰動作的地方輕點一下。等 17 秒再試，有機會看到探身、側耳、回望輪流出現。拖曳或滾動滾輪可以中斷。",
  "gap": "兩次動作之間",
  "gapBody": "動作寫得明確時，間隔至少 2.5 秒。根據語氣做出的反應至少隔 6 秒。兩次側耳至少隔 8 秒。",
  "enable": "沒動的時候",
  "enableBody": "使用支援的 Live2D 角色，打開下方開關。鎖定、貼邊探頭、教學或劇場進行中、系統減少動態效果時，會先暫停。",
  "back": "回放映頁",
  "sample": "影片裡的座位名",
  "open": "直接開啟影片",
  "her": "她的回覆",
  "silent": "靜音比較",
  "real": "動作實測",
  "compare": "聽聽這兩句",
  "prototypeNotice": "這是早期試播片。新版首日也能為沙發上的座位取名，台詞以實機為準。",
  "motionTitle": "聊天時，她什麼時候會動？",
  "motionLead": "試著叫她一聲，或說「我有句話想跟你說」。應用程式會根據她的回覆、聲音和當下狀態判斷，每次回覆最多觸發一種動作。",
  "curious": "主動探身|她好奇地問了一句短短的話，略帶遲疑或接著追問。偵測到她在出聲時，她可能探過身來看你。",
  "listening": "側耳聽|她說「我聽著呢」時會偏偏頭。你連續打字後停一下，她也可能側耳等你。",
  "shy": "害羞靠近|她在角色扮演裡寫出「（湊近你）」，或開心、害羞地說一句短句，停頓後聲音放輕，都可能讓她悄悄靠近。",
  "aside": "讓個位置|她自己明確說要挪開，才可能移到旁邊幾秒，再回到原位。",
  "giggle": "輕輕彈一下|她在回覆的最後一句一開頭就笑了，語氣也輕快，身體可能跟著輕輕彈動。",
  "watchCue": "看片段"
},
 "en":{
  "lead": "After you finish the Day 1 tutorial and close the tray tip, Youyi asks if she can sit beside you on the rug.",
  "first": "Day 1",
  "meet": "Name her seat",
  "live": "Everyday gestures",
  "proto": "Offline prototype",
  "pick": "You invite her over. She actually scoots closer.",
  "once": "In the first chat, pick a reply or type your own. If the app recognizes an invitation or a warning about claws, watch how she moves as she answers. Resuming an old chat won’t replay it.",
  "naming": "Choose a reply, then name her spot on the couch. She stitches the name onto a cloth tag. It stays in this session only, with no upload or save.",
  "question": "When does she lean in?",
  "origin": "The video uses scripted replies. In a real chat, try asking her to move over. The app checks her reply and how she says it. Pasting her lines won’t trigger a gesture, and her response can vary.",
  "how": "Try it in everyday chat",
  "tap": "One tap every 17 seconds",
  "tapBody": "Wait until she’s quiet. Tap once where no custom touch action is set. Wait 17 seconds before trying again. You may see her lean in, tilt an ear, then look back. Drag or scroll to interrupt.",
  "gap": "Give her a moment",
  "gapBody": "Allow 2.5 seconds between deliberate gestures. A reaction to her tone needs 6 seconds. Ear tilts are at least 8 seconds apart.",
  "enable": "If she stays still",
  "enableBody": "Turn on the setting below for a supported Live2D model. Locking, peeking from the edge, tutorials, theater mode and reduced motion can pause these gestures.",
  "back": "Back to screenings",
  "sample": "Seat name in the film",
  "open": "Open video file",
  "her": "Her reply",
  "silent": "Silent comparison",
  "real": "Motion test",
  "compare": "Watch the two replies",
  "prototypeNotice": "This is an early recording. Day 1 now lets you name her spot on the sofa. The lines in the app may differ.",
  "motionTitle": "What makes her move in chat?",
  "motionLead": "Try calling her name or saying “I’ve got something to tell you.” The app checks her reply, voice and current activity. Each reply can trigger at most one gesture.",
  "curious": "Curious lean|A short, curious question with a little hesitation or a quick follow-up can bring her closer when the app detects her voice.",
  "listening": "Listening|She may tilt an ear when she says “I’m listening” or when you pause after typing for a while.",
  "shy": "Shy approach|She may write “(I lean in)” while role-playing, or pause and soften her voice during a brief happy or shy reply. Either can bring her closer.",
  "aside": "Making room|She needs to say she’ll move aside. Then she may shift over for a few seconds and return to her spot.",
  "giggle": "A little bounce|If her last sentence starts with a laugh and sounds playful, her shoulders may bounce along.",
  "watchCue": "Watch clip"
},
 "ja":{
  "lead": "1日目のチュートリアルを終えてトレイの案内を閉じると、ユーイが「あなたの近くのラグに座ってもいい？」と聞いてきます。",
  "first": "初日の会話",
  "meet": "席の名前",
  "live": "普段のしぐさ",
  "proto": "オフライン試作版",
  "pick": "「こっちにおいで」で、本当に隣へ",
  "once": "初日の会話では、返事を選ぶか自分で入力します。ソファに誘ったのか、引っかかないでと頼んだのかをアプリが読み取り、次のセリフでしぐさが変わります。再開時には繰り返しません。",
  "naming": "返事を選んだら、ソファのユーイの席に名前をつけてみて。布のタグにその名前を縫いつけてくれます。名前は今回だけのもので、送信も保存もしません。",
  "question": "どんなときに近づくの？",
  "origin": "動画は用意したセリフでの実演です。普段は「少しよけてくれる？」と聞いてみてください。アプリはユーイの返事と声を見て判断します。下のセリフをそのまま入力しても動作は指定できません。",
  "how": "いつもの会話で試すには",
  "tap": "17秒おきに1回クリック",
  "tapBody": "話し終えたらタッチ動作を設定していない場所を1回クリック。次は17秒待ちましょう。身を乗り出す、耳を傾ける、見つめ返すといった反応が順に出ることがあります。ドラッグやホイール操作で中断できます。",
  "gap": "次のしぐさまで",
  "gapBody": "明確なしぐさの間隔は最短2.5秒。声の調子に合わせた反応には6秒、次に耳を傾けるまでには8秒以上の間隔が必要です。",
  "enable": "動かないときは",
  "enableBody": "対応するLive2Dモデルで下の設定をオンにします。ロック中、画面端からのぞいている間、チュートリアル中、劇場の上演中、OSの視差効果を減らす設定では動きを控えます。",
  "back": "上映室へ戻る",
  "sample": "映像でつけた名前",
  "open": "動画を直接開く",
  "her": "ユーイの返事",
  "silent": "音声なしで比較",
  "real": "動作テスト",
  "compare": "2つの返事を比べる",
  "prototypeNotice": "初期の試作映像です。今は初日にもソファの席に名前を付けられます。アプリではセリフが異なる場合があります。",
  "motionTitle": "どんな返事で動くの？",
  "motionLead": "名前を呼んだり「ちょっと話があるんだ」と伝えたりしてみて。アプリはユーイの返事や声、そのときの状態を見て判断します。動作は返事1回につき最大1つです。",
  "curious": "身を乗り出す|興味を示す短い質問で、少しためらったり続けて聞き返したりしたとき。声も検出されると、身を乗り出すことがあります。",
  "listening": "耳を傾ける|「聞いてるよ」と答えたときや、しばらく入力して手を止めたときに、耳を傾けることがあります。",
  "shy": "照れながら近づく|お芝居の中でユーイが「（そっと近づく）」と書いたり、照れたり喜んだりしながら短い一言の途中でひと呼吸置き、声を落としたりすると、そっと近づくことがあります。",
  "aside": "場所を空ける|ユーイ自身が横によけると伝えたときだけ、数秒間横へ移動して元に戻ることがあります。",
  "giggle": "小さく弾む|返事の最後の文が笑い声から始まり、楽しそうなときは、体も軽く弾むことがあります。",
  "watchCue": "映像を見る"
},
 "ko":{
  "lead": "첫날 튜토리얼을 끝내고 트레이 안내를 닫으면 유이가 곁에 있는 러그에 앉아도 되는지 조심스레 물어봐요.",
  "first": "첫날 대화",
  "meet": "자리 이름",
  "live": "평소 동작",
  "proto": "오프라인 체험판",
  "pick": "옆에 앉으라고 하니 정말 다가와요",
  "once": "첫날엔 답을 고르거나 직접 입력해요. 앱이 소파에 초대한 건지, 긁지 말라고 당부한 건지 알아들으면 유이가 대답할 때 동작이 달라져요. 지난 대화를 이어 할 때는 반복하지 않아요.",
  "naming": "답을 고른 뒤 유이의 소파 자리에 이름을 붙여 보세요. 유이가 천으로 된 이름표에 수를 놓아 줘요. 이름은 이번 체험에서만 보이며 업로드하거나 저장하지 않아요.",
  "question": "언제 가까이 다가올까요?",
  "origin": "영상은 미리 정한 대사로 시연해요. 평소에는 살짝 비켜 줄 수 있는지 물어보세요. 앱이 유이의 답변과 말투를 살펴봐요. 아래 대사를 그대로 입력해도 동작이 정해지지는 않아요.",
  "how": "평소 대화에서 해 보세요",
  "tap": "17초마다 한 번씩",
  "tapBody": "말을 마치면 별도 터치 동작이 없는 곳을 한 번 누르세요. 다음에는 17초를 기다려요. 몸을 기울이고, 귀를 기울이고, 다시 눈을 맞추는 반응을 차례로 볼 수도 있어요. 드래그하거나 휠을 돌리면 중단돼요.",
  "gap": "다음 동작까지",
  "gapBody": "직접 표현한 동작은 최소 2.5초, 말투에 따른 반응은 최소 6초 간격으로 나와요. 귀를 기울이는 동작은 최소 8초 간격이에요.",
  "enable": "가만히 있을 때",
  "enableBody": "지원하는 Live2D 모델에서 아래 설정을 켜세요. 잠금, 화면 가장자리에서 엿보기, 튜토리얼, 극장 공연, 시스템의 동작 줄이기 설정이 우선해요.",
  "back": "상영관으로",
  "sample": "영상 속 자리 이름",
  "open": "영상 파일 열기",
  "her": "유이의 답변",
  "silent": "무음 비교",
  "real": "동작 테스트",
  "compare": "두 답변 비교",
  "prototypeNotice": "초기 시연 영상이에요. 지금은 첫날에도 소파 자리에 이름을 붙일 수 있어요. 실제 앱의 대사는 다를 수 있어요.",
  "motionTitle": "대화 중엔 언제 움직일까요?",
  "motionLead": "이름을 부르거나 할 말이 있다고 해 보세요. 앱은 유이의 답변과 목소리, 현재 상태를 살펴봐요. 한 번의 답변에 동작은 최대 하나예요.",
  "curious": "호기심에 다가오기|궁금해하며 잠깐 머뭇거리거나 짧은 질문을 이어 할 때, 유이의 목소리가 감지되면 몸을 앞으로 기울일 수 있어요.",
  "listening": "귀 기울이기|‘듣고 있어’라고 답할 때나 한참 글을 쓰다가 잠깐 멈추면 귀를 기울이기도 해요.",
  "shy": "수줍게 다가오기|유이가 역할극에서 ‘(귓가에 다가간다)’라고 적거나, 기쁘거나 수줍은 짧은 말 도중 잠시 쉬고 목소리를 낮추면 살짝 다가올 수 있어요.",
  "aside": "자리 비켜 주기|유이가 직접 비키겠다고 말했을 때만 잠깐 옆으로 움직였다가 몇 초 뒤에 돌아올 수 있어요.",
  "giggle": "살짝 통통|답변의 마지막 문장을 웃음으로 시작하고 말투도 즐거우면 몸이 살짝 들썩일 수 있어요.",
  "watchCue": "장면 보기"
},
 "es":{
  "lead": "Al terminar el tutorial del primer día y cerrar el aviso de la bandeja del sistema, Youyi te pregunta si puede sentarse en la alfombra a tu lado.",
  "first": "Primer día",
  "meet": "Su asiento",
  "live": "Gestos diarios",
  "proto": "Prototipo sin conexión",
  "pick": "La invitas y se acerca de verdad",
  "once": "En la primera charla, elige o escribe tu respuesta. Si la aplicación reconoce que la invitas al sofá o le pides que no lo arañe, fíjate en cómo se mueve al contestar. El gesto no se repite al retomar la charla.",
  "naming": "Elige una respuesta y ponle nombre a su rincón del sofá. Ella lo borda en una etiqueta de tela. Solo aparece durante esta sesión. No se envía ni se guarda.",
  "question": "¿Cuándo se acerca?",
  "origin": "El vídeo usa diálogos preparados. En el chat, prueba a pedirle que se aparte. La aplicación tiene en cuenta la respuesta de Youyi y su tono. Copiar sus frases no provoca el gesto.",
  "how": "Pruébalo en el chat",
  "tap": "Un toque cada 17 segundos",
  "tapBody": "Cuando se calle, toca una zona sin acciones personalizadas. Espera 17 segundos antes de volver a tocar. Puede asomarse, inclinar la cabeza y devolverte la mirada por turnos. Arrastra o usa la rueda para interrumpirla.",
  "gap": "Tiempo entre gestos",
  "gapBody": "Los gestos explícitos necesitan al menos 2,5 segundos de pausa. Las reacciones al tono de voz requieren 6 segundos. Entre dos gestos de escucha pasan al menos 8 segundos.",
  "enable": "Si se queda quieta",
  "enableBody": "Activa la opción de abajo con un modelo Live2D compatible. El bloqueo, asomarse por el borde, el tutorial, el teatro o el ajuste de movimiento reducido pueden impedir los gestos.",
  "back": "Volver a la sala",
  "sample": "Nombre en el vídeo",
  "open": "Abrir vídeo",
  "her": "Su respuesta",
  "silent": "Comparación sin sonido",
  "real": "Prueba de gestos",
  "compare": "Comparar las dos respuestas",
  "prototypeNotice": "Es una grabación de prueba. Ahora también puedes ponerle nombre a su sitio en el sofá el primer día. Las frases pueden variar en la aplicación.",
  "motionTitle": "¿Qué la hace moverse al hablar?",
  "motionLead": "Prueba a llamarla por su nombre o dile «Tengo algo que contarte». La aplicación evalúa su respuesta, su voz y lo que está haciendo. Cada respuesta puede provocar un solo gesto como máximo.",
  "curious": "Se asoma con curiosidad|Si hace una pregunta breve con cierta duda o enseguida hace otra, puede asomarse cuando la aplicación detecte su voz.",
  "listening": "Agudiza el oído|Puede inclinar la cabeza al decir «Te escucho» o cuando haces una pausa después de escribir un rato.",
  "shy": "Se acerca con timidez|Puede acercarse si escribe «(Me acerco a ti)» mientras interpreta una escena, o si hace una pausa y baja la voz en una frase breve, alegre o tímida.",
  "aside": "Te deja sitio|Solo si ella misma dice que va a apartarse, puede moverse a un lado unos segundos y volver a su sitio.",
  "giggle": "Da un saltito|Si su última frase empieza con una risita y suena juguetona, puede dar un pequeño bote al reírse.",
  "watchCue": "Ver escena"
},
 "pt":{
  "lead": "Depois que você conclui o tutorial do primeiro dia e fecha a dica da bandeja do sistema, Youyi pergunta se pode sentar no tapete ao seu lado.",
  "first": "Primeiro dia",
  "meet": "O cantinho dela",
  "live": "Gestos do dia a dia",
  "proto": "Protótipo offline",
  "pick": "Você chama e ela chega mais perto",
  "once": "Na primeira conversa, escolha ou digite uma resposta. Se o aplicativo entender o convite para o sofá ou o pedido para não arranhar, repare em como ela se mexe ao responder. Retomar o papo não repete o gesto.",
  "naming": "Escolha uma resposta e dê um nome ao cantinho dela no sofá. Ela borda o nome numa etiqueta de tecido. Ele só aparece nesta sessão, sem envio nem gravação.",
  "question": "Quando ela se aproxima?",
  "origin": "O vídeo usa falas preparadas. No bate-papo, experimente pedir que ela dê licença. O aplicativo leva em conta a resposta da Youyi e o tom da voz dela. Copiar as falas abaixo não provoca o gesto.",
  "how": "Experimente no bate-papo",
  "tap": "Um toque a cada 17 segundos",
  "tapBody": "Quando ela terminar de falar, toque uma vez numa área sem ação personalizada. Espere 17 segundos para tentar de novo. Ela pode se inclinar, virar a orelha e retribuir o olhar, nessa ordem. Arraste ou use a roda do mouse para interromper.",
  "gap": "Entre um gesto e outro",
  "gapBody": "Os gestos explícitos têm um intervalo mínimo de 2,5 segundos. As reações ao tom de voz precisam de 6 segundos. Entre dois gestos de escuta, são pelo menos 8 segundos.",
  "enable": "Se ela ficar parada",
  "enableBody": "Ative a opção abaixo com um modelo Live2D compatível. Bloqueio, espiar pela borda, tutorial, teatro e a opção de reduzir movimento podem pausar esses gestos.",
  "back": "Voltar à sala",
  "sample": "Nome usado no vídeo",
  "open": "Abrir vídeo",
  "her": "Resposta dela",
  "silent": "Comparação sem som",
  "real": "Teste de gestos",
  "compare": "Comparar respostas",
  "prototypeNotice": "Esta é uma gravação de teste. Agora você também pode dar um nome ao lugar dela no sofá no primeiro dia. As falas podem variar no aplicativo.",
  "motionTitle": "O que faz a Youyi se mexer?",
  "motionLead": "Chame pelo nome ou diga “Tenho uma coisa pra te contar”. O aplicativo avalia o que ela responde, a voz e o que ela está fazendo. Cada resposta pode gerar no máximo um gesto.",
  "curious": "Curiosa, ela se inclina|Se fizer uma pergunta curta com uma hesitação ou emendar outra pergunta, ela pode se inclinar quando o aplicativo detectar a voz dela.",
  "listening": "Atenção ao ouvir|Ela pode inclinar a cabeça quando diz “Tô te ouvindo” ou quando você faz uma pausa depois de digitar um pouco.",
  "shy": "Chega mais perto, tímida|Ela pode se aproximar ao escrever “(Me aproximo de você)” numa cena ou se fizer uma pausa e baixar a voz numa fala curta, alegre ou tímida.",
  "aside": "Dá espaço|Só quando a própria Youyi diz que vai dar licença, ela pode se mover para o lado por alguns segundos e depois voltar.",
  "giggle": "Dá um pulinho|Se a última frase da resposta começa com uma risadinha e soa divertida, ela pode dar um pulinho junto com a risada.",
  "watchCue": "Ver trecho"
},
 "ru":{
  "lead": "Когда ты закончишь обучение первого дня и закроешь подсказку в трее, Юи спросит, можно ли сесть на коврик рядом с тобой.",
  "first": "Первый день",
  "meet": "Имя для места",
  "live": "Жесты в чате",
  "proto": "Офлайн-прототип",
  "pick": "Ты зовёшь её на диван, и она придвигается",
  "once": "В первой беседе выбери ответ или напиши свой. Если приложение распознает приглашение на диван или просьбу не царапать его, посмотри, как Юи двигается в ответ. После возобновления чата жест не повторится.",
  "naming": "Выбери ответ и придумай название для её места на диване. Юи вышьет его на тканевой бирке. Оно видно только в этой сцене, никуда не отправляется и не сохраняется.",
  "question": "Когда она наклонится ближе?",
  "origin": "Реплики в ролике заданы заранее. В обычном чате попробуй попросить Юи подвинуться. Приложение учитывает её ответ и интонацию. Копировать её реплики для запуска жеста бесполезно.",
  "how": "Попробуй в обычном чате",
  "tap": "Одно нажатие каждые 17 секунд",
  "tapBody": "Когда Юи договорит, нажми там, где нет своего действия на касание. До следующего нажатия подожди 17 секунд. Юи может по очереди наклониться к тебе, прислушаться и встретиться с тобой взглядом. Перетаскивание или прокрутка прервут жест.",
  "gap": "Пауза между жестами",
  "gapBody": "Между явно описанными жестами проходит не менее 2,5 секунды. Для реакции на интонацию нужна пауза в 6 секунд. Юи прислушивается не чаще раза в 8 секунд.",
  "enable": "Если она не двигается",
  "enableBody": "Включи настройку ниже для совместимой модели Live2D. Блокировка, выглядывание из-за края экрана, обучение, спектакль и системная настройка уменьшения движения могут приостановить жесты.",
  "back": "Назад в кинозал",
  "sample": "Название в ролике",
  "open": "Открыть видео",
  "her": "Её ответ",
  "silent": "Сравнение без звука",
  "real": "Проверка жестов",
  "compare": "Сравнить ответы",
  "prototypeNotice": "Это ранняя запись. Теперь и в первый день можно дать название её месту на диване. Реплики в приложении могут отличаться.",
  "motionTitle": "Когда Юи двигается в чате?",
  "motionLead": "Позови её по имени или скажи «Хочу тебе кое-что рассказать». Приложение учитывает её ответ, голос и то, чем она сейчас занята. На один ответ приходится не больше одного жеста.",
  "curious": "Любопытство|Юи задаёт короткий вопрос, чуть запнувшись или тут же переспросив. Если приложение распознаёт её голос, она может податься вперёд.",
  "listening": "Прислушивается|Юи может склонить голову, когда говорит «Я слушаю» или когда ты ненадолго перестаёшь печатать.",
  "shy": "Смущённо приближается|Юи может приблизиться, если во время сценки напишет «(Наклоняюсь к тебе)» или после паузы понизит голос в короткой радостной или смущённой реплике.",
  "aside": "Освобождает место|Только когда Юи сама говорит, что подвинется, она может отойти в сторону на несколько секунд, а потом вернуться.",
  "giggle": "Слегка подпрыгивает|Если последняя фраза в ответе начинается со смешка и звучит весело, Юи может слегка подпрыгнуть в такт смеху.",
  "watchCue": "К ролику"
}
};
function dictionary(lang){
 const labels=captions[lang];
 assert.deepEqual(Object.keys(labels),Object.keys(captions['zh-CN']),lang+' guide copy');
 for(const k of ['curious','listening','shy','aside','giggle'])assert.equal(labels[k].split('|').length,2);
 const {languages,labels:g}=load('i18n/'+lang+'.json');
 const {ui,name,voice}=load('../locales/'+lang+'.json');
 const loc=load('../../../static/locales/'+lang+'.json');
 const page=loc.avatarMenu.settings;
 const script=load('../../../static/tutorial/icebreaker/locales/'+lang+'.json');
 const motion=live[lang];
 const examples=[motion.aside,voice[4],motion.lean.trim()];
 assert.deepEqual(examples.map(v=>explicit(v)?.kind),['aside','b','c']);
 const quote=voice[1603].split('|').join(['zh-CN','zh-TW','ja'].includes(lang)?'':' ');
 const row={...labels,languages,name,seat:ui.seat,write:ui.write,writeNote:ui.writeNote,seatHint:ui.seatHint,
   request:ui.no,quote,
   meetStart:ui.meetStart,seatSample:ui.sample,missing:g.missing,retry:g.retry,language:g.chooseLang,
   scene:g.scenes,play:g.playFilm,menu:[loc.buttons.settings,page.nav.avatar,page.avatar.expressionGroup,page.avatar.presence],
   replies:['A','B'].map(k=>script['day1.1.options.'+k]),reaction:first[lang].reaction,
   moves:motion.titles,note:motion.note,examples};
 for(const value of Object.values(row))assert(value,lang);
 require('./check-copy.cjs')(row,lang+' first-minute');
 if(!['zh-CN','zh-TW','ja'].includes(lang))assert(!/\p{Script=Han}/u.test(JSON.stringify(row)),lang);
 return row;
}
const data=Object.fromEntries(Object.keys(captions).map(code=>[code,dictionary(code)]));
const table=JSON.stringify(data).replaceAll('<','\\u003c');

const html=String.raw`<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light">
<title>N.E.K.O.</title>
<link rel="icon" href="data:,">
<style>
:root{--paper:#f6f1e7;--ink:#263e4e;--sub:#536a72;--accent:#a54822;--teal:#20566a;--rule:#dacdb9;--warm:#fffbf3;--radius:16px;--title:"STSong","Songti SC","Noto Serif SC","SimSun",serif}
*{box-sizing:border-box}
body{margin:0;background:var(--paper);color:var(--ink);font:16px/1.65 "Microsoft YaHei UI","PingFang SC","Noto Sans CJK SC",system-ui,sans-serif;overflow-wrap:anywhere}
h1,h2,h3,p,figure{margin:0}
button,select,a{font:inherit;color:inherit;touch-action:manipulation;cursor:pointer}
button,select{border:0;background:none;padding:0}
button,a{display:inline-flex;align-items:center;justify-content:center;gap:.6em;text-decoration:none}
:where(button,a,select):focus-visible{outline:3px solid #e89d50;outline-offset:3px}
[hidden]{display:none!important}
svg{fill:none;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round;flex:none;width:1.2em;height:1.2em}
main{width:min(92%,1192px);margin:auto;padding-bottom:32px}
.sky{height:clamp(390px,36vw,470px);background:#172e3d;position:absolute;inset:0 0 auto;z-index:-1}
#platform{width:100%;height:100%;display:block}
nav,footer{display:flex;justify-content:space-between;align-items:center;gap:12px;min-height:66px;color:var(--warm);font-size:14px}
.back{font-weight:600;min-height:42px}
.back:hover,.file:hover{text-decoration:underline;text-underline-offset:4px}
.locale{display:flex;align-items:center;position:relative;gap:8px;background:#122d3b8f;color:white;border:1px solid #c7d6df6b;border-radius:28px}
.locale svg{position:absolute;left:15px;pointer-events:none}
select{max-width:215px;padding:.54em 15px .54em 40px;min-height:42px;border-radius:28px}
option{color:var(--ink);background:#fffcf3}
header{display:flex;align-items:center;gap:24px;color:var(--warm);padding:13px 0 30px;text-shadow:0 2px 4px #142934}
#lamp{width:clamp(120px,12vw,168px);height:auto;flex:none;margin-left:-14px}
.copy{flex:1;max-width:685px}
.cap{font-size:13px;font-weight:650;letter-spacing:.13em;color:#ffdda8}
h1,h2{font-family:var(--title);text-wrap:balance}
h1{font-size:clamp(32px,3.6vw,48px);line-height:1.22;margin:.13em 0 .23em}
#lead{line-height:1.62;color:#f6f3eb;font-size:16px;text-wrap:pretty}
.cta{padding:12px 20px;font-size:16px;background:var(--teal);color:white;border-radius:11px;font-weight:650;text-align:center;line-height:1.35}
.cta:hover{background:#124254}
#try{margin-left:auto;flex-direction:column;gap:3px;align-items:flex-start;text-align:left;max-width:275px;text-shadow:none;background:#ffe1ad;color:#1f3c4b;box-shadow:0 4px 19px #0d233866}
#try:hover{background:#ffedcb}
#try small{font-size:12px;letter-spacing:.04em;font-weight:550;color:#774722}
#try span{display:inline-flex;align-items:center;gap:10px}
#features{background:var(--warm);border-radius:18px;box-shadow:0 9px 26px #26374414,0 0 0 1px #372b1812;overflow:hidden}
#tabs{background:#f3ead9;display:grid;grid-template-columns:repeat(3,1fr);border-bottom:1px solid var(--rule)}
#tabs button{padding:15px 10px;font-size:16px;line-height:1.3;min-height:62px;border-bottom:3px solid transparent;font-weight:630;transition:background .15s}
#tabs button+button{border-left:1px solid var(--rule)}
#tabs button:hover{background:#f9f3e9}
#tabs button[aria-pressed=true]{background:var(--warm);border-bottom-color:var(--accent);color:var(--accent)}
#tabs b{font:normal 22px/1 Georgia,serif;color:var(--accent);margin-right:3px}
.watch{display:grid;grid-template-columns:minmax(0,1.62fr) minmax(330px,1fr);align-items:start;gap:clamp(20px,2.25vw,34px);padding:clamp(19px,2.2vw,29px)}
.player{position:relative;background:#d8e6ed;aspect-ratio:16/9;border-radius:12px;overflow:hidden}
video{width:100%;height:100%;display:block}
#bigPlay{position:absolute;inset:0;width:100%;height:100%;color:#fffaf0;align-items:end;justify-content:end;padding:3%}
#bigPlay:focus-visible{outline-offset:-4px}
#bigPlay svg{width:52px;height:52px;padding:15px 13px 15px 16px;fill:currentColor;stroke:none;background:#173f52ed;box-shadow:0 2px 12px #05243329;border-radius:50%}
#bigPlay:hover svg{background:var(--accent)}
#failed{position:absolute;inset:0;background:#243e50;color:white;display:flex;align-items:center;justify-content:center;padding:14px;text-align:center;gap:5px;flex-direction:column}
#retry{color:#ffdf99;text-decoration:underline}
figcaption{display:flex;align-items:center;flex-wrap:wrap;gap:5px 12px;font-size:14px;color:var(--sub);padding-top:10px}
#kind{font-weight:650;color:var(--teal)}
#clock{font-variant-numeric:tabular-nums}
.file{margin-left:auto;min-height:34px;color:var(--teal);font-weight:620}
h2{font-size:clamp(24px,2.2vw,31px);line-height:1.3}
#hint{font-size:15px;line-height:1.66;margin-top:12px;color:var(--sub)}
#actions{display:grid;gap:8px;margin-top:17px}
#actions button{display:grid;grid-template-columns:34px 1fr;gap:11px;justify-content:flex-start;padding:12px;border:1px solid var(--rule);text-align:left;border-radius:11px;color:var(--ink);background:#fffff9;line-height:1.44}
#actions button:hover,#actions button.on{border-color:#438096;background:#eff7f6}
#actions button.on b{background:var(--teal);color:white}
#actions b{display:flex;width:33px;height:33px;align-items:center;justify-content:center;border-radius:50%;background:#f9e6c9;color:#90431f;font-size:15px}
#actions em{font-style:normal;font-size:14px;display:block;margin-top:4px;color:var(--teal);font-weight:625}
#actions .line{font-size:15px}
#actions .cue{grid-template-columns:44px 1fr;padding:7px 11px}
#actions .cue time{font-size:14px;letter-spacing:.02em;color:var(--accent);font-weight:640;font-variant-numeric:tabular-nums}
#actions .cue em{margin-top:1px}
#actions .prompt{padding:11px 16px 13px;border:1px dashed #b59a7a;background:#f5eddd;border-radius:9px;color:var(--teal)}
#actions .prompt small{display:block;color:var(--sub)}
#actions .prompt strong{font-size:22px;font-family:var(--title);font-weight:700}
#actions .exchange{display:grid;gap:5px;padding:0 0 2px;font-size:14px;line-height:1.5}
#actions .exchange p{justify-self:end;padding:6px 12px;background:#e7f1f3;border-radius:10px 10px 2px}
#actions .exchange strong{justify-self:start;padding:6px 12px;background:#f8eddc;color:#794625;border-radius:10px 10px 10px 2px}
#actions .write{font-size:14px;color:var(--sub)}
#how{padding:36px 4px 0}
#how h2{margin-bottom:18px}
#howGrid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:26px}
article{border-top:2px solid #86a1a6;padding:14px 0}
article h3{font-size:17px;line-height:1.42;margin-bottom:6px;color:var(--teal)}
article p{font-size:15px;line-height:1.74;color:var(--sub)}
#path{font-size:14px;font-weight:630;color:var(--ink);margin-top:7px}
#path span{color:var(--accent);padding:0 .36em}
#prototype{font-size:14px;line-height:1.6;background:#f7efdf;color:#754224;border-left:3px solid #c08459;margin:11px 0 0;padding:9px 13px}
#motions{padding:24px clamp(16px,2.45vw,36px) 8px;background:var(--warm);border-radius:17px;border:1px solid var(--rule);margin-top:16px}
#motionLead{font-size:15px;margin:8px 0 20px;color:var(--sub);max-width:76ch;text-wrap:pretty}
#cues{margin:0}
#cues .gesture{display:grid;grid-template-columns:minmax(140px,21%) 1fr 136px;align-items:center;gap:20px;border-top:1px solid var(--rule);padding:15px 0;font-size:15px}
#cues dt{font-weight:650;color:var(--teal)}
#cues dd{margin:0;text-wrap:pretty;line-height:1.68}
.watchCue{justify-self:end;line-height:1.35;min-height:40px;font-size:14px;font-weight:650;color:var(--teal);border-radius:9px;background:#e8f0ee;padding:8px 13px}
.watchCue:hover{background:#d5e6e4}
.watchCue svg{width:13px;fill:currentColor;stroke:none}
@media(min-width:796px) and (max-width:940px){#cues .gesture{grid-template-columns:150px 1fr 111px;gap:15px}}
@media(max-width:795px){
 #cues .gesture{grid-template-columns:1fr minmax(72px,38%);gap:7px 11px;row-gap:8px;padding:14px 0}
 #cues dt{grid-column:1}#cues dd{grid-row:2;grid-column:1/-1}
 #cues .jump{grid-row:1;grid-column:2;justify-self:end}
 #cues .watchCue{font-size:13px;min-height:39px;padding:7px 11px}
}
footer{color:var(--teal);margin-top:20px;border-top:1px solid var(--rule)}
footer a:last-child{font-weight:600;text-align:right}
:lang(ko){word-break:keep-all}
@media(max-width:940px){
 #lamp{width:103px}header{gap:14px}
 #try{max-width:211px;padding:11px 14px}
 .watch{grid-template-columns:minmax(0,1.25fr) minmax(308px,1fr);gap:19px}
 #howGrid{gap:19px}#actions button{padding:10px}
}
@media(max-width:795px){
 nav{min-height:62px}header{display:grid;grid-template-columns:auto 1fr;gap:10px;padding:7px 0 20px}
 #try{grid-column:1/-1;flex-direction:row;align-items:center;gap:13px;justify-content:space-between;margin:3px 0 0;max-width:none;width:100%;padding:10px 14px}
 #lead{font-size:15px;line-height:1.48}#lamp{width:106px;margin-left:-13px}
 .copy{max-width:none}.watch{grid-template-columns:minmax(0,1fr);gap:12px}
 #howGrid{grid-template-columns:1fr;gap:2px}#how{padding:30px 2px 0}
 #actions{margin-top:11px}#hint{font-size:15px;margin-top:9px}
}
@media(max-width:520px){
 main{width:94%}nav{font-size:13px;gap:6px;min-height:56px}
 .locale svg{left:9px}.locale select{max-width:155px;padding:7px 5px 7px 27px;font-size:13px}
 #lamp{width:81px;margin-left:-8px}header{gap:10px;padding-top:4px}
 .copy{display:contents}.cap{align-self:end;font-size:11px;grid-column:2;grid-row:1}
 #lamp{grid-row:1/3}h1{font-size:28px;grid-row:2;grid-column:2;align-self:start;margin:0}
 #lead{grid-column:1/-1;font-size:14px;padding:0 2px}#try{font-size:14px;padding:10px 12px}#try small{font-size:11px}
 .watch{padding:13px;gap:12px}#tabs button{font-size:13px;gap:4px;min-height:62px;padding:9px 5px 10px;flex-direction:column}#tabs b{font-size:16px;margin:0}
 #bigPlay svg{width:42px;height:42px;padding:11px 10px 11px 13px}
 figcaption{font-size:12px;padding-top:5px;gap:2px 7px}h2{font-size:23px}
 .file{min-height:34px}#how{padding-top:26px}footer{font-size:13px}
 .sky{height:405px}#actions .line{font-size:14px}#hint{font-size:14px}
}
</style>
</head>
<body>
<div class="sky" aria-hidden="true"><canvas id="platform"></canvas></div>
<main>
<nav>
 <a class="back" href="index.html"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M11 5l-7 7 7 7M4 12h16"/></svg><span data-label="back"></span></a>
 <div class="locale"><svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c-6 4-6 14 0 18M12 3c6 4 6 14 0 18"/></svg><select id="lang"></select></div>
</nav>
<header>
 <canvas id="lamp" width="392" height="320" aria-hidden="true"></canvas>
 <div class="copy"><p class="cap">N.E.K.O. &nbsp;·&nbsp; <span data-label="name"></span></p><h1 data-label="seat"></h1><p id="lead" data-label="lead"></p></div>
 <a id="try" class="cta stage" href="stage.html"><small data-label="proto"></small><span><span data-label="write"></span>
 <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12h14M13 6l6 6-6 6"/></svg></span></a>
</header>
<section id="features">
 <div id="tabs" role="group"></div>
 <div class="watch">
  <figure>
   <div class="player">
    <video id="movie" playsinline preload="auto"></video>
    <button type="button" id="bigPlay"><svg aria-hidden="true" viewBox="0 0 24 24"><path d="M5 3Q5 1 7 2L22 11Q23 12 22 13L7 22Q5 23 5 21Z"/></svg></button>
    <div id="failed" role="status" hidden><span data-label="missing"></span><button type="button" id="retry" data-label="retry"></button></div>
   </div>
   <figcaption><span id="kind"></span><span id="clock"></span><a class="file" id="open" href="clips/zh-CN-first.mp4" data-label="open"></a></figcaption>
  </figure>
  <div><h2 id="topic" aria-live="polite"></h2><p id="hint"></p><p id="prototype" data-label="prototypeNotice" hidden></p><div id="actions"></div></div>
 </div>
</section>
<section id="how">
 <h2 data-label="how"></h2>
 <div id="howGrid">
 <article><h3 data-label="tap"></h3><p data-label="tapBody"></p></article>
 <article><h3 data-label="gap"></h3><p data-label="gapBody"></p></article>
 <article><h3 data-label="enable"></h3><p data-label="enableBody"></p><p id="path"></p></article>
 </div>
</section>
<section id="motions">
 <h2 data-label="motionTitle"></h2><p id="motionLead" data-label="motionLead"></p>
 <dl id="cues"></dl>
</section>
<footer><a class="back" data-label="back" href="index.html"></a><a class="stage" data-label="write" href="stage.html"></a></footer>
</main>
<script>/*ART*/</script>
<script>
'use strict';
(() => {
 const data=/*DATA*/{};
 const $=id=>document.getElementById(id), el=(name,content,cls)=>{
   const n=document.createElement(name);if(content)n.textContent=content;if(cls)n.className=cls;return n;
 };
 const requested=new URL(location.href).searchParams.get('lang');
 const lang=Object.hasOwn(data,requested)?requested:'zh-CN',d=data[lang];
 document.documentElement.lang=lang;
 document.title=d.seat+' · N.E.K.O.';
 for(const item of document.querySelectorAll('[data-label]'))item.textContent=d[item.dataset.label];
 for(const a of document.querySelectorAll('.back'))a.href='index.html?lang='+lang+'&scene=meet';
 const stage='stage.html?lang='+lang+'&from=meet#first';
 for(const a of document.querySelectorAll('.stage'))a.href=stage;
 const selector=$('lang');
 for(const [k,v] of Object.entries(d.languages))selector.add(new Option(v,k,false,lang===k));
 selector.setAttribute('aria-label',d.language);
 selector.onchange=()=>{const u=new URL(location.href);u.searchParams.set('lang',selector.value);location.assign(u.href)};
 d.menu.forEach((label,i)=>{if(i)$('path').append(el('span','›'));$('path').append(label)});
 const scenes=['first','meet','live'];
 const liveTimes=[0,5.48,12.45,18.36,24.58];
 const film=$('movie'),actions=$('actions');
 let active='',intent=0;
 const fmt=s=>Math.floor(s/60)+':'+String(Math.floor(s%60)).padStart(2,'0');
 const play=async(time)=>{
   const v=++intent;
   $('failed').hidden=true;
   if(time!==undefined)film.currentTime=time;
   try{await film.play()}catch(err){if(v===intent&&err.name!=='AbortError'){
      $('bigPlay').hidden=false;if(film.error)$('failed').hidden=false;
   }}
 };
 const seek=(when,title,copy,label)=>{
   const card=el('button'),txt=el('span',title,'line');
   card.type='button';
   if(copy)txt.append(el('em',copy));
   card.append(el(label?'b':'time',label||fmt(when)),txt);
   if(!label)card.className='cue';
   card.dataset.at=when;
   card.addEventListener('click',()=>{
     const frame=film.getBoundingClientRect();
     if(frame.top<0||frame.bottom>innerHeight)film.scrollIntoView({block:'center'});
     play(when);
   });
   actions.append(card);
 };
 function update(){
   const buttons=Array.from(actions.querySelectorAll('button'));
   const playing=film.currentTime>0&&!film.ended;
   buttons.forEach((b,i)=>{
     const starts=Number(b.dataset.at),ends=Number(buttons[i+1]?.dataset.at??Infinity);
     const here=playing&&film.currentTime>=starts&&film.currentTime<ends;
     b.classList.toggle('on',here);
     if(here)b.setAttribute('aria-current','true');else b.removeAttribute('aria-current');
   });
 }
 const tabs=$('tabs');tabs.setAttribute('aria-label',d.scene);
 function switchScene(scene,force=false) {
   if(!scenes.includes(scene))scene='first';
   if(active===scene&&!force)return;
   active=scene;intent++;
   for(const btn of tabs.children)btn.setAttribute('aria-pressed',String(btn.dataset.scene===scene));
   film.pause();film.controls=false;
   film.setAttribute('aria-label',d[scene]);
   $('kind').textContent=scene==='first'?d.silent:scene==='meet'?d.proto:d.real;
   $('clock').textContent='';
   $('topic').textContent=scene==='first'?d.pick:scene==='meet'?d.write:d.question;
   $('hint').textContent=scene==='first'?d.once:scene==='meet'?d.naming:d.origin;
   $('prototype').hidden=scene!=='meet';
   $('failed').hidden=true;
   $('bigPlay').hidden=false;
   $('open').href='clips/'+lang+'-'+scene+'.mp4';
   actions.replaceChildren();
   if(scene==='first'){
     actions.setAttribute('aria-label',d.compare);
     d.replies.forEach((title,i)=>seek(i?5.75:.35,title,d.reaction[i],i?'B':'A'));
   }else if(scene==='meet'){
     actions.removeAttribute('aria-label');
     const exchange=el('div',null,'exchange');
     exchange.append(el('p',d.request),el('strong',d.quote));
     const box=el('div',null,'prompt');
     box.append(el('small',d.sample),el('strong',d.seatSample));
     const tryIt=el('a',d.meetStart,'cta');tryIt.href=stage;
     actions.append(exchange,box,el('p',d.seatHint+' · '+d.writeNote,'write'),tryIt);
   }else{
     actions.setAttribute('aria-label',d.her);
     d.moves.forEach((label,i)=>seek(liveTimes[i],label,d.examples[i-1]));
     actions.append(el('p',d.note,'write'));
   }
   film.src=$('open').getAttribute('href');
 }
 for(const [i,scene] of scenes.entries()){
   const btn=el('button');btn.type='button';btn.dataset.scene=scene;
   btn.append(el('b','0'+(i+1)),el('span',d[scene]));
   btn.onclick=()=>{if(scene!==active){switchScene(scene);location.hash=scene}};
   tabs.append(btn);
 }
 for(const [key,cue] of [['curious'],['listening',2],['shy',3],['aside',1],['giggle']]){
   const row=el('div',null,'gesture'),[title,explanation]=d[key].split('|');
   row.dataset.key=key;
   row.append(el('dt',title),el('dd',explanation));
   if(cue!==undefined){
     const jump=el('dd',null,'jump'),btn=el('button',null,'watchCue');
     btn.type='button';
     btn.setAttribute('aria-label',d.watchCue+' · '+title);
     const ns='http://www.w3.org/2000/svg';
     const icon=document.createElementNS(ns,'svg'),triangle=document.createElementNS(ns,'path');
     icon.setAttribute('viewBox','0 0 16 16');icon.setAttribute('aria-hidden','true');
     triangle.setAttribute('d','M3 1L15 8 3 15Z');icon.append(triangle);btn.append(icon,d.watchCue);
     btn.onclick=()=>{
       switchScene('live');location.hash='live';
       film.scrollIntoView({block:'center'});film.focus({preventScroll:true});play(liveTimes[cue]);
     };
     jump.append(btn);row.append(jump);
   }
   $('cues').append(row);
 }
 $('bigPlay').setAttribute('aria-label',d.play);
 $('bigPlay').onclick=()=>play(film.ended?0:undefined);
 $('retry').onclick=()=>{switchScene(active,true);play(0)};
 film.onloadedmetadata=()=>{if(Number.isFinite(film.duration))$('clock').textContent=fmt(film.duration)};
 film.onplay=()=>{film.controls=true;$('bigPlay').hidden=true;update()};
 film.onended=()=>{film.controls=false;$('bigPlay').hidden=false;update()};
 film.onerror=()=>{$('failed').hidden=false;$('bigPlay').hidden=true};
 film.ontimeupdate=update;
 window.addEventListener('hashchange',()=>switchScene(location.hash.slice(1)));
 switchScene(location.hash.slice(1));
})();
</script>
</body>
</html>`;
const result=html.replace('/*ART*/',()=>read('../art/lantern.js')+'\n'+read('station.js'))
 .replace('/*DATA*/{}',()=>table);
fs.writeFileSync(path.join(__dirname,'first-minute.html'),result);
console.log('first-minute.html',Object.keys(data).length,'languages',Buffer.byteLength(result),'bytes');
