---
layout: home
title: Project N.E.K.O. 開発者ドキュメント
titleTemplate: false
description: "N.E.K.O. はリアルタイム音声と映像を生かすオープンソースの AI パートナー基盤です。Talker、Thinker、Persona、Worker の役割を紹介します。"

hero:
  name: Project N.E.K.O.
  text: "リアルタイムの声と映像で、<br>デジタル生命をつくる。"
  tagline: "彼女の住まいは、あなたの<span>デスクトップ。</span><span>今のところは。</span>"
  image:
    src: /logo.jpg
    alt: N.E.K.O. ロゴ
  links:
    - icon: start
      text: はじめる
      link: /ja/guide/
    - icon: steam
      text: 入手
      label: Steamで入手
      external: true
      link: 'https://store.steampowered.com/app/4099310/__NEKO/?utm_source=project-neko.online&utm_medium=referral&utm_campaign=docs_home&utm_content=hero_ja'
    - icon: api
      text: API
      label: APIリファレンス
      link: /ja/api/
    - icon: github
      text: ソース
      label: GitHubでソースを見る
      external: true
      link: https://github.com/Project-N-E-K-O/N.E.K.O

cognition:
  link: "/ja/architecture/#cognition"
  more: "認知アーキテクチャ"

features:
  - icon: '<span class="vpi-heart" aria-hidden="true"></span>'
    title: なぜ複雑なシステムを作るのか
    details: ひと言で足は止まる。けれど、足がふたりの会話を最初から最後まで聞いている必要はありません。階段でのひとこまから、デジタル生命の設計を考えます。
    link: /ja/guide/design-philosophy
    linkText: 設計思想を読む
  - icon: 🎮
    title: Steamワークショップ & コミュニティ
    details: Steamで配信中。ワークショップでは、キャラクターカード、対応アバター素材、プレビュー、任意の参照音声を共有できます。
    link: 'https://store.steampowered.com/app/4099310/__NEKO/?utm_source=project-neko.online&utm_medium=referral&utm_campaign=docs_home&utm_content=feature_ja'
    linkText: Steamで見る
  - icon: 🎙️
    title: オムニモーダル対話
    details: 音声・テキスト・ビジョンを統合した対話ループ。RNNoiseニューラルノイズ除去、AGC、VADによる超低レイテンシのリアルタイム音声。
    link: /ja/architecture/
    linkText: 詳しく見る
  - icon: 💬
    title: プロアクティブチャット
    details: 対応機能を有効にすると、画面コンテキスト、対応フィード、音楽、ミームをプロアクティブな対話に利用できます。プライバシーモードでは能動的な画面参照を停止できます。
    link: /ja/guide/
    linkText: 詳しく見る
  - icon: 🧠
    title: 五次元メモリシステム
    details: キャラクターごとに、作業コンテキスト、直近記憶、事実、振り返り、ペルソナを管理します。Embedding がなくても BM25 を利用でき、任意のローカル Embedding で意味検索を強化できます。
    link: /ja/architecture/memory-system
    linkText: 仕組みを見る
  - icon: 🤖
    title: エージェントフレームワーク
    details: キャラクターはツール呼び出しで用件を任せます。一手で終わる用件はプラグインエントリを直接呼び、複数ステップの用件は使い魔に任せます。使い魔はプラグイン、MCP ツール、キーボード・マウス、ブラウザーを使えます。個別タスクと全アクティブタスクを停止できます。
    link: /ja/architecture/agent-system
    linkText: エージェントを探る
  - icon: 🔌
    title: プラグインエコシステム
    details: プラグイン SDK とマーケットプレイスで拡張でき、デコレーター API、非同期ライフサイクルフック、プラグイン間通信、有効化時のエージェントエントリを提供します。
    link: /ja/plugins/
    linkText: プラグインを作る
  - icon: 🎭
    title: Live2D・VRM・MMD・PNGTuber
    details: 4 種類の対応アバター形式をメイン UI とデスクトップペットのホスト形態で利用でき、形式ごとの表情、リップシンク、アニメーション、操作に対応します。音色登録は複数のクラウド／ローカルバックエンドを利用でき、要件はサービスごとに異なります。
    link: /ja/frontend/
    linkText: フロントエンドガイド
  - icon: 🌐
    title: 設定可能な AI プロバイダー & 国際化
    details: コア対話、補助、音声など複数の Provider Profile を設定できます。利用可能な Provider はバージョンや地域で変わり、製品 UI とプロンプトは 8 言語に対応します。
    link: /ja/config/api-providers
    linkText: プロバイダー一覧
---
