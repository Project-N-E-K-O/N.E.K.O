---
layout: home
title: Project N.E.K.O. Developer Documentation
titleTemplate: false
description: "Build a digital companion around real-time voice and vision. See how Talker, Thinker, Persona and Worker share one character in the open-source N.E.K.O. framework."

hero:
  name: Project N.E.K.O.
  text: "Digital life begins with<br>real-time multimodal AI"
  tagline: "She lives on your desktop. For now."
  image:
    src: /logo.jpg
    alt: N.E.K.O. Logo
  links:
    - icon: start
      text: Get Started
      link: /guide/
    - icon: steam
      text: Get it
      label: Get it on Steam
      external: true
      link: 'https://store.steampowered.com/app/4099310/__NEKO/?utm_source=project-neko.online&utm_medium=referral&utm_campaign=docs_home&utm_content=hero_en'
    - icon: api
      text: API
      label: API reference
      link: /api/
    - icon: github
      text: Source
      label: Source on GitHub
      external: true
      link: https://github.com/Project-N-E-K-O/N.E.K.O

cognition:
  link: "/architecture/#cognition"
  more: "Cognitive architecture"

features:
  - icon: '<span class="vpi-heart" aria-hidden="true"></span>'
    title: Why build a complex system?
    details: A word can stop you in your tracks. Your feet don’t need to hear the whole conversation. What can that teach us about designing digital life?
    link: /guide/design-philosophy
    linkText: Read our design philosophy
  - icon: 🎮
    title: Steam Workshop & Community
    details: Available on Steam with Workshop support for sharing character cards, supported avatar assets, previews, and optional reference voice samples.
    link: 'https://store.steampowered.com/app/4099310/__NEKO/?utm_source=project-neko.online&utm_medium=referral&utm_campaign=docs_home&utm_content=feature_en'
    linkText: View on Steam
  - icon: 🎙️
    title: Omni-Modal Dialogue
    details: Voice, text, and vision in a unified conversation loop. Real-time speech with RNNoise neural denoising, AGC, and VAD for ultra-low-latency interaction.
    link: /architecture/
    linkText: Learn more
  - icon: 💬
    title: Proactive Chat
    details: Optional proactive interaction can use screen context, supported feeds, music, and memes when the corresponding features are enabled. Privacy mode can stop proactive screen viewing.
    link: /guide/
    linkText: Learn more
  - icon: 🧠
    title: Five-Dimensional Memory
    details: Per-character working, recent, fact, reflection, and persona layers. BM25 recall works without embeddings; optional local embeddings can improve semantic retrieval.
    link: /architecture/memory-system
    linkText: How it works
  - icon: 🤖
    title: Agent Framework
    details: The character hands tasks over with a tool call. A one-step task calls a plugin entry directly; a multi-step task goes to a familiar that can use plugins, MCP tools, keyboard-and-mouse, and the browser. Individual tasks and all active tasks can be cancelled.
    link: /architecture/agent-system
    linkText: Explore agents
  - icon: 🔌
    title: Plugin Ecosystem
    details: Plugin SDK and marketplace for custom extensions, with a decorator-based API, async lifecycle hooks, inter-plugin messaging, and Agent-facing entries when enabled.
    link: /plugins/
    linkText: Build a plugin
  - icon: 🎭
    title: Live2D, VRM, MMD & PNGTuber
    details: Four supported avatar formats can run in the main UI and desktop-pet host mode, with format-specific expressions, lip sync, animations, and interaction. Voice registration supports multiple cloud and local backends with provider-specific requirements.
    link: /frontend/
    linkText: Frontend guide
  - icon: 🌐
    title: Configurable AI Providers & i18n
    details: Multiple core, assist, speech, and related provider profiles are configurable. Provider availability changes by version and region; the product UI and prompts support 8 languages.
    link: /config/api-providers
    linkText: Provider list
---
