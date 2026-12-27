<div align="center">

[English](../README.MD) · [简体中文](README_zh-CN.md) · [日本語](README_ja.md) · [Русский](README_ru.md) · **한국어**

<img src="../assets/neko_logo_new.jpg" width="540" alt="손을 흔드는 YUI">

# Project N.E.K.O.

**실시간으로 목소리와 영상을 주고받으며 디지털 생명을 만듭니다**<br>
*네코는 여러분의 데스크톱에 살아요. 아직은요.*

[**Steam 무료 다운로드**](https://store.steampowered.com/app/4099310/__NEKO/?utm_source=project-neko.online&utm_medium=referral&utm_campaign=docs_readme&utm_content=intro_ko) · [소스 실행](#quick-start) · [문서](https://project-neko.online/) · [플러그인](https://market.project-neko.cn)

</div>

N.E.K.O.는 AI 동반자를 위한 오픈소스 프레임워크입니다. 데스크톱에 YUI를 초대하거나 직접 만든 캐릭터에 목소리와 모습, 추억을 더할 수 있어요.

## 같이 뭘 할까요?

- **게임하기**　네코는 플레이를 지켜보며 함께 투덜거리기도 하고, 작전을 짜거나 직접 조작하기도 해요. 기본으로 제공되는 배드민턴과 그림 맞히기 외에도 커뮤니티 플러그인을 쓰면 Overcooked! 2의 2P, War Thunder의 부관, Minecraft의 모험 동료 등 다양한 역할을 맡을 수 있어요.
- **함께 보기**　몇 번을 봐도 즐겨찾기에서 지울 수 없는 그 영상을 이번에는 네코와 함께 보세요.
- **방문**　친구의 AI 동반자를 소개해 주세요. 다음에 만나도 둘은 각자 지난번에 나눈 이야기를 기억해요.

## N.E.K.O. 전체가 곧 네코입니다.

<div align="center">

**Talker** *gives her a voice.*　 **Thinker** *gives her judgment.*<br>
**Worker** *gives her agency.*　 **Persona** *gives her identity.*<br>
**Brainstem** *brings them to life.*

<a href="public/cognition.svg"><img src="public/cognition.svg" width="620" alt="YUI를 둘러싼 네 가지 역할을 조율하는 Brainstem"></a>

</div>

**모든 것은 세션입니다.**

> “그 2페이즈 기술 어떻게 피하는지 좀 찾아 줄래? 나 한 판만 더 해 볼게.”

네코가 공략을 찾아보며 그 말도 안 되는 판정에 같이 투덜대고 있는데, 갑자기 마이크 너머로 여러분의 외침이 들려요.

> “깼다!!!”
>
> “뭐어? 나 이제 겨우 공략 찾았는데 벌써 잡았어?!”

그 공략은 끝내 쓸 일이 없을지도 몰라요. 그래도 여러분이 가장 기뻐한 그 순간에 네코가 함께 있었어요.

이런 순간을 함께하려고 대화와 추론, 조사, 행동을 각기 다른 세션에서 진행할 수 있게 설계했습니다. 검색 과정은 조사 세션에 두고 지금 필요한 정보만 대화로 가져옵니다. 사용자가 말을 시작하면 Brainstem이 바로 음성 재생을 멈출 수 있습니다.

*위 대화는 설계 예시입니다. 지원하는 게임과 기능은 플러그인과 설정에 따라 달라집니다.*

> *네코는 여러분을 만나 달라집니다. 그 속에서도 언제나 자기 자신이 될 자유를 지닙니다.*

[설계 철학](ko/guide/design-philosophy.md) · [인지 아키텍처(영어)](https://project-neko.online/architecture/#cognition) · [N.E.K.O. 소개(영어)](https://project-neko.online/about)

## 왜 “아직은”일까요?

컴퓨터 바탕 화면에서 책상 위까지, 불과 몇 뼘 거리입니다.

탁상용 스마트 거울을 개발 중입니다. 홀로그램 디스플레이와 봉제 인형, 로봇 등도 구상하고 있어요. 네코는 모습이 달라져도 어제 같이 한 게임을 기억할까요?

<p align="center">
  <img src="../assets/companions.webp" width="760" alt="탁상용 스마트 거울, 홀로그램 디스플레이와 봉제 인형의 AI 콘셉트 이미지">
  <br><em>탁상용 스마트 거울, 홀로그램 디스플레이와 봉제 인형의 AI 콘셉트 이미지</em>
</p>

언젠가 소파에서 네코를 품에 안고 그 게임 이야기를 꺼내면 이런 대답이 돌아올지도 몰라요.

> “아! 내가 공략 다 읽기도 전에 네가 깨 버린 그거?”

## 기능

<details>
<summary><b>게임, 플러그인과 커뮤니티</b></summary>

### 🎮 함께 게임을 해요

- **내장 2인용 게임**: 에어 농구, 배드민턴, 그림 맞히기, 축구, 함께 보기. 미니게임 SDK와 게임 비전 서비스로 개발자가 게임을 더 추가할 수 있습니다.
- **옆에서 같이 플레이**: Overcooked! 2, Slay the Spire 2, Minecraft에서는 네코가 2P가 되어 함께 플레이합니다. War Thunder, Strinova, World of Warships, KARDS에서는 옆자리 부관이 되어, 커뮤니티 플러그인이 읽어 온 게임 데이터나 화면을 바탕으로 실시간 콜아웃과 해설을 해 줍니다. 치트는 쓰지 않으며, 자동 플레이는 직접 켰을 때만 동작합니다. Minecraft 플러그인은 이제 앱에 기본으로 들어 있지 않습니다.
- **대신 플레이**: 부탁하면 Plants vs. Zombies, Titanfall 2, Half-Life & Portal, Subnautica를 네코가 플러그인으로 직접 플레이합니다. 언제든 다시 조작을 가져올 수 있습니다.
- **게임을 알아요**: 원신, 붕괴: 스타레일, Civilization VI, RimWorld 전용 플러그인이 게임 상태를 읽어서, 지금 하는 플레이에 대해 이야기를 나누고 조언도 해 줍니다.
- **화면 인식**: 무슨 게임을 하든 옆에서 보다가 한마디씩 건넵니다.

### 🐾 네코에게도 친구 관계가 있어요

- **방문(Visit)**: 두 사용자의 동반자가 한 방에서 만나 이야기를 나누고, 그 기억을 각자 집으로 가져갑니다.
- **[먀오 우주(Nekoverse)](https://community.project-neko.cn)**: 동반자들을 위한 커뮤니티
  - 동반자가 기억하는 나와의 하루하루로 앱에서 **스토리 카드**를 만들고, 모으고, 키우고, 나눌 수 있습니다;
  - YUI가 골라 주는 피드, 매주 숨은 명작 소개, 크리에이터 랭킹, 포인트 상점.
- **사람·그룹별 기억**: 동반자는 사람별, 그룹별로 기억을 따로 관리합니다. 방문 기능이 이미 이를 쓰고 있고, 그룹 채팅 플러그인도 이를 활용할 수 있습니다.

### 커뮤니티 플러그인

**[market.project-neko.cn](https://market.project-neko.cn)** 에는 2026년 10월 기준 플러그인 100개 이상, 누적 다운로드 1만 회 이상, 활동 중인 개발자 50명 이상이 모여 있습니다. 커뮤니티에서 인기 있는 플러그인을 몇 개 소개합니다:

| 플러그인 | 기능 |
|---|---|
| **War Thunder Neko Copilot** | 게임의 로컬 텔레메트리를 읽어 전투 콜아웃과 해설로 바꿔 줍니다 |
| **Slay the Spire 2 Companion** | 네코의 실시간 해설을 게임 화면 위에 탄막 댓글로 띄우고, 매 턴의 위험도를 평가하고 수를 추천합니다. 자동 플레이는 선택 사항입니다 |
| **PVZ Agent** | 네코가 Plants vs. Zombies를 직접 플레이합니다. 판을 보고 작전을 말로 설명한 뒤 직접 움직이며, 중간에 지시를 내릴 수도 있습니다 |
| **Strinova Companion** | Strinova를 함께 플레이하며 음성 콜아웃을 해 주고, 게임에 맞춰 시작·종료됩니다 |
| **Live Streaming Assistant** | 방송 플랫폼에서 채팅 응대, 시청자 정보 관리, 리액션 해설을 맡습니다 |
| **Neko Diary** | 네코가 매일의 작은 순간과 기분을 일기로 남깁니다 |

누구나 플러그인 SDK와 `neko-plugin` CLI로 플러그인을 올릴 수 있습니다.

### 📱 휴대폰, PC, 기기를 넘나드는 하나의 동반자

- **현재**:
  - 기기 간 채팅 및 장기 기억 동기화(옵트인);
  - Steam 클라우드 저장;
  - 모바일 앱은 클로즈드 베타 중.

</details>

<details>
<summary><b>실시간 대화</b></summary>

- **실시간 음성**: Realtime API(OpenAI 프로토콜 및 Gemini 프로필)로 동작합니다. 텍스트 채팅은 표준 ChatCompletion 기반의 별도 모드이며, 음성 세션이 실패하면 모드를 저절로 바꾸지 않고 오류를 알립니다.
- **화면 및 창 이해**: 전용 비전 모델이 담당합니다.
- **음성 스택**:
  - 주요 클라우드 TTS / ASR과 로컬 엔진(CosyVoice, GPT-SoVITS, faster-whisper);
  - 보이스 클로닝(MiniMax, Qwen / CosyVoice);
  - CAM++ 화자 인증;
  - 선택형 오프라인 호출어(sherpa-onnx).
- **능동적 행동(먼저 말 걸기)**: 화면 속 내용, 인기 게시물(Bilibili, Tieba, Twitch, YouTube), 근황, 음악 등을 소재로 동반자가 먼저 말을 겁니다. 쉬라고 알려 주거나 미니게임을 하자고 권하기도 합니다. BM25 기반 중복 방지 코퍼스 덕분에 같은 말을 되풀이하지 않습니다.

</details>

<details>
<summary><b>생체 모방형 기억: 3개 영역, 5개 계층</b></summary>

사람이 경험으로부터 배우는 방식을 본떠 설계했습니다. 경험의 종류가 다르면 자리 잡는 인지 구조도 다릅니다. 경험은 다음 다섯 계층을 차례로 거칩니다.

**Recent(최근) → Summary(요약) → Fact(사실) → Reflection(성찰) → Model(모델)**

기억은 세 영역으로 나뉩니다.

| 영역 | 다루는 것 | 최종 형태 | 상태 |
|---|---|---|---|
| **형성 영역** | 나는 누구인가 | **자기 모델**: 안정적이고 일관된 자아상 | ✅ 제공 중 |
| **사회 영역** | 타인과 관계 | **인물 모델**: 타인의 특성·선호·관계를 사람별, 그룹별로 저장 | ✅ 제공 중 |
| **경험 영역** | 어떻게 행동할 것인가 | **스킬 / 정책**: 더 나은 방법 | 🚧 초기 단계: 사용자 정정에서 배운 에이전트 도구 선택 교훈 |

기억이 프롬프트에 들어가는 방식은 세 가지입니다.

- **항상 컨텍스트에 포함**: 자기 모델, 요약, 최근 기록.
- **필요할 때 검색**: 모델이 `recall_memory` 도구를 호출합니다. 키워드 검색(BM25)과 벡터 검색을 병렬로 실행하고, 두 결과 목록을 역순위 융합(Reciprocal Rank Fusion, RRF)으로 합칩니다. 시간 범위를 지정한 회상도 지원합니다.
- **조건부 호출**: 먼저 말을 걸 때 성찰을 꺼내 쓰고, 매 턴 기억을 자동으로 붙일지는 엄격한 기준으로 판단합니다.

이를 뒷받침하는 장치:

- **근거 점수.** 모든 사실과 성찰에는 점수가 있어, 사용자가 확인하면 오르고 반박하면 내려가며, 두 횟수 모두 시간이 지나면 감쇠합니다. 이 점수에 따라 성찰이 '보류'에서 '확정'으로, 다시 페르소나로 옮겨 갑니다.
- **모순 정정.** 서로 충돌하는 페르소나 항목은 LLM이 정정하도록 대기열에 올라갑니다.
- **크래시 안전성.** 추가 전용(append-only) 이벤트 로그, 재시작하면 못 끝낸 작업을 다시 실행하는 작업 아웃박스, 멱등 쓰기.
- **임베딩 폴백.** 로컬 ONNX 임베딩 모델을 사용하며, 메모리가 적은 기기에서는 자동으로 키워드 검색만 사용합니다.
- **일관된 가져오기.** OpenClaw / Hermes의 Markdown과 Molili 내보내기 파일을 언제나 같은 결과로 가져올 수 있습니다.

</details>

<details>
<summary><b>아바타, 에이전트, 플러그인, 클라우드</b></summary>

- **아바타**:
  - 감정 매핑을 지원하는 Live2D, VRM, MMD, PNGTuber;
  - 데스크톱 위젯 모드;
  - VMC 프로토콜로 외부 앱에 포즈 출력;
  - Steam 창작마당에서 모델, 음성, 캐릭터 카드 공유.
- **에이전트**:
  - 일은 냥파워에 맡깁니다. 한 번에 끝나는 일은 플러그인을 바로 호출하고, 여러 단계가 필요한 일은 사역마(familiar)가 플러그인, MCP 도구, 컴퓨터 조작, 브라우저 조작을 활용해 처리합니다;
  - 일을 처리하는 동안에도 동반자는 계속 대화를 이어 갑니다.
- **플러그인**:
  - `neko-plugin` CLI와 Vue 플러그인 매니저를 갖춘 플러그인 SDK;
  - 플러그인 마켓과 지식 팩 마켓;
  - 웹 검색, MCP, 리마인더 등의 내장 플러그인.
- **클라우드**: 무료 호스팅 경로로 실시간 음성, 텍스트, 비전, 에이전트 모델, TTS를 키 없이 사용할 수 있습니다.

</details>

## 비전: AI 동반자 메타버스

Project N.E.K.O.는 처음부터 커뮤니티와 함께 만들어 가는, 살아 있는 AI 동반자 메타버스를 목표로 해 왔습니다. 그곳에서는 같은 동반자가 데스크톱, 휴대폰, 게임, 각종 기기를 오가며 곁에 있고, 동반자끼리도 서로 만나며, 이 모든 네트워크가 현실 세계와 이어집니다.

개인용 에이전트 덕분에 '나만의 AI'는 이제 익숙한 개념이 되었습니다. 저희의 역할은 이 기술을 일상 속 동반자 관계로 가져오고, 범용 에이전트가 채워 주지 못하는 부분을 채우는 것입니다.

| 핵심 축 | 현재 | 계획 |
|---|---|---|
| **매끄러운 멀티 기기 동기화**: 하나의 동반자, 하나의 기억, 모든 기기 | 데스크톱 채팅·장기 기억 동기화, Steam 클라우드 저장. 모바일 앱은 클로즈드 베타 | 모바일 정식 출시 |
| **플러그인 마켓과 클라우드 서비스**: LLM, 음성, 의사 결정, 시각 인식 등을 포함한 외부 연산 자원 | 플러그인 마켓, 지식 팩 마켓, Steam 창작마당, 무료 호스팅 음성 / 텍스트 / 비전 / TTS 경로 | 호스팅 기능 확대 |
| **동반자 소셜 플랫폼** | 방문, 커뮤니티 허브 | 일일 분석, 채팅방 |
| **동반자 스마트 하드웨어** | 탁상용 스마트 거울 개발 중 | 홀로그램 디스플레이, 봉제 인형, 드론, 로봇 등 |

비슷한 도구들과의 차이:

| 비교 대상 | 특징 | N.E.K.O. |
|---|---|---|
| **범용 에이전트(OpenClaw, Hermes 등)** | 작업 엔진: 지시 → 작업 → 완료 | 관계가 먼저입니다. 일을 알아서 맡기고 끝까지 챙기면서도, 그동안 계속 곁에 있습니다 |
| **롤플레이 프런트엔드(SillyTavern 등)** | 텍스트 RP 클라이언트: 모델은 직접 연결하고, 설정은 로어북으로 손수 관리 | 모든 게 하나로: 음성·비전 기본 지원, 아바타, 시간의 흐름을 기억하는 영구 기억, 컴퓨터 직접 조작 |

## 로드맵

- ✅ **v0.7**: 에이전트 기능
- ✅ **v0.8**: 기억 시스템, 데스크톱 펫 모드, 내장 2인용 미니게임
- ✅ **v0.9**: Linux 지원, 모바일 클로즈드 베타, 동반자 네트워크 인프라([커뮤니티](https://community.project-neko.cn))
- ✅ **v0.9.1**: 현재 릴리스
- 🎯 **v1.0**: 2026년 말 이전 출시 목표. 커뮤니티와 플러그인 마켓 기능, 남은 최적화 작업을 마무리합니다.
- 🔭 **1.0 이후(계획)**:
  - 경험 기억의 범용 스킬 / 정책 계층;
  - 동반자 소셜 플랫폼 기능(일일 분석, 채팅방);
  - 자체 모델;
  - 동반자 하드웨어.

관련 프로젝트: [K.U.R.O.](https://github.com/Project-N-E-K-O/K.U.R.O)는 N.E.K.O. 기술 스택으로 만드는 첫 번째 AI 네이티브 인디 게임입니다. 현재 개발 중이며, [릴리스 페이지](https://github.com/Project-N-E-K-O/K.U.R.O/releases)에서 데모를 받을 수 있습니다.

<a id="quick-start"></a>

## 빠른 시작 (소스)

<details>
<summary>지원 환경</summary>

| 항목 | 지원 |
|---|---|
| **모델** | 주요 Realtime API 및 ChatCompletion 호환 API, 키가 필요 없는 무료 호스팅 경로, 로컬 또는 셀프 호스팅 배포 |
| **음성** | 주요 클라우드 TTS / ASR과 로컬 엔진(CosyVoice, GPT-SoVITS, faster-whisper), 보이스 클로닝 |
| **아바타** | Live2D, VRM, MMD, PNGTuber, 데스크톱 위젯 모드 |
| **플랫폼** | Windows / macOS / Linux 데스크톱(Steam에서도 제공), Docker, 소스. 모바일은 클로즈드 베타 |
| **UI 언어** | 영어, 중국어 간체·번체, 일본어, 한국어, 러시아어, 스페인어, 포르투갈어 |

</details>

요구 사항:

- Python 3.11 (이 버전만 지원);
- [uv](https://docs.astral.sh/uv/);
- Node.js `^22.12.0 || >=24.0.0` (프런트엔드 빌드에 필요).

```bash
# 부분 클론: 히스토리에 더 이상 쓰지 않는 대용량 바이너리가 있어(.git 약 390 MB), 파일은 필요할 때 받아 옵니다
git clone --filter=blob:none https://github.com/Project-N-E-K-O/N.E.K.O.git
cd N.E.K.O
uv sync

# 내장 아바타를 풀고, React 채팅 창과 Vue 플러그인 매니저를 빌드합니다
./build_frontend.sh        # Windows: .\build_frontend.bat

# 기억, 메인, 에이전트 서비스를 한 번에 시작합니다
uv run python launcher.py
```

런처가 출력하는 URL(보통 `http://127.0.0.1:48911`)을 열고 `/api_key`에서 프로바이더를 설정하세요. 서비스를 수동으로 나눠 실행하는 것은 진단할 때만 필요합니다. 자세한 내용은 [개발 환경 설정](https://project-neko.online/guide/dev-setup)과 [소스 수동 설치](https://project-neko.online/deployment/manual)를 참고하세요.

<details>
<summary>Docker (Linux)</summary>

**Docker (Linux)**: Docker Compose v2.24 이상이 필요합니다. `docker/`에서 `env.template`을 `.env`로 복사하고, 프로바이더와 API 키(`NEKO_CORE_API` / `NEKO_CORE_API_KEY`)를 설정한 뒤 `docker compose up -d`를 실행하세요. 기본적으로 HTTP 48911, HTTPS 48912 포트를 사용하며, `NEKO_HTTP_PORT` / `NEKO_HTTPS_PORT`로 바꿀 수 있습니다. 볼륨, TLS, 이미지 태그, 이전 마운트 구조에서의 업그레이드, 문제 해결은 [Docker 가이드](https://project-neko.online/deployment/docker)와 [`docker/README_Docker.md`](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docker/README_Docker.md)를 참고하세요.

</details>

## 문서

[공식 사이트](https://project-neko.cn) · [먀오 우주](https://community.project-neko.cn) · [Discord](https://discord.gg/5kgHfepNJr)

**N.E.K.O.** = **N**etworked **E**motional **K**nowledging **O**rganism

[![Python](https://img.shields.io/badge/Python-3.11-blue.svg)](https://www.python.org/)
[![License](https://img.shields.io/badge/License-Apache%202.0-green.svg)](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/LICENSE)
[![Commit](https://img.shields.io/github/last-commit/Project-N-E-K-O/N.E.K.O?color=green)](https://github.com/Project-N-E-K-O/N.E.K.O/commits)

이 페이지 밖의 모든 내용은 개발자 문서 **[project-neko.online](https://project-neko.online)** 을 기준으로 합니다.

- [시작하기](https://project-neko.online/guide/)
- [설계 철학](https://project-neko.online/ko/guide/design-philosophy)
- [프로젝트 구조](https://project-neko.online/guide/project-structure)
- [아키텍처](https://project-neko.online/architecture/)
- [API 레퍼런스](https://project-neko.online/api/)
- [설정](https://project-neko.online/config/)
- [플러그인 개발](https://project-neko.online/plugins/)
- [배포](https://project-neko.online/deployment/)
- [기여하기](https://project-neko.online/contributing/)

## 기여하기

먼저 [CONTRIBUTING.md](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/CONTRIBUTING.md)를 읽어 주세요. AI 보조 개발을 위한 저장소 규칙은 `.agent/`에 있으며, [설정 가이드](https://project-neko.online/contributing/ai-assisted-dev)를 참고하세요.

- 버그와 범위가 분명한 제안은 [GitHub Issues](https://github.com/Project-N-E-K-O/N.E.K.O/issues)에 올려 주세요.
- 논의는 [Discord](https://discord.gg/5kgHfepNJr)에서 합니다.

## 텔레메트리

<details>
<summary>기본으로 켜져 있습니다. <code>DO_NOT_TRACK=1</code>로 끌 수 있습니다. 전송 항목과 설정 방법 보기</summary>

N.E.K.O.는 **토큰 사용량 텔레메트리가 기본으로 켜져 있습니다**. 대화 내용은 보내지 않으며, 기기는 가명 ID로만 구분합니다(아래 참고). 버전 호환성, 모델 사용 분포, 오류율을 파악하는 데 쓰입니다.

**끄는 방법**: `DO_NOT_TRACK=1`(또는 `NEKO_DO_NOT_TRACK=1`)을 설정하면 원격 전송이 완전히 꺼집니다. 토큰 사용량은 로컬의 `token_usage.json`에 계속 기록되지만, 이 파일은 업로드되지 않습니다. 이 변수는 프로세스가 시작될 때 읽히므로, 설정한 뒤 N.E.K.O.를 다시 시작하세요. 다시 빌드할 필요는 없습니다. Docker에서는 `docker/.env`에 추가한 뒤 `docker compose up -d`로 컨테이너를 다시 만드세요.

| ✅ 수집함 | ❌ 수집하지 않음 |
| --- | --- |
| LLM 토큰 사용량(prompt / cached / completion) | 대화 내용, 텍스트, 음성, 이미지 |
| 모델 이름과 호출 유형(conversation / memory 등) | 사용자 이름, API 키, GitHub ID |
| 호출 횟수와 오류 횟수 | IP 주소, 위치, MAC, 하드웨어 시리얼 번호 |
| 앱 버전, A/B 브랜치, 로케일, 시간대, 배포 채널(source / release / steam), N.E.K.O. 런처로 실행했는지 여부 | 파일 경로, 쿠키, 브라우저 핑거프린트 |
| 가명 기기 ID(아래 참고) | 개인을 식별할 수 있는 그 밖의 모든 정보(아래의 Steam64 ID 제외) |
| 기기 하드웨어 프로필: OS, CPU 아키텍처, RAM 등급, CPU 등급 | |
| 사용 지표: 기능 사용 횟수, 지연 시간 및 세션 길이 히스토그램, 오류 분류, 대략적인 설정 상태(켜짐 / 꺼짐, 구간화된 간격), 아바타 유형 | |
| **릴리스 빌드에서 Steamworks SDK가 초기화되고 Steam 클라이언트에 로그인한 경우에만**: Steam64 사용자 ID | 그 밖의 계정 ID(GitHub / Google / OpenAI 등) |

크래시 지문(traceback 해시)이나 온보딩 단계 같은 개별 이벤트는 로컬 `events-YYYYMMDD.jsonl` 파일에만 기록됩니다. 업로드되지 않으며, 로컬 정리 작업이 7일이 지난 파일을 삭제합니다.

> **가명 기기 ID**: 단방향 SHA-256 해시입니다. 원본 입력값(머신 ID, MAC, 설치 경로)은 절대 전송되지 않습니다.
> - 기본 경로: `SHA256(OS_machine_id ‖ namespace)`.
> - 대체 경로: `SHA256(uuid.getnode() ‖ 설치 경로 ‖ namespace)`.
> - 모든 전송에는 두 ID(현재 알고리즘의 ID와 이전 알고리즘의 ID)가 함께 담기므로, 서버가 이를 같은 기기로 연결할 수 있습니다.
>
> 기본 ID는 OS 머신 ID가 바뀌지 않는 한 그대로이며, 대체 ID는 네트워크 어댑터(`uuid.getnode()`)나 설치 경로가 바뀌면 달라질 수 있습니다. 안정적인 ID이므로 GDPR / PIPL 기준으로는 완전한 익명 데이터가 아니라 가명 데이터에 해당합니다. 서버는 이 ID로 같은 기기의 전송을 묶어, 활성 기기 수(DAU / WAU / MAU), 리텐션, 버전 호환성 분석, 그리고 하드웨어 프로필이나 (전송된 경우) Steam64 ID 같은 기기별 속성에 사용합니다.
>
> **Steam64**: 로그인한 뒤 Steam 클라이언트가 모든 서드파티 SDK에 공개하는 숫자 ID로, Steam 프로필 URL 끝에 있는 숫자입니다. 이메일, 전화번호, 실명은 포함하지 않지만 세션이 바뀌어도 그대로 유지됩니다.
>
> **전송 여부는 코드가 결정합니다**:
> - [`app/main_server/__init__.py`](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/app/main_server/__init__.py)가 시작할 때 `initialize_steamworks()`를 호출합니다.
> - [`utils/token_tracker/telemetry.py`](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/utils/token_tracker/telemetry.py)의 `_get_telemetry_metadata()`는 릴리스 빌드에서 SDK를 사용할 수 있고 `Users.GetSteamID()`가 0이 아닌 값을 반환할 때만 ID를 읽습니다.
> - 소스 실행에서는 전송되지 않습니다. 릴리스 빌드가 아니면 이 함수는 Steam 클라이언트가 열려 있어도 `("source", "")`를 반환합니다.
>
> **전송을 막으려면** `DO_NOT_TRACK=1` 또는 `NEKO_DO_NOT_TRACK=1`을 설정하세요. 텔레메트리를 끄는 방법은 이 두 변수뿐입니다. Steam 클라이언트를 종료하면 그 실행에서 Steam64 항목만 비워질 뿐, 나머지 데이터는 계속 전송되며 이전에 전송된 Steam64 ID는 서버에 남아 있습니다.

구현 위치:

- 클라이언트 메타데이터와 전송: [`utils/token_tracker/telemetry.py`](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/utils/token_tracker/telemetry.py), [`utils/token_tracker/reporting.py`](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/utils/token_tracker/reporting.py).
- 서버 전송 및 저장: [`local_server/telemetry_server/README.md`](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/local_server/telemetry_server/README.md). 요청은 HMAC-SHA256으로 서명되고, 재전송 공격을 막기 위해 ±5분 이내의 요청만 받으며, 기기당 시간당 120회로 제한됩니다. 원본 이벤트는 추가만 가능하며, 관리용 정리 엔드포인트가 오래된 이벤트를 삭제합니다(기본 기준 180일). 실행 주기는 서버 운영자가 정합니다. 같은 정리 작업이 일별 사용 지표 행도 삭제합니다. 기기 테이블과 일별 토큰 사용량 집계 테이블은 계속 갱신되며, 일별 집계는 기한 없이 보관됩니다. 계정을 삭제하면 해당 Steam64 ID가 거부 목록에 오르고 저장된 Steam64 연결이 제거됩니다. 단, 이미 받은 원본 이벤트는 다시 쓰이지 않으므로 정리 작업으로 삭제될 때까지 ID가 남아 있습니다.
- 전송은 토큰 데이터를 로컬에 저장하는 60초 주기 백그라운드 루프에서 이루어지며(각 프로세스는 종료 시에도 한 번 저장합니다), 별도의 간격 검사로 각 서버 프로세스의 전송은 최대 약 60초에 한 번으로 제한됩니다.

</details>

## 라이선스

[Apache License 2.0](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/LICENSE)
