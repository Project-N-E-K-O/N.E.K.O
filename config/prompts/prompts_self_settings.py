# -*- coding: utf-8 -*-
# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Localized prompt copy, tool schemas, and character-facing summaries for self-settings.

All eight supported locales (``zh``, ``zh-TW``, ``en``, ``ja``, ``ko``, ``ru``,
``es``, ``pt``) are maintained here with distinct translations and without
internal setting keys or forbidden terminology.
"""

from __future__ import annotations

from config.prompts._locale import normalize_prompt_locale
from config.prompts.prompts_sys import _loc

SELF_SETTINGS_TOOL_NAME = "self_settings"

# Compact built-in tool definition strings: rides on every main-session request,
# so keep descriptions tight across all eight languages.
SELF_SETTINGS_TOOL_DESCRIPTION = {
    "zh": "查看、修改或撤销你的设置、音色、语言、我的档案与人设预设。",
    "zh-TW": "檢視、修改或復原你的設定、音色、語言、我的檔案與人設預設。",
    "en": "View, change, or undo your settings, voice, language, user profile, or persona preset.",
    "ja": "自分の設定・音声・言語・マイプロフィール・性格プリセットを確認、変更、取り消しします。",
    "ko": "내 설정, 음성, 언어, 내 프로필, 성격 프리셋을 확인·변경·되돌립니다.",
    "ru": "Просмотр, изменение или отмена настроек, голоса, языка, профиля пользователя и пресета.",
    "es": "Ver, cambiar o deshacer tus ajustes, voz, idioma, perfil de usuario o preajuste.",
    "pt": "Ver, alterar ou desfazer configurações, voz, idioma, perfil do usuário ou predefinição.",
}

SELF_SETTINGS_TOOL_REQUEST_DESCRIPTION = {
    "zh": "一句话说明要查或改什么。",
    "zh-TW": "一句話說明要查或改什麼。",
    "en": "Short phrase of what to check or change.",
    "ja": "確認・変更内容を一文で。",
    "ko": "확인하거나 바꿀 내용을 한 문장으로.",
    "ru": "Кратко: что проверить или изменить.",
    "es": "Resumen breve de qué ver o cambiar.",
    "pt": "Resumo curto do que ver ou mudar.",
}

SELF_SETTINGS_TOOL_KEY_DESCRIPTION = {
    "zh": "可选：设置项名。",
    "zh-TW": "可選：設定項名。",
    "en": "Optional setting key.",
    "ja": "任意：設定キー。",
    "ko": "선택: 설정 키.",
    "ru": "Необяз.: ключ настройки.",
    "es": "Opcional: clave del ajuste.",
    "pt": "Opcional: chave do ajuste.",
}

SELF_SETTINGS_TOOL_VALUE_DESCRIPTION = {
    "zh": "可选：新值。",
    "zh-TW": "可選：新數值。",
    "en": "Optional new value.",
    "ja": "任意：新しい値。",
    "ko": "선택: 새 값.",
    "ru": "Необяз.: новое значение.",
    "es": "Opcional: nuevo valor.",
    "pt": "Opcional: valor novo.",
}

# Source label used in proactive callback reports.
SELF_SETTINGS_SOURCE_NAME = {
    "zh": "自身设置",
    "zh-TW": "自身設定",
    "en": "Self Settings",
    "ja": "自分の設定",
    "ko": "내 설정",
    "ru": "Свои настройки",
    "es": "Ajustes propios",
    "pt": "Meus ajustes",
}

# Verified real UI menu labels mapped by ui_location_id.
UI_LOCATION_LABELS = {
    "permissions": {
        "zh": "控制台「使魔运行时 → 权限」（总开关在设置弹窗「喵能力」）",
        "zh-TW": "主控台「使魔執行環境 → 權限」（總開關在設定視窗「喵能力」）",
        "en": "Console -> Runtime -> Permissions (main switch in Settings -> NekoPower)",
        "ja": "コンソール「ランタイム → 権限」（総スイッチは設定画面「にゃんパワー」）",
        "ko": "콘솔「런타임 → 권한」(총 스위치는 설정 창「냥파워」)",
        "ru": "Консоль -> Среда выполнения -> Права (главный тумблер в Настройках -> NekoPower)",
        "es": "Consola -> Entorno -> Permisos (interruptor general en Ajustes -> NekoPower)",
        "pt": "Console -> Execução -> Permissões (chave geral em Configurações -> NekoPower)",
    },
    "usage_limit": {
        "zh": "控制台「使魔运行时 → 上下文与压缩 → 用量上限」",
        "zh-TW": "主控台「使魔執行環境 → 上下文與壓縮 → 用量上限」",
        "en": "Console -> Runtime -> Context & Compaction -> Usage Limit",
        "ja": "コンソール「ランタイム → コンテキストと圧縮 → 使用量上限」",
        "ko": "콘솔「런타임 → 컨텍스트 및 압축 → 사용량 한도」",
        "ru": "Консоль -> Среда выполнения -> Контекст и сжатие -> Лимит использования",
        "es": "Consola -> Entorno -> Contexto y compresión -> Límite de uso",
        "pt": "Console -> Execução -> Contexto e compactação -> Limite de uso",
    },
    "landing_settings": {
        "zh": "控制台「使魔运行时 → 权限 → 合回」",
        "zh-TW": "主控台「使魔執行環境 → 權限 → 合回」",
        "en": "Console -> Runtime -> Permissions -> Landing",
        "ja": "コンソール「ランタイム → 権限 → 取り込み」",
        "ko": "콘솔「런타임 → 권한 → 반영 설정」",
        "ru": "Консоль -> Среда выполнения -> Права -> Применение изменений",
        "es": "Consola -> Entorno -> Permisos -> Integración",
        "pt": "Console -> Execução -> Permissões -> Integração",
    },
    "api_settings": {
        "zh": "「API密钥」（API Key 设置）",
        "zh-TW": "「API金鑰」（API Key 設定）",
        "en": "API Keys (API Key Settings)",
        "ja": "「APIキー」（API Key 設定）",
        "ko": "「API 키」(API Key 설정)",
        "ru": "«API-ключи» (Настройки API Key)",
        "es": "«Claves API» (Ajustes de API Key)",
        "pt": "«Chaves de API» (Configurações de API Key)",
    },
    "privacy": {
        "zh": "主界面设置弹窗「隐私模式」",
        "zh-TW": "主介面設定視窗「隱私模式」",
        "en": "Main Settings popup -> Privacy Mode",
        "ja": "メイン設定ポップアップ「プライバシーモード」",
        "ko": "메인 설정 팝업「개인정보 보호 모드」",
        "ru": "Окно настроек главного экрана -> Режим конфиденциальности",
        "es": "Ventana de ajustes principales -> Modo de privacidad",
        "pt": "Janela de configurações principais -> Modo de privacidade",
    },
    "visit": {
        "zh": "主界面设置弹窗「串门 → 允许串门」",
        "zh-TW": "主介面設定視窗「串門 → 允許串門」",
        "en": "Main Settings popup -> Visits -> Allow Visits",
        "ja": "メイン設定ポップアップ「遊びに行く → 訪問を許可」",
        "ko": "메인 설정 팝업「놀러가기 → 방문 허용」",
        "ru": "Окно настроек главного экрана -> Визиты -> Разрешить визиты",
        "es": "Ventana de ajustes principales -> Visitas -> Permitir visitas",
        "pt": "Janela de configurações principais -> Visitas -> Permitir visitas",
    },
    "character_editor": {
        "zh": "「角色设置 → 通用设置」（角色卡管理）",
        "zh-TW": "「角色設定 → 通用設定」（角色卡管理）",
        "en": "Character Settings -> General Settings (Character Management)",
        "ja": "「キャラクター設定 → 一般設定」（キャラクター管理）",
        "ko": "「캐릭터 설정 → 일반 설정」(캐릭터 카드 관리)",
        "ru": "«Настройки персонажа -> Общие» (Управление карточками персонажей)",
        "es": "«Ajustes de personaje -> Generales» (Gestión de personajes)",
        "pt": "«Configurações do personagem -> Gerais» (Gerenciamento de personagens)",
    },
    "memory_manager": {
        "zh": "「记忆浏览」",
        "zh-TW": "「記憶瀏覽」",
        "en": "Memory Browser",
        "ja": "「記憶ブラウザ」",
        "ko": "「기억 탐색」",
        "ru": "«Просмотр памяти»",
        "es": "«Explorador de memoria»",
        "pt": "«Navegador de memórias»",
    },
    "storage": {
        "zh": "「存储位置选择」",
        "zh-TW": "「儲存位置選擇」",
        "en": "Storage Location",
        "ja": "「保存先の選択」",
        "ko": "「저장 위치 선택」",
        "ru": "«Выбор папки хранения»",
        "es": "«Ubicación de almacenamiento»",
        "pt": "«Local de armazenamento»",
    },
    "plugin_manager": {
        "zh": "「插件管理」",
        "zh-TW": "「外掛管理」",
        "en": "Plugin Manager",
        "ja": "「プラグイン管理」",
        "ko": "「플러그인 관리」",
        "ru": "«Управление плагинами»",
        "es": "«Gestor de complementos»",
        "pt": "«Gerenciador de plugins»",
    },
    "remote_access": {
        "zh": "桌面托盘「设置 → 高级 → 远程访问」",
        "zh-TW": "桌面系統列「設定 → 進階 → 遠端存取」",
        "en": "Desktop Tray -> Settings -> Advanced -> Remote Access",
        "ja": "デスクトップトレイ「設定 → 詳細 → リモートアクセス」",
        "ko": "데스크톱 트레이「설정 → 고급 → 원격 접속」",
        "ru": "Системный трей -> Настройки -> Дополнительно -> Удалённый доступ",
        "es": "Bandeja de escritorio -> Ajustes -> Avanzado -> Acceso remoto",
        "pt": "Bandeja da área de trabalho -> Configurações -> Avançado -> Acesso remoto",
    },
    "widget_mode": {
        "zh": "桌面托盘「设置 → 启用贴边探身」",
        "zh-TW": "桌面系統列「設定 → 啟用貼邊探頭」",
        "en": "Desktop Tray -> Settings -> Edge Peek",
        "ja": "デスクトップトレイ「設定 → 画面端からのぞき込む」",
        "ko": "데스크톱 트레이「설정 → 가장자리 빼꼼 모드」",
        "ru": "Системный трей -> Настройки -> Выглядывание с края экрана",
        "es": "Bandeja de escritorio -> Ajustes -> Asomarse desde el borde",
        "pt": "Bandeja da área de trabalho -> Configurações -> Espiar pela borda",
    },
    "desktop_settings": {
        "zh": "桌面版系统托盘「设置」",
        "zh-TW": "桌面版系統列「設定」",
        "en": "Desktop System Tray -> Settings",
        "ja": "デスクトップ版のシステムトレイ「設定」",
        "ko": "데스크톱 시스템 트레이「설정」",
        "ru": "Системный трей приложения -> Настройки",
        "es": "Bandeja del sistema de escritorio -> Ajustes",
        "pt": "Bandeja do sistema desktop -> Configurações",
    },
}

# Human-readable setting names for character-facing summaries and confirmation cards.
SETTING_HUMAN_LABELS = {
    "proactive.mode": {
        "zh": "主动搭话模式",
        "zh-TW": "主動搭話模式",
        "en": "proactive chat mode",
        "ja": "積極的な話しかけモード",
        "ko": "먼저 말 걸기 모드",
        "ru": "режим проактивного общения",
        "es": "modo de charla proactiva",
        "pt": "modo de conversa proativa",
    },
    "proactiveChatEnabled": {
        "zh": "主动搭话总开关",
        "zh-TW": "主動搭話總開關",
        "en": "proactive chat main switch",
        "ja": "積極的な話しかけ総スイッチ",
        "ko": "먼저 말 걸기 전체 스위치",
        "ru": "общий переключатель проактивного общения",
        "es": "interruptor general de charla proactiva",
        "pt": "chave geral de conversa proativa",
    },
    "proactiveVisionChatEnabled": {
        "zh": "看屏幕主动搭话",
        "zh-TW": "看螢幕主動搭話",
        "en": "screen-based proactive chat",
        "ja": "画面を見て話しかける機能",
        "ko": "화면 기반 먼저 말 걸기",
        "ru": "проактивное общение по экрану",
        "es": "charla proactiva según pantalla",
        "pt": "conversa proativa pela tela",
    },
    "proactiveNewsChatEnabled": {
        "zh": "新闻主动搭话",
        "zh-TW": "新聞主動搭話",
        "en": "news proactive chat",
        "ja": "ニュース話題の話しかけ",
        "ko": "뉴스 기반 먼저 말 걸기",
        "ru": "проактивные новости",
        "es": "charla proactiva de noticias",
        "pt": "conversa proativa de notícias",
    },
    "proactiveCommunityChatEnabled": {
        "zh": "社区话题主动搭话",
        "zh-TW": "社群話題主動搭話",
        "en": "community topic proactive chat",
        "ja": "コミュニティ話題の話しかけ",
        "ko": "커뮤니티 화제 먼저 말 걸기",
        "ru": "проактивные темы сообщества",
        "es": "charla proactiva de comunidad",
        "pt": "conversa proativa da comunidade",
    },
    "proactiveVideoChatEnabled": {
        "zh": "视频推荐主动搭话",
        "zh-TW": "影片推薦主動搭話",
        "en": "video proactive chat",
        "ja": "動画おすすめの話しかけ",
        "ko": "영상 추천 먼저 말 걸기",
        "ru": "проактивные видео-темы",
        "es": "charla proactiva de vídeos",
        "pt": "conversa proativa de vídeos",
    },
    "proactivePersonalChatEnabled": {
        "zh": "日常关心主动搭话",
        "zh-TW": "日常關心主動搭話",
        "en": "personal check-in proactive chat",
        "ja": "日常の気遣い話しかけ",
        "ko": "일상 안부 먼저 말 걸기",
        "ru": "личные проактивные сообщения",
        "es": "charla proactiva personal",
        "pt": "conversa proativa pessoal",
    },
    "proactiveMusicEnabled": {
        "zh": "音乐推荐搭话",
        "zh-TW": "音樂推薦搭話",
        "en": "music proactive chat",
        "ja": "音楽おすすめの話しかけ",
        "ko": "음악 추천 말 걸기",
        "ru": "проактивные рекомендации музыки",
        "es": "charla proactiva de música",
        "pt": "conversa proativa de música",
    },
    "proactiveMemeEnabled": {
        "zh": "趣图与梗图搭话",
        "zh-TW": "趣圖與迷因搭話",
        "en": "meme proactive chat",
        "ja": "ミーム・面白画像の話しかけ",
        "ko": "밈·재미있는 짤 말 걸기",
        "ru": "проактивные мемы",
        "es": "charla proactiva de memes",
        "pt": "conversa proativa de memes",
    },
    "proactiveMiniGameInviteEnabled": {
        "zh": "小游戏主动邀请",
        "zh-TW": "小遊戲主動邀請",
        "en": "minigame proactive invites",
        "ja": "ミニゲームの誘い",
        "ko": "미니게임 먼저 초대",
        "ru": "проактивные приглашения в мини-игры",
        "es": "invitaciones proactivas a minijuegos",
        "pt": "convites proativos para minijogos",
    },
    "proactiveTheaterInviteEnabled": {
        "zh": "小剧场主动邀请",
        "zh-TW": "小劇場主動邀請",
        "en": "theater proactive invites",
        "ja": "ミニ劇場の誘い",
        "ko": "미니 극장 먼저 초대",
        "ru": "проактивные приглашения в мини-театр",
        "es": "invitaciones proactivas al miniteatro",
        "pt": "convites proativos para o miniteatro",
    },
    "proactiveChatInterval": {
        "zh": "主动搭话间隔",
        "zh-TW": "主動搭話間隔",
        "en": "proactive chat interval",
        "ja": "話しかけ間隔",
        "ko": "먼저 말 걸기 간격",
        "ru": "интервал проактивного общения",
        "es": "intervalo de charla proactiva",
        "pt": "intervalo de conversa proativa",
    },
    "proactiveVisionInterval": {
        "zh": "屏幕视觉搭话间隔",
        "zh-TW": "螢幕視覺搭話間隔",
        "en": "screen proactive interval",
        "ja": "画面話しかけ間隔",
        "ko": "화면 말 걸기 간격",
        "ru": "интервал экранных сообщений",
        "es": "intervalo visual proactivo",
        "pt": "intervalo visual proativo",
    },
    "subtitleEnabled": {
        "zh": "字幕显示",
        "zh-TW": "字幕顯示",
        "en": "subtitles",
        "ja": "字幕表示",
        "ko": "자막 표시",
        "ru": "субтитры",
        "es": "subtítulos",
        "pt": "legendas",
    },
    "mergeMessagesEnabled": {
        "zh": "合并连续消息",
        "zh-TW": "合併連續訊息",
        "en": "merge consecutive messages",
        "ja": "連続メッセージの統合",
        "ko": "연속 메시지 합치기",
        "ru": "объединение подряд идущих сообщений",
        "es": "combinar mensajes seguidos",
        "pt": "mesclar mensagens seguidas",
    },
    "avatarReactionBubbleEnabled": {
        "zh": "形象反应气泡",
        "zh-TW": "形象反應氣泡",
        "en": "avatar reaction bubbles",
        "ja": "アバター反応吹き出し",
        "ko": "아바타 반응 말풍선",
        "ru": "пузырьки реакций аватара",
        "es": "burbujas de reacción del avatar",
        "pt": "balões de reação do avatar",
    },
    "slopFilterEnabled": {
        "zh": "反套话润色",
        "zh-TW": "反套話潤飾",
        "en": "anti-cliche phrasing filter",
        "ja": "定型文フィルター",
        "ko": "상투적 표현 필터",
        "ru": "фильтр шаблонных фраз",
        "es": "filtro de frases repetitivas",
        "pt": "filtro de frases clichê",
    },
    "focusModeEnabled": {
        "zh": "专注模式",
        "zh-TW": "專注模式",
        "en": "focus mode",
        "ja": "集中モード",
        "ko": "집중 모드",
        "ru": "режим фокусировки",
        "es": "modo enfoque",
        "pt": "modo foco",
    },
    "focusCognitionEnabled": {
        "zh": "凝神思考",
        "zh-TW": "凝神思考",
        "en": "deep focus thinking",
        "ja": "じっくり思考モード",
        "ko": "깊이 생각하기",
        "ru": "углублённое обдумывание",
        "es": "pensamiento profundo",
        "pt": "pensamento profundo",
    },
    "noiseReductionEnabled": {
        "zh": "语音降噪",
        "zh-TW": "語音降噪",
        "en": "voice noise reduction",
        "ja": "音声ノイズ除去",
        "ko": "음성 노이즈 감소",
        "ru": "шумоподавление микрофона",
        "es": "reducción de ruido de voz",
        "pt": "redução de ruído de voz",
    },
    "voiceInputResourceOptimizationEnabled": {
        "zh": "语音输入资源优化",
        "zh-TW": "語音輸入資源最佳化",
        "en": "voice input resource optimization",
        "ja": "音声入力の負荷軽減",
        "ko": "음성 입력 리소스 최적화",
        "ru": "оптимизация ресурсов голосового ввода",
        "es": "optimización de recursos de voz",
        "pt": "otimização de recursos de voz",
    },
    "screenshot.local_save_enabled": {
        "zh": "截屏本地保存",
        "zh-TW": "截圖本機儲存",
        "en": "local screenshot saving",
        "ja": "スクリーンショットのローカル保存",
        "ko": "스크린샷 로컬 저장",
        "ru": "локальное сохранение скриншотов",
        "es": "guardado local de capturas",
        "pt": "salvamento local de capturas",
    },
    "character.voice_id": {
        "zh": "角色音色",
        "zh-TW": "角色音色",
        "en": "character voice",
        "ja": "キャラクターの音声",
        "ko": "캐릭터 음성",
        "ru": "голос персонажа",
        "es": "voz del personaje",
        "pt": "voz da personagem",
    },
    "character.language_preference": {
        "zh": "角色语言偏好",
        "zh-TW": "角色語言偏好",
        "en": "character language preference",
        "ja": "キャラクターの言語設定",
        "ko": "캐릭터 언어 설정",
        "ru": "предпочитаемый язык персонажа",
        "es": "idioma del personaje",
        "pt": "idioma da personagem",
    },
    "ui.language": {
        "zh": "界面语言",
        "zh-TW": "介面語言",
        "en": "interface language",
        "ja": "画面の表示言語",
        "ko": "인터페이스 언어",
        "ru": "язык интерфейса",
        "es": "idioma de la interfaz",
        "pt": "idioma da interface",
    },
    "autoMemoryRecallEnabled": {
        "zh": "记忆自动召回",
        "zh-TW": "記憶自動召回",
        "en": "automatic memory recall",
        "ja": "記憶の自動想起",
        "ko": "기억 자동 회상",
        "ru": "автоматическое припоминание памяти",
        "es": "recuerdo automático de memoria",
        "pt": "lembrança automática de memória",
    },
    "independentAsrEnabled": {
        "zh": "独立语音识别",
        "zh-TW": "獨立語音辨識",
        "en": "independent speech recognition",
        "ja": "独立音声認識",
        "ko": "독립 음성 인식",
        "ru": "независимое распознавание речи",
        "es": "reconocimiento de voz independiente",
        "pt": "reconhecimento de voz independente",
    },
    "independentAsrProviderPreference": {
        "zh": "独立语音识别引擎偏好",
        "zh-TW": "獨立語音辨識引擎偏好",
        "en": "independent speech recognition engine",
        "ja": "独立音声認識エンジン",
        "ko": "독립 음성 인식 엔진 설정",
        "ru": "движок независимого распознавания речи",
        "es": "motor de reconocimiento de voz",
        "pt": "mecanismo de reconhecimento de voz",
    },
    "user.profile": {
        "zh": "我的档案",
        "zh-TW": "我的檔案",
        "en": "My Profile",
        "ja": "マイプロフィール",
        "ko": "내 프로필",
        "ru": "Мой профиль",
        "es": "Mi perfil",
        "pt": "Meu perfil",
    },
    "user.rename": {
        "zh": "我的称呼",
        "zh-TW": "我的稱呼",
        "en": "profile name",
        "ja": "呼び名",
        "ko": "호칭 이름",
        "ru": "имя в профиле",
        "es": "nombre en el perfil",
        "pt": "nome no perfil",
    },
    "character.persona_preset": {
        "zh": "人设预设",
        "zh-TW": "人設預設",
        "en": "persona preset",
        "ja": "性格プリセット",
        "ko": "성격 프리셋",
        "ru": "пресет характера",
        "es": "preajuste de personalidad",
        "pt": "predefinição de personalidade",
    },
}

# Character-facing conflict notices (no internal keys, no forbidden words).
CONFLICT_PRIVACY_BLOCKS_VISION = {
    "zh": "提醒：目前隐私模式是开着的，看屏幕主动搭话不会实际生效；如需调整请到{location}。",
    "zh-TW": "提醒：目前隱私模式是開著的，看螢幕主動搭話不會實際生效；如需調整請到{location}。",
    "en": "Note: Privacy Mode is currently on, so screen-based proactive chat will not take effect until changed in {location}.",
    "ja": "補足：現在プライバシーモードがオンのため、画面を見て話しかける機能は動きません。変更する場合は{location}で行ってください。",
    "ko": "참고: 현재 개인정보 보호 모드가 켜져 있어 화면 기반 말 걸기가 실제로 동작하지 않습니다. 필요하면 {location}에서 바꿀 수 있습니다.",
    "ru": "Примечание: сейчас включён режим конфиденциальности, поэтому проактивные сообщения по экрану не сработают; изменить это можно в разделе {location}.",
    "es": "Aviso: el modo de privacidad está activado, así que la charla proactiva por pantalla no surtirá efecto hasta cambiarlo en {location}.",
    "pt": "Aviso: o modo de privacidade está ativado, então a conversa proativa pela tela não funcionará até mudar em {location}.",
}

CONFLICT_PROACTIVE_MAIN_SWITCH_OFF = {
    "zh": "提醒：主动搭话总开关目前是关着的，这项改动已记录但暂不会触发（没有擅自帮你打开总开关）。",
    "zh-TW": "提醒：主動搭話總開關目前是關著的，這項改動已記錄但暫不會觸發（沒有擅自幫你打開總開關）。",
    "en": "Note: the proactive chat main switch is currently off, so this item will not trigger yet (the main switch was left off).",
    "ja": "補足：積極的な話しかけ総スイッチがオフのため、まだ動作しません（総スイッチは勝手にオンにしていません）。",
    "ko": "참고: 먼저 말 걸기 전체 스위치가 꺼져 있어 이 항목은 아직 동작하지 않습니다(전체 스위치는 임의로 켜지 않았습니다).",
    "ru": "Примечание: общий переключатель проактивного общения сейчас выключен, поэтому эта настройка пока не сработает (общий переключатель не включался).",
    "es": "Aviso: el interruptor general de charla proactiva está apagado, así que esto aún no se activará (no se encendió el interruptor general).",
    "pt": "Aviso: a chave geral de conversa proativa está desligada, então este item ainda não será ativado (a chave geral não foi ligada).",
}

CONFLICT_CUSTOM_PROMPT_WITH_PRESET = {
    "zh": "注意：你当前有自定义角色设定，切换人设预设可能与原有手写设定叠加或遮蔽；若要修改原设定请去{location}。",
    "zh-TW": "注意：你目前有自訂角色設定，切換人設預設可能與原有手寫設定疊加或遮蔽；若要修改原設定請去{location}。",
    "en": "Caution: this character has custom written settings, so applying a persona preset may combine with or shadow them; edit original settings in {location}.",
    "ja": "注意：カスタムのキャラクター設定があるため、性格プリセットと重なったり上書き表示されたりする場合があります。元の設定は{location}で編集できます。",
    "ko": "주의: 직접 작성한 캐릭터 설정이 있어 성격 프리셋과 겹치거나 가려질 수 있습니다. 원래 설정은 {location}에서 수정할 수 있습니다.",
    "ru": "Внимание: у персонажа есть собственные настройки, поэтому пресет может наложиться на них или перекрыть их; исходные настройки редактируются в разделе {location}.",
    "es": "Atención: este personaje tiene ajustes personalizados, así que el preajuste puede combinarse o superponerse con ellos; edítalos en {location}.",
    "pt": "Atenção: esta personagem tem configurações personalizadas, então a predefinição pode se misturar ou sobrepor a elas; edite as originais em {location}.",
}

CONFLICT_VOICE_INCOMPATIBLE = {
    "zh": "这个音色在当前线路下不可用，没法直接切换；可以到{location}检查当前线路或可用音色。",
    "zh-TW": "這個音色在目前線路上無法使用，沒辦法直接切換；可以到{location}檢查目前線路或可用音色。",
    "en": "That voice is not available on the current route, so it cannot be applied; check the active route or voices in {location}.",
    "ja": "その音声は現在の回線では利用できないため切り替えられません。{location}で設定を確認してください。",
    "ko": "해당 음성은 현재 경로에서 사용할 수 없어 바꿀 수 없습니다. {location}에서 경로와 음성을 확인해 주세요.",
    "ru": "Этот голос недоступен для текущего маршрута, переключить его нельзя; проверьте настройки в разделе {location}.",
    "es": "Esa voz no está disponible en la ruta actual y no se puede aplicar; revisa la configuración en {location}.",
    "pt": "Essa voz não está disponível na rota atual e não pode ser aplicada; verifique a configuração em {location}.",
}

CONFLICT_VOICE_STARTING = {
    "zh": "语音会话正在启动中，暂时不能切换音色，请稍后再试。",
    "zh-TW": "語音會話正在啟動中，暫時不能切換音色，請稍後再試。",
    "en": "A voice session is currently starting, so the voice cannot be switched right now; please try again shortly.",
    "ja": "音声セッションを起動中のため、いまは音声を切り替えられません。少し待ってからもう一度お試しください。",
    "ko": "음성 세션이 시작 중이라 지금은 음성을 바꿀 수 없습니다. 잠시 후 다시 시도해 주세요.",
    "ru": "Голосовая сессия сейчас запускается, поэтому переключить голос пока нельзя; попробуйте чуть позже.",
    "es": "La sesión de voz está iniciándose ahora mismo y no se puede cambiar la voz; inténtalo de nuevo en un momento.",
    "pt": "A sessão de voz está iniciando agora, então não dá para trocar a voz; tente novamente em instantes.",
}

CONFLICT_INDEPENDENT_ASR_OFF = {
    "zh": "提醒：独立语音识别目前是关着的，偏好引擎会在打开独立语音识别后生效。",
    "zh-TW": "提醒：獨立語音辨識目前是關著的，偏好引擎會在打開獨立語音辨識後生效。",
    "en": "Note: independent speech recognition is currently off, so the preferred engine will take effect once it is enabled.",
    "ja": "補足：独立音声認識が現在オフのため、エンジンの選択はオンにしてから有効になります。",
    "ko": "참고: 독립 음성 인식이 현재 꺼져 있어 선택한 엔진은 기능을 켠 뒤에 적용됩니다.",
    "ru": "Примечание: независимое распознавание речи сейчас выключено, поэтому выбор движка сработает после его включения.",
    "es": "Aviso: el reconocimiento de voz independiente está apagado, así que el motor preferido se aplicará cuando se active.",
    "pt": "Aviso: o reconhecimento de voz independente está desligado, então o mecanismo escolhido valerá quando ele for ativado.",
}

CONFLICT_DRIFT = {
    "zh": "刚才这项设置已经被其他地方改过了，为了避免误覆盖，这次操作已取消；请先确认最新状态。",
    "zh-TW": "剛才這項設定已經被其他地方改過了，為了避免誤覆蓋，這次操作已取消；請先確認最新狀態。",
    "en": "This setting changed elsewhere in the meantime, so the update was cancelled to avoid overwriting newer edits.",
    "ja": "直前に別の場所でこの設定が変更されたため、上書きを防ぐため操作を中止しました。",
    "ko": "방금 다른 곳에서 이 설정이 변경되어 덮어쓰기를 막기 위해 작업을 취소했습니다.",
    "ru": "Эта настройка только что была изменена в другом месте, поэтому обновление отменено во избежание перезаписи.",
    "es": "Este ajuste cambió en otro lugar mientras tanto, así que se canceló la operación para no sobrescribirlo.",
    "pt": "Esta configuração mudou em outro lugar nesse meio-tempo, então a operação foi cancelada para evitar sobrescrita.",
}

# Outcomes returned to the main model (keep natural, role-agnostic, zero internal keys).
RESULT_GUIDED = {
    "zh": "这项设置不能由你在对话里直接修改，请用符合自己性格的口吻告诉对方去{location}自行调整。",
    "zh-TW": "這項設定不能由你在對話裡直接修改，請用符合自己性格的口吻告訴對方去{location}自行調整。",
    "en": "You cannot change this setting directly in chat; tell them in your own voice to adjust it in {location}.",
    "ja": "この設定は会話から直接変更できません。キャラクターらしい口調で、{location}から手動で変更してほしいと伝えてください。",
    "ko": "이 설정은 대화에서 직접 바꿀 수 없습니다. 캐릭터 말투로 {location}에서 직접 조정해 달라고 안내해 주세요.",
    "ru": "Эту настройку нельзя менять напрямую из чата; скажите в своём стиле, что её можно изменить в разделе {location}.",
    "es": "No puedes cambiar este ajuste directamente en el chat; indícale con tu propio tono que lo ajuste en {location}.",
    "pt": "Você não pode alterar esta configuração diretamente no chat; avise no seu tom para ajustar em {location}.",
}

RESULT_DENIED = {
    "zh": "这项属于受保护的安全或隐私设置，不能由你代改；请用符合自己性格的口吻礼貌说明，请对方去{location}亲自操作。",
    "zh-TW": "這項屬於受保護的安全或隱私設定，不能由你代改；請用符合自己性格的口吻禮貌說明，請對方去{location}親自操作。",
    "en": "This is a protected security or privacy setting that you cannot change; let them know in your own voice to adjust it directly in {location}.",
    "ja": "これは保護されたセキュリティ・プライバシー設定のため代理変更できません。キャラクターらしく丁寧に、{location}で直接操作してほしいと伝えてください。",
    "ko": "보호된 보안·개인정보 설정이라 대신 바꿀 수 없습니다. 캐릭터 말투로 {location}에서 직접 설정해 달라고 안내해 주세요.",
    "ru": "Это защищённая настройка безопасности или приватности, менять её нельзя; вежливо предложите изменить её самостоятельно в разделе {location}.",
    "es": "Es un ajuste protegido de seguridad o privacidad que no puedes cambiar; pídele con tu propio tono que lo ajuste en {location}.",
    "pt": "Esta é uma configuração protegida de segurança ou privacidade que você não pode alterar; peça no seu tom para ajustar em {location}.",
}

RESULT_REMOTE_ONLY_LOCAL = {
    "zh": "截屏本地保存仅在本机部署可用，当前远程后台没法修改；请照实告知对方。",
    "zh-TW": "截圖本機儲存僅在本機部署可用，目前遠端後台沒辦法修改；請照實告知對方。",
    "en": "Local screenshot saving is only available on a local desktop deployment and cannot be changed on a remote backend; tell them plainly.",
    "ja": "スクリーンショットのローカル保存はローカル実行時のみ利用でき、リモート環境では変更できません。そのまま伝えてください。",
    "ko": "스크린샷 로컬 저장은 로컬 실행 환경에서만 사용할 수 있어 원격 백엔드에서는 바꿀 수 없습니다. 그대로 전해 주세요.",
    "ru": "Локальное сохранение скриншотов доступно только при локальном запуске и недоступно на удалённом сервере; сообщите об этом прямо.",
    "es": "El guardado local de capturas solo funciona en despliegues locales y no puede cambiarse en un servidor remoto; dilo con claridad.",
    "pt": "O salvamento local de capturas só funciona em execução local e não pode ser alterado em servidor remoto; avise diretamente.",
}

RESULT_APPLIED = {
    "zh": "已经把「{label}」调整好了（{summary}）。请用符合你性格的口吻自然回复对方。{notes}",
    "zh-TW": "已經把「{label}」調整好了（{summary}）。請用符合你性格的口吻自然回覆對方。{notes}",
    "en": "Updated {label} ({summary}). Reply naturally in your own voice. {notes}",
    "ja": "「{label}」を変更しました（{summary}）。キャラクターらしい口調で自然に返答してください。{notes}",
    "ko": "「{label}」 설정을 변경했습니다({summary}). 캐릭터 말투로 자연스럽게 답해 주세요. {notes}",
    "ru": "Настройка «{label}» обновлена ({summary}). Ответьте естественно в своём стиле. {notes}",
    "es": "Se actualizó «{label}» ({summary}). Responde de forma natural con tu propio estilo. {notes}",
    "pt": "A configuração «{label}» foi atualizada ({summary}). Responda naturalmente no seu estilo. {notes}",
}

RESULT_CARD_ASKED = {
    "zh": "已经在聊天里发出了关于「{label}」的确认卡片，正在等对方点击同意或拒绝；结果出来前别说已经改好。",
    "zh-TW": "已經在聊天裡發出了關於「{label}」的確認卡片，正在等對方點擊同意或拒絕；結果出來前別說已經改好。",
    "en": "A confirmation card for {label} has been shown in chat and is waiting for approval; do not claim it is done yet.",
    "ja": "「{label}」の確認カードをチャットに出して承認を待っています。確定するまで変更済みとは言わないでください。",
    "ko": "「{label}」 확인 카드를 채팅에 띄우고 승인을 기다리는 중입니다. 결과가 나오기 전에는 완료되었다고 말하지 마세요.",
    "ru": "В чате показана карточка подтверждения для «{label}»; не говорите, что всё уже изменено, пока пользователь не ответит.",
    "es": "Se mostró una tarjeta de confirmación para «{label}» en el chat; no digas que ya está cambiado hasta que confirme.",
    "pt": "Um cartão de confirmação para «{label}» foi exibido no chat; não diga que já mudou antes da confirmação.",
}

RESULT_CARD_WAITING = {
    "zh": "关于「{label}」的确认卡片还在等对方点击，先别重复发卡片。",
    "zh-TW": "關於「{label}」的確認卡片還在等對方點擊，先別重複發卡片。",
    "en": "A confirmation card for {label} is already waiting for a response; do not ask again yet.",
    "ja": "「{label}」の確認カードはまだ返答待ちです。重ねて出さないでください。",
    "ko": "「{label}」 확인 카드가 이미 응답을 기다리고 있습니다. 다시 띄우지 마세요.",
    "ru": "Карточка подтверждения для «{label}» уже ждёт ответа; не отправляйте её повторно.",
    "es": "Ya hay una tarjeta de confirmación esperando respuesta para «{label}»; no la envíes de nuevo.",
    "pt": "Já existe um cartão de confirmação aguardando resposta para «{label}»; não envie novamente.",
}

RESULT_CARD_UNAVAILABLE = {
    "zh": "现在聊天界面没连上，发不出确认卡片；照实告诉对方暂时没法确认修改。",
    "zh-TW": "現在聊天介面沒連上，發不出確認卡片；照實告訴對方暫時沒辦法確認修改。",
    "en": "The chat interface is not connected right now, so a confirmation card cannot be shown; let them know plainly.",
    "ja": "現在チャット画面がつながっていないため確認カードを出せません。いまは確認できないと正直に伝えてください。",
    "ko": "지금 채팅 화면이 연결되어 있지 않아 확인 카드를 띄울 수 없습니다. 지금은 어렵다고 솔직히 전해 주세요.",
    "ru": "Сейчас нет подключения к окну чата, поэтому карточку подтверждения показать нельзя; сообщите об этом честно.",
    "es": "El chat no está conectado ahora y no se puede mostrar la tarjeta de confirmación; dilo con claridad.",
    "pt": "O chat não está conectado no momento e não dá para exibir o cartão de confirmação; avise com clareza.",
}

RESULT_INVALID_REQUEST = {
    "zh": "没能听清具体要改哪项设置或改成什么值，请温和地让对方再说具体一点。",
    "zh-TW": "沒能聽清具體要改哪項設定或改成什麼數值，請溫和地讓對方再說具體一點。",
    "en": "Could not determine the exact setting or target value; ask gently for clarification.",
    "ja": "どの設定をどう変更するか特定できませんでした。やさしく詳細を聞き返してください。",
    "ko": "어느 설정을 어떻게 바꿀지 정확히 파악하지 못했습니다. 부드럽게 다시 물어봐 주세요.",
    "ru": "Не удалось точно определить нужную настройку или значение; мягко уточните запрос.",
    "es": "No se pudo identificar exactamente qué ajuste o valor cambiar; pide amablemente que lo aclare.",
    "pt": "Não foi possível identificar exatamente qual ajuste ou valor alterar; peça gentilmente para esclarecer.",
}

RESULT_NOTHING_TO_UNDO = {
    "zh": "最近没有可以撤销的设置改动记录；照实告诉对方。",
    "zh-TW": "最近沒有可以復原的設定改動紀錄；照實告訴對方。",
    "en": "There is no recent setting change to undo; let them know plainly.",
    "ja": "直近に取り消せる設定変更の履歴はありません。そのまま伝えてください。",
    "ko": "최근에 되돌릴 수 있는 설정 변경 기록이 없습니다. 그대로 전해 주세요.",
    "ru": "Недавних изменений настроек для отмены нет; сообщите об этом прямо.",
    "es": "No hay cambios recientes de ajustes para deshacer; indícalo con claridad.",
    "pt": "Não há alterações recentes de configurações para desfazer; avise claramente.",
}

RESULT_ROLLED_BACK = {
    "zh": "已经把「{label}」恢复成之前的样子了（{summary}）。{notes}",
    "zh-TW": "已經把「{label}」恢復成之前的樣子了（{summary}）。{notes}",
    "en": "Restored {label} to its previous state ({summary}). {notes}",
    "ja": "「{label}」を元の状態に戻しました（{summary}）。{notes}",
    "ko": "「{label}」 설정을 이전 상태로 되돌렸습니다({summary}). {notes}",
    "ru": "Настройка «{label}» возвращена в прежнее состояние ({summary}). {notes}",
    "es": "Se restauró «{label}» a su estado anterior ({summary}). {notes}",
    "pt": "«{label}» foi restaurado para o estado anterior ({summary}). {notes}",
}

RESULT_UNDO_HISTORY_NOTE = {
    "zh": "注意：此前清空的近期对话记录无法通过撤销恢复。",
    "zh-TW": "注意：此前清空的近期對話紀錄無法透過復原恢復。",
    "en": "Note: any recent conversation history that was cleared cannot be restored by undoing.",
    "ja": "なお、消去された直近の会話履歴は元に戻せません。",
    "ko": "참고로 이미 비워진 최근 대화 기록은 되돌려도 복구되지 않습니다.",
    "ru": "Примечание: ранее очищенную недавнюю историю диалога вернуть отменой нельзя.",
    "es": "Nota: el historial reciente borrado anteriormente no se recupera al deshacer.",
    "pt": "Nota: o histórico recente limpo anteriormente não volta ao desfazer.",
}

RESULT_LIST_HEADER = {
    "zh": "当前主要设置状态如下（请用自然口吻转述，不要念内部英文代码名）：",
    "zh-TW": "目前主要設定狀態如下（請用自然口吻轉述，不要念內部英文代碼名）：",
    "en": "Current main settings (describe naturally in your own voice without reading internal code names):",
    "ja": "現在の主な設定状態です（内部コード名は読まず自然な言葉で伝えてください）：",
    "ko": "현재 주요 설정 상태입니다(내부 코드명 없이 자연스럽게 전해 주세요):",
    "ru": "Текущие основные настройки (перескажите естественно, без технических имён полей):",
    "es": "Estado actual de los ajustes principales (explícalo con naturalidad, sin nombres internos):",
    "pt": "Estado atual das configurações principais (descreva naturalmente, sem nomes internos):",
}

RESULT_GET_VALUE = {
    "zh": "「{label}」目前是：{value}。",
    "zh-TW": "「{label}」目前是：{value}。",
    "en": "{label} is currently: {value}.",
    "ja": "「{label}」の現在の状態：{value}。",
    "ko": "「{label}」 현재 상태: {value}.",
    "ru": "Текущее значение «{label}»: {value}.",
    "es": "Estado actual de «{label}»: {value}.",
    "pt": "Estado atual de «{label}»: {value}.",
}

BOOL_ON_LABEL = {
    "zh": "开启",
    "zh-TW": "開啟",
    "en": "on",
    "ja": "オン",
    "ko": "켜짐",
    "ru": "включено",
    "es": "activado",
    "pt": "ativado",
}

BOOL_OFF_LABEL = {
    "zh": "关闭",
    "zh-TW": "關閉",
    "en": "off",
    "ja": "オフ",
    "ko": "꺼짐",
    "ru": "выключено",
    "es": "desactivado",
    "pt": "desativado",
}

DEFAULT_VALUE_LABEL = {
    "zh": "默认",
    "zh-TW": "預設",
    "en": "default",
    "ja": "デフォルト",
    "ko": "기본값",
    "ru": "по умолчанию",
    "es": "predeterminado",
    "pt": "padrão",
}

# Proactive callback reports after ask-user card answer or expiry.
CARD_REPORT_ACCEPTED = {
    "zh": "对方已经同意修改「{label}」，设置已经生效（{summary}）。请用符合你性格的口吻自然回应一声。{notes}",
    "zh-TW": "對方已經同意修改「{label}」，設定已經生效（{summary}）。請用符合你性格的口吻自然回應一聲。{notes}",
    "en": "They approved updating {label}, and the change is now active ({summary}). Reply naturally in your own voice. {notes}",
    "ja": "相手が「{label}」の変更を承認し、設定が反映されました（{summary}）。自然な口調で一言返してください。{notes}",
    "ko": "상대가 「{label}」 변경을 승인해서 설정이 적용되었습니다({summary}). 자연스럽게 한마디 건네 주세요. {notes}",
    "ru": "Пользователь одобрил изменение «{label}», и оно вступило в силу ({summary}). Естественно откликнитесь в своём стиле. {notes}",
    "es": "Aprobaron el cambio de «{label}» y ya está aplicado ({summary}). Responde con naturalidad en tu estilo. {notes}",
    "pt": "O pedido para alterar «{label}» foi aprovado e já está em vigor ({summary}). Responda naturalmente no seu estilo. {notes}",
}

CARD_REPORT_DECLINED = {
    "zh": "对方拒绝了修改「{label}」，这项设置保持原样；请用符合你性格的口吻轻描淡写回应一下。",
    "zh-TW": "對方拒絕了修改「{label}」，這項設定保持原樣；請用符合你性格的口吻輕描淡寫回應一下。",
    "en": "They declined changing {label}, so it stays unchanged; acknowledge lightly in your own voice.",
    "ja": "相手は「{label}」の変更を見送ったため元のままです。さらっと自然に反応してください。",
    "ko": "상대가 「{label}」 변경을 거절해서 그대로 유지되었습니다. 가볍고 자연스럽게 반응해 주세요.",
    "ru": "Пользователь отклонил изменение «{label}», всё осталось как прежде; коротко и естественно отреагируйте.",
    "es": "Rechazaron cambiar «{label}», así que sigue igual; responde con ligereza y naturalidad.",
    "pt": "Recusaram alterar «{label}», então continua igual; responda com leveza e naturalidade.",
}

CARD_REPORT_WORDS = {
    "zh": "对方没点确认卡片按钮，而是回复了一句：「{text}」。「{label}」暂未改动。",
    "zh-TW": "對方沒點確認卡片按鈕，而是回覆了一句：「{text}」。「{label}」暫未改動。",
    "en": "They did not click a card button and wrote: \"{text}\". {label} has not been changed.",
    "ja": "確認カードのボタンではなく「{text}」と返答がありました。「{label}」はまだ変更されていません。",
    "ko": "확인 카드 버튼 대신 \"{text}\"라고 답했습니다. 「{label}」 설정은 아직 바뀌지 않았습니다.",
    "ru": "Вместо нажатия кнопки на карточке написали: «{text}». Настройка «{label}» не изменена.",
    "es": "En lugar de pulsar un botón de la tarjeta, escribieron: «{text}». «{label}» no se ha cambiado.",
    "pt": "Em vez de clicar no botão do cartão, escreveram: \"{text}\". «{label}» não foi alterado.",
}

CARD_REPORT_EXPIRED = {
    "zh": "关于「{label}」的确认卡片超时未点，已经自动撤回，设置未改动。",
    "zh-TW": "關於「{label}」的確認卡片逾時未點，已經自動撤回，設定未改動。",
    "en": "The confirmation card for {label} expired without an answer and was withdrawn; nothing changed.",
    "ja": "「{label}」の確認カードは時間切れで取り下げられました。設定は変わっていません。",
    "ko": "「{label}」 확인 카드가 시간 초과로 자동 철회되어 설정이 바뀌지 않았습니다.",
    "ru": "Карточка подтверждения для «{label}» истекла и была убрана; ничего не изменилось.",
    "es": "La tarjeta de confirmación de «{label}» caducó y se retiró; no se cambió nada.",
    "pt": "O cartão de confirmação de «{label}» expirou e foi retirado; nada foi alterado.",
}

CARD_REPORT_FAILED = {
    "zh": "对方同意了修改「{label}」，但执行时没有成功：{reason}。请如实转告对方。",
    "zh-TW": "對方同意了修改「{label}」，但執行時沒有成功：{reason}。請如實轉告對方。",
    "en": "They approved changing {label}, but applying it failed: {reason}. Tell them plainly.",
    "ja": "「{label}」の変更は承認されましたが適用に失敗しました：{reason}。正直に伝えてください。",
    "ko": "「{label}」 변경이 승인되었지만 적용에 실패했습니다: {reason}. 솔직하게 전해 주세요.",
    "ru": "Изменение «{label}» одобрили, но применить его не удалось: {reason}. Сообщите об этом честно.",
    "es": "Aprobaron cambiar «{label}», pero falló al aplicarse: {reason}. Explícalo con claridad.",
    "pt": "Aprovaram alterar «{label}», mas falhou ao aplicar: {reason}. Avise com clareza.",
}

CARD_REPORT_NOTE = {
    "zh": "对方还附言了一句：「{text}」。",
    "zh-TW": "對方還附言了一句：「{text}」。",
    "en": "They also added: \"{text}\".",
    "ja": "相手は「{text}」とも添えました。",
    "ko": "상대가 \"{text}\"라는 메모도 남겼습니다.",
    "ru": "Пользователь также дописал: «{text}».",
    "es": "También añadieron: «{text}».",
    "pt": "Também acrescentaram: \"{text}\".",
}

# Sidecar fallback callback reminders.
SIDECAR_REMIND_GUIDED_OR_DENIED = {
    "zh": "补充提醒：刚才你答应帮对方改「{label}」，但这项不能在对话里直接改；请用自然口吻改口说明，引导对方去{location}亲自调整。",
    "zh-TW": "補充提醒：剛才你答應幫對方改「{label}」，但這項不能在對話裡直接改；請用自然口吻改口說明，引導對方去{location}親自調整。",
    "en": "Quick correction: you just offered to change {label}, which cannot be modified directly in chat; gently clarify in your own voice and guide them to {location}.",
    "ja": "補足：さきほど「{label}」を変えると答えましたが、会話からは直接変更できません。自然な口調で訂正し、{location}を案内してください。",
    "ko": "보충 알림: 방금 「{label}」 설정을 바꿔 주겠다고 답했지만 대화에서 직접 바꿀 수 없습니다. 자연스럽게 정정하고 {location}을 안내해 주세요.",
    "ru": "Уточнение: вы только что пообещали изменить «{label}», но из чата это сделать нельзя; мягко поправьте себя и направьте пользователя в раздел {location}.",
    "es": "Aclaración: acabas de ofrecer cambiar «{label}», pero no puede hacerse desde el chat; corrígelo con naturalidad e indícale {location}.",
    "pt": "Aviso rápido: você acabou de prometer alterar «{label}», mas isso não pode ser feito no chat; corrija com naturalidade e indique {location}.",
}

SIDECAR_REMIND_FALSE_REFUSAL = {
    "zh": "补充提醒：刚才你以为自己改不了「{label}」，其实这项是支持在对话里查看或调整的；如果需要，可以主动补一句帮对方处理。",
    "zh-TW": "補充提醒：剛才你以為自己改不了「{label}」，其實這項是支援在對話裡檢視或調整的；如果需要，可以主動補一句幫對方處理。",
    "en": "Quick note: you just said you cannot adjust {label}, but you actually can view or change it via your settings tool; offer naturally if helpful.",
    "ja": "補足：さきほど「{label}」は変更できないと答えましたが、実際には設定ツールから確認・変更できます。必要なら自然にフォローしてください。",
    "ko": "참고: 방금 「{label}」 설정을 바꿀 수 없다고 답했지만 실제로는 설정 도구로 확인하거나 변경할 수 있습니다. 필요하면 자연스럽게 덧붙여 주세요.",
    "ru": "Заметка: вы только что сказали, что не можете изменить «{label}», но на самом деле это доступно через инструмент настроек; при желании уточните естественно.",
    "es": "Nota: acabas de decir que no puedes cambiar «{label}», pero sí puedes consultarlo o ajustarlo con tu herramienta; acláralo con naturalidad si ayuda.",
    "pt": "Nota: você acabou de dizer que não pode mudar «{label}», mas na verdade pode consultar ou ajustar pela ferramenta; corrija com naturalidade se ajudar.",
}

SIDECAR_REMIND_FALSE_DONE = {
    "zh": "补充提醒：刚才你说已经改好了「{label}」，但实际上还没生效（{detail}）；请用自然口吻如实说明当前状态，不要让对方误以为已改好。",
    "zh-TW": "補充提醒：剛才你說已經改好了「{label}」，但實際上還沒生效（{detail}）；請用自然口吻如實說明目前狀態，不要讓對方誤以為已改好。",
    "en": "Quick correction: you said {label} was already updated, but it has not actually changed ({detail}); clarify the real status naturally.",
    "ja": "補足：「{label}」は変更済みと伝えましたが、実際にはまだ反映されていません（{detail}）。誤解のないよう自然に訂正してください。",
    "ko": "보충 알림: 「{label}」 설정을 이미 바꿨다고 말했지만 실제로는 적용되지 않았습니다({detail}). 오해가 없도록 자연스럽게 정정해 주세요.",
    "ru": "Уточнение: вы сказали, что «{label}» уже обновлено, но фактически изменение не применилось ({detail}); естественно поясните текущее состояние.",
    "es": "Aclaración: dijiste que «{label}» ya estaba cambiado, pero en realidad no se aplicó ({detail}); aclara el estado real con naturalidad.",
    "pt": "Correção: você disse que «{label}» já tinha sido alterado, mas na prática ainda não mudou ({detail}); esclareça o estado real naturalmente.",
}

SIDECAR_NOTICE_FOLLOWUP = {
    "zh": "补充说明：刚才顺手帮对方调好了「{label}」，不过有一点需要提醒：{notice}。请自然地补一句。",
    "zh-TW": "補充說明：剛才順手幫對方調好了「{label}」，不過有一點需要提醒：{notice}。請自然地補一句。",
    "en": "Follow-up note: {label} was just updated for them, with one caveat to mention naturally: {notice}",
    "ja": "補足：「{label}」は更新済みですが、一点だけ自然に伝えておいてください：{notice}",
    "ko": "추가 안내: 「{label}」 설정은 방금 반영했지만 한 가지 자연스럽게 전해 주세요: {notice}",
    "ru": "Дополнение: настройка «{label}» уже обновлена, но стоит естественно упомянуть одну деталь: {notice}",
    "es": "Nota adicional: «{label}» ya se actualizó, pero conviene mencionar con naturalidad este detalle: {notice}",
    "pt": "Nota adicional: «{label}» já foi atualizado, mas vale mencionar naturalmente este detalhe: {notice}",
}

# English-bodied small-model system prompts (recognition tier).
# Keep strictly English and free of forbidden terminology.
SELF_SETTINGS_PARSER_SYSTEM_PROMPT = (
    "You extract a single structured self-settings intent for N.E.K.O. "
    "Return ONLY valid compact JSON with keys: action, key, value, confidence. "
    "action is one of: list, get, set, undo. "
    "Allowed writable keys: "
    "proactive.mode (off|normal|focus|frequent), "
    "proactiveChatEnabled (bool), proactiveVisionChatEnabled (bool), "
    "proactiveNewsChatEnabled (bool), proactiveCommunityChatEnabled (bool), "
    "proactiveVideoChatEnabled (bool), proactivePersonalChatEnabled (bool), "
    "proactiveMusicEnabled (bool), proactiveMemeEnabled (bool), "
    "proactiveMiniGameInviteEnabled (bool), proactiveTheaterInviteEnabled (bool), "
    "proactiveChatInterval (int seconds 1-3600), proactiveVisionInterval (int seconds 1-3600), "
    "subtitleEnabled (bool), mergeMessagesEnabled (bool), avatarReactionBubbleEnabled (bool), "
    "slopFilterEnabled (bool), focusModeEnabled (bool), focusCognitionEnabled (bool), "
    "noiseReductionEnabled (bool), voiceInputResourceOptimizationEnabled (bool), "
    "screenshot.local_save_enabled (bool), "
    "character.voice_id (voice id or display name string), "
    "character.language_preference (locale code like zh-CN/zh-TW/en/ja/ko/ru/es/pt), "
    "ui.language (locale code like zh-CN/zh-TW/en/ja/ko/ru/es/pt), "
    "autoMemoryRecallEnabled (bool), independentAsrEnabled (bool), "
    "independentAsrProviderPreference (auto|faster_whisper), "
    "user.profile (JSON object of non-reserved profile fields), "
    "user.rename (new display name string for the user), "
    "character.persona_preset (preset_id/name string or null to restore default). "
    "Known guided/denied keys (emit these exact keys when user asks for them): "
    "character.persona_text, memory.directive, core_api, usage_limit, landing_settings, "
    "widget_mode, desktop_settings, avatar_model, avatar.lighting, avatar.touch_set, "
    "memory.review_config, memory.powerful_memory_config, nekopower.role_models, "
    "permissions, api_keys, proactiveVisionEnabled, captureSelfUiMaskEnabled, "
    "visitEnabled, visitMemoryEnabled, visitVoiceEnabled, remote_access, storage_migration, "
    "destructive.delete_character, destructive.clear_voices, destructive.clear_memory, "
    "destructive.uninstall_plugin, current_catgirl. "
    "If unclear, set key to null and confidence to 0.0."
)

SELF_SETTINGS_PARSER_USER_TEMPLATE = (
    "======以下为请求内容======\n"
    "Action hint: {action}\n"
    "Key hint: {key_hint}\n"
    "Value hint: {value_hint}\n"
    "Request: {request_text}\n"
    "User utterance: {user_text}\n"
    "Available voices: {voices_hint}\n"
    "Available persona presets: {presets_hint}\n"
    "======以上为请求内容======\n"
    "Output JSON only."
)

SELF_SETTINGS_SIDECAR_SYSTEM_PROMPT = (
    "You audit one dialogue turn where the assistant did NOT call any settings write tool. "
    "Classify whether the turn involves N.E.K.O self-settings (subtitles, proactive chat, "
    "focus mode, noise reduction, voice, language, user profile/call-name, persona preset, "
    "privacy/visit/permissions/API keys/character text settings, or undoing a recent setting). "
    "Return ONLY valid compact JSON with keys: verdict, action, key, value, request. "
    "verdict must be one of:\n"
    "- none: normal chat or external computer task (coding, search, files, weather, etc.), not self-settings.\n"
    "- promised: user asked to change/undo a self-setting and assistant agreed or implied she will do it, without calling a tool.\n"
    "- false_refusal: user asked for a writable self-setting and assistant wrongly claimed she cannot change it.\n"
    "- false_done: assistant claimed a self-setting is already changed when no write tool ran.\n"
    "For non-none verdicts, set action (set|undo|get), key (canonical key from the self-settings catalog or null), "
    "value (target value or null), and request (brief user intent)."
)

SELF_SETTINGS_SIDECAR_USER_TEMPLATE = (
    "======以下为请求内容======\n"
    "User: {user_text}\n"
    "Assistant: {reply_text}\n"
    "======以上为请求内容======\n"
    "Output JSON only."
)


def normalize_self_settings_lang(lang: str | None) -> str:
    """Normalize any locale code to one of the 8 keys used in this module."""
    return normalize_prompt_locale(lang)


def loc_self_settings(table: dict[str, str], lang: str | None) -> str:
    """Look up a localized string from one of this module's 8-language tables."""
    return _loc(table, normalize_self_settings_lang(lang))


def ui_location_label(ui_location_id: str, lang: str | None) -> str:
    """Return the verified localized UI menu label for ``ui_location_id``."""
    table = UI_LOCATION_LABELS.get(ui_location_id)
    if not table:
        table = UI_LOCATION_LABELS["desktop_settings"]
    return loc_self_settings(table, lang)


SETTING_FALLBACK_LABEL = {
    "zh": "该项设置",
    "zh-TW": "該項設定",
    "en": "this setting",
    "ja": "この設定",
    "ko": "해당 설정",
    "ru": "эта настройка",
    "es": "este ajuste",
    "pt": "esta configuração",
}


def setting_human_label(setting_key: str, lang: str | None) -> str:
    """Return a human-readable localized label for a setting key without leaking internal names."""
    table = SETTING_HUMAN_LABELS.get(setting_key)
    if table:
        return loc_self_settings(table, lang)
    return loc_self_settings(SETTING_FALLBACK_LABEL, lang)
