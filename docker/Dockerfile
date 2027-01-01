# ============================================================================
# N.E.K.O. Dockerfile - Standard Version (lightweight, no browser)
# ============================================================================
# This Dockerfile builds the "standard" version of N.E.K.O (~1.5GB).
# It contains no browser and none is downloaded at start, so the browser tools
# report that no browser was found. Use Dockerfile.full for browser control.
#
# Build: docker build -f docker/Dockerfile -t neko:latest .
#        Needs BuildKit (default since Docker 23, or docker buildx): the
#        frontend stage uses FROM --platform=$BUILDPLATFORM.
# Run:   docker run -d --name neko -p 48911:80 -p 48912:443 neko:latest
#
# Usage with docker-compose:
#   docker-compose up -d  (uses latest tag by default)
# ============================================================================

# --- Stage 1: Build frontend projects ---
# The output is static JS/CSS that is identical for every target platform, so
# this stage runs on the build machine's platform: a cross-platform build
# (e.g. linux/arm64 from an amd64 host) builds the frontend natively
# instead of under QEMU emulation. Only the dist files are copied out below.
FROM --platform=$BUILDPLATFORM node:24-slim@sha256:873f586f3794f52281bd039bf02c048a0be08fde619338f9941bad1eb6b34530 AS frontend-builder
ARG HTTP_PROXY
ARG HTTPS_PROXY
WORKDIR /src

# Keep the install layer reusable when only application sources change.
# npm must see every workspace manifest at its final path before linking.
COPY package.json /src/package.json
COPY package-lock.json /src/package-lock.json
COPY frontend/app-shell/package.json /src/frontend/app-shell/package.json
COPY frontend/react-neko-chat/package.json /src/frontend/react-neko-chat/package.json
COPY frontend/plugin-manager/package.json /src/frontend/plugin-manager/package.json
COPY frontend/shared-contracts/package.json /src/frontend/shared-contracts/package.json
COPY frontend/shared-yui-guide/package.json /src/frontend/shared-yui-guide/package.json
RUN --mount=type=cache,target=/root/.npm,sharing=locked \
    npm ci --include=dev --include=optional --ignore-scripts --prefer-offline --no-audit --no-fund

# Copy source after installation. Host node_modules and outputs are excluded.
COPY frontend/shared/plugin-motifs /src/frontend/shared/plugin-motifs
COPY frontend/shared-contracts /src/frontend/shared-contracts
COPY frontend/shared-yui-guide /src/frontend/shared-yui-guide
COPY frontend/plugin-manager /src/frontend/plugin-manager
COPY frontend/react-neko-chat /src/frontend/react-neko-chat
COPY frontend/app-shell /src/frontend/app-shell

# Repo paths outside the frontend projects that the builds below read:
#  - static/assets/tutorial: PNGs imported by plugin-manager's yui-guide-runtime.ts
#  - static/assets/familiars/hud, stage: the small and the large familiar pictures of plugin-manager's agency (vite.config.ts aliases)
#  - static/assets/ui: UI textures (refract-day.webp) resolved by plugin-manager's vite.config.ts
#  - static/avatar/avatar-ui-icons.js: shared icon registry imported by react-neko-chat's dev entry (src/main.tsx)
#    and read by plugin-manager's vite.config.ts (virtual:neko-icons, nekoIcons.mjs)
#  - static/css: design-system base (neko-ui.css) extracted by plugin-manager's vite.config.ts / nekoUiExtract.mjs
#  - static/locales: JSON read by react-neko-chat tests, which `tsc -b` checks
#  - static/tutorial/yui15/chat.js: practice bridge imported as raw text by react-neko-chat tests
#  - static/neko-stickers.js: sticker data referenced by the plugin-manager sync test
#  - static/neko-ui.js: floating scrollbar script extracted by plugin-manager's vite.config.ts / nekoUiExtract.mjs
#  - plugin/sdk/hosted-ui: public types checked by plugin-manager (vue-tsc)
#  - static/plugin-ui-sdk: display.js inlined by hosted/uiKitBundle.ts via `?raw`
#  - static/icons: no build-time import today (only runtime /static/icons/ URLs)
# tests/unit/test_docker_frontend_builder_context.py fails when a frontend
# imports a repo path that is not copied here.
COPY static/assets/tutorial /src/static/assets/tutorial
COPY static/assets/familiars/hud /src/static/assets/familiars/hud
COPY static/assets/familiars/stage /src/static/assets/familiars/stage
COPY static/assets/ui /src/static/assets/ui
COPY static/avatar/avatar-ui-icons.js /src/static/avatar/avatar-ui-icons.js
COPY static/css /src/static/css
COPY static/icons /src/static/icons
COPY static/locales /src/static/locales
COPY static/tutorial/yui15/chat.js /src/static/tutorial/yui15/chat.js
COPY static/neko-stickers.js /src/static/neko-stickers.js
COPY static/neko-ui.js /src/static/neko-ui.js
COPY plugin/sdk/hosted-ui /src/plugin/sdk/hosted-ui
COPY static/plugin-ui-sdk /src/static/plugin-ui-sdk

# This Node-only stage builds JS/CSS. The runtime stage below prepares the audio with uv.
ENV NEKO_TUTORIAL_AUDIO_READY=1

# Only dependency installation needs network access. Check the entry files
# consumed by the runtime so a stale host build cannot mask a missing output.
RUN --network=none npm run build && \
    test -s frontend/plugin-manager/dist/index.html && \
    test -s static/react/neko-chat/neko-chat-window.iife.js && \
    test -s static/react/neko-chat/neko-chat-window.css && \
    test -s static/dist/app-shell/neko-pet-shell.iife.js && \
    test -s static/dist/app-shell/neko-chat-shell.iife.js && \
    test -s static/dist/app-shell/neko-guide-core.iife.js && \
    test -s static/dist/app-shell/init.js

# --- Stage 2: Runtime ---
FROM debian:bookworm@sha256:1d04200c2ece1d4d75a2a6f8e11ebce7d86a2ae28b34bb2c9cbb3ee9f4953e75
ARG HTTP_PROXY
ARG HTTPS_PROXY

# Set environment variables
ENV DEBIAN_FRONTEND=noninteractive
ENV PYTHONUNBUFFERED=1
ENV TZ=Asia/Shanghai
ENV XDG_DATA_HOME=/home/neko/.local/share
# Per-request HTTP timeout for uv downloads (default 30s). Bumped because the
# build runs on US Azure runners while the package mirror is in China, so large
# wheels are slow to transfer; 30s caused spurious "operation timed out" failures.
ENV UV_HTTP_TIMEOUT=120

# Set working directory
WORKDIR /app

# 1. Configure Aliyun apt mirror sources (HTTPS)
RUN echo "deb https://mirrors.aliyun.com/debian/ bookworm main non-free non-free-firmware contrib" > /etc/apt/sources.list && \
    echo "deb-src https://mirrors.aliyun.com/debian/ bookworm main non-free non-free-firmware contrib" >> /etc/apt/sources.list && \
    echo "deb https://mirrors.aliyun.com/debian-security/ bookworm-security main" >> /etc/apt/sources.list && \
    echo "deb-src https://mirrors.aliyun.com/debian-security/ bookworm-security main" >> /etc/apt/sources.list && \
    echo "deb https://mirrors.aliyun.com/debian/ bookworm-updates main non-free non-free-firmware contrib" >> /etc/apt/sources.list && \
    echo "deb-src https://mirrors.aliyun.com/debian/ bookworm-updates main non-free non-free-firmware contrib" >> /etc/apt/sources.list && \
    echo "deb https://mirrors.aliyun.com/debian/ bookworm-backports main non-free non-free-firmware contrib" >> /etc/apt/sources.list && \
    echo "deb-src https://mirrors.aliyun.com/debian/ bookworm-backports main non-free non-free-firmware contrib" >> /etc/apt/sources.list

# 2. Update system and install base dependencies
# Acquire::Retries: apt (2.6 in bookworm) already retries 3 times with
# exponential backoff (1, 2, 4 s), which a CI runner losing the mirror for a
# few seconds still exhausted. 8 retries ride out roughly two minutes.
RUN if [ -n "$HTTP_PROXY" ]; then export http_proxy=$HTTP_PROXY; fi; \
    if [ -n "$HTTPS_PROXY" ]; then export https_proxy=$HTTPS_PROXY; fi; \
    apt-get -o Acquire::Retries=8 update && \
    apt-get -o Acquire::Retries=8 install -y --no-install-recommends \
    wget \
    curl \
    python3.11 \
    python3.11-dev \
    python3.11-venv \
    pkg-config \
    net-tools \
    build-essential \
    gcc \
    g++ \
    make \
    portaudio19-dev \
    nginx \
    openssl \
    bc \
    tzdata \
    fonts-wqy-zenhei \
    && rm -rf /var/lib/apt/lists/* && \
    unset http_proxy && \
    unset https_proxy

# Create nginx user and neko application user
#
# neko 固定 uid/gid 1000（不用 `-r` 的系统号段）。/home/neko 是 bind mount 出去的
# 持久化目录，容器给它的属主会原样出现在宿主机上；1000 是绝大多数 Linux 发行版第一个
# 普通用户的号，对上之后用户备份、编辑、删除 neko-home 都不必 sudo。系统号段（100-999）
# 是动态分配的，宿主上通常对应某个无关的服务账户，甚至每次重建镜像都可能变。
# entrypoint 里对 /home/neko 的 chown 用的就是字面量 1000:1000，两处必须一致。
# 1000 在 debian:bookworm 上是空的，而且是结构性的空：base-passwd 的静态表只到
# uid 42 和 65534，Debian Policy 把 100-999 划给系统账户（`adduser --system` 强制落
# 在这一段，上面的 nginx 就是），1000 起才是普通用户段，而基础镜像里压根没有"普通
# 用户"这个概念。⚠️ 别把最终阶段的 FROM 换成 ubuntu:* 或 node:*-bookworm —— 它们
# 预建的 ubuntu / node 用户正好占着 1000。（本文件的 node:24-slim 只是 builder 阶段，
# 产物靠 COPY --from 取，不进最终镜像。）真撞上了，下面两条会直接失败让 build 红，
# 而不是静默退回另一个号。
RUN groupadd -r nginx && \
    useradd -r -g nginx nginx && \
    mkdir -p /var/log/nginx /var/cache/nginx && \
    chown -R nginx:nginx /var/log/nginx /var/cache/nginx && \
    groupadd -g 1000 neko && \
    useradd -u 1000 -g 1000 -d /home/neko -s /bin/bash neko && \
    mkdir -p /home/neko /app/logs /app/N.E.K.O /home/neko/ssl && \
    chown -R neko:neko /home/neko /app

# 3. Create Python symlinks
RUN ln -sf /usr/bin/python3.11 /usr/bin/python3 && \
    ln -sf /usr/bin/python3.11 /usr/bin/python

# 4. Install uv from official Docker image (pinned version for reproducibility)
COPY --from=ghcr.io/astral-sh/uv:0.6.17@sha256:4a6c9444b126bd325fba904bff796bf91fb777bf6148d60109c4cb1de2ffc497 /uv /usr/local/bin/uv
RUN chmod +x /usr/local/bin/uv && \
    echo 'export PATH="/usr/local/bin:$PATH"' >> /root/.bashrc

# 5. Configure uv mirrors + fallback.
# Two China mirrors are tried in order (aliyun -> tsinghua); neither is marked
# default, so the implicit default (pypi.org) stays as the final fallback -- which
# is actually fastest on the US runner. If any mirror is missing a package or
# stalls, uv walks down the list instead of single-pointing at aliyun.
RUN mkdir -p /root/.config/uv && \
    printf '%s\n' \
      '[[index]]' \
      'name = "aliyun"' \
      'url = "https://mirrors.aliyun.com/pypi/simple/"' \
      '[[index]]' \
      'name = "tsinghua"' \
      'url = "https://pypi.tuna.tsinghua.edu.cn/simple/"' \
      > /root/.config/uv/uv.toml

# 5b. Pre-install third-party Python dependencies before copying the full
# project tree so Docker layer caching reuses .venv across source-only edits
# (including the arm64 source build of aiotieba). Retried up to 3 times: uv
# downloads occasionally time out (UV_HTTP_TIMEOUT) on CI runners. Files a
# failed attempt already downloaded stay in uv's cache, so a retry only fetches
# the rest.
COPY --chown=neko:neko pyproject.toml uv.lock /app/
COPY --chown=neko:neko deps /app/deps
RUN cd /app && \
    if [ -n "$HTTP_PROXY" ]; then export http_proxy=$HTTP_PROXY; fi; \
    if [ -n "$HTTPS_PROXY" ]; then export https_proxy=$HTTPS_PROXY; fi; \
    for attempt in 1 2 3; do \
        uv sync --frozen --no-dev --no-install-project && break; \
        if [ "$attempt" = 3 ]; then echo "ERROR: uv sync failed after 3 attempts" >&2; exit 1; fi; \
        echo "uv sync failed (attempt $attempt/3), retrying in 15s"; \
        sleep 15; \
    done && \
    unset http_proxy && \
    unset https_proxy

# 6. Copy N.E.K.O. project from local build context (with correct ownership)
COPY --chown=neko:neko . /app

# Validate and unpack the bundled tutorial voices offline before shipping the image.
RUN --network=none uv run --no-sync python -I -X utf8 scripts/tutorial_audio.py

# 6b. Verify (and, only for non-CI builds, download) the pinned local embedding
# model. CI pre-fetches these weights on the native runner and caches them with
# actions/cache, then ships them in the build context (.dockerignore no longer
# excludes data/embedding_models), so this step finds them already present via
# `COPY . /app` above and runs FULLY OFFLINE — no huggingface.co call. That
# anonymous per-IP HTTP 429 throttle on shared runner egress is exactly what kept
# failing the build at this point with no recovery. A plain `docker build` with
# no pre-fetched weights falls back to downloading here (honoring the proxy ARGs).
# The script force-re-downloads when the bundled (repo, revision) doesn't match
# the pin, so a developer's stale local copy can't ship. repo+revision are pinned
# identically to .github/workflows/{build-desktop,docker-multi-arch}.yml so every
# build path resolves the same on-disk profile. Standard image ships only the
# int8 variant (the runtime `auto` default) to stay lightweight; the full image
# bundles fp32 too.
ARG EMBEDDING_MODEL_REPO=jinaai/jina-embeddings-v5-text-nano-retrieval
ARG EMBEDDING_MODEL_REVISION=ac5d898c8d382b17167c33e5c8af644a3519b47d
ARG EMBEDDING_MODEL_PROFILE_ID=local-text-retrieval-v1
RUN cd /app && \
    if [ -n "$HTTP_PROXY" ]; then export http_proxy=$HTTP_PROXY; fi; \
    if [ -n "$HTTPS_PROXY" ]; then export https_proxy=$HTTPS_PROXY; fi; \
    python3 scripts/prepare_embedding_model.py \
        --repo "$EMBEDDING_MODEL_REPO" \
        --revision "$EMBEDDING_MODEL_REVISION" \
        --profile-id "$EMBEDDING_MODEL_PROFILE_ID" \
        --output-root data/embedding_models \
        --variant int8 && \
    unset http_proxy && \
    unset https_proxy

# 6c. Verify (and, only for non-CI builds, download) the pinned voice-turn ONNX
# assets (Silero VAD + Smart Turn). Same scheme as 6b: CI pre-fetches the
# weights on the native runner (cached by manifest hash, mirroring
# build-desktop*.yml) and ships them in the build context, so this step only
# SHA-256 verifies them offline. A plain `docker build` without pre-fetched
# weights downloads them here (honoring the proxy ARGs). OnnxModelRuntime never
# downloads at runtime, so without these files independent ASR endpointing
# (Smart Turn) fails on GLM/Gemini routes.
RUN cd /app && \
    if [ -n "$HTTP_PROXY" ]; then export http_proxy=$HTTP_PROXY; fi; \
    if [ -n "$HTTPS_PROXY" ]; then export https_proxy=$HTTPS_PROXY; fi; \
    python3 scripts/prepare_voice_turn_assets.py && \
    test -s /app/main_logic/asr_client/endpointing/models/THIRD_PARTY_NOTICES.md && \
    test ! -e /app/data/vad_models && \
    unset http_proxy && \
    unset https_proxy

# 6d. CAM++ is pre-fetched and SHA/size verified on the native CI runner. The
# image build only verifies the copied package-local asset; it never downloads
# the weight. Reject the obsolete data/ location and duplicate model bytes.
RUN cd /app && \
    python3 scripts/prepare_speaker_model.py --offline && \
    test -s /app/main_logic/asr_client/speaker_shadow/models/THIRD_PARTY_NOTICES.md && \
    test ! -e /app/data/speaker_models && \
    test "$(find /app -type f -name campplus-zh-en-advanced.onnx | wc -l)" -eq 1

# 7. Copy frontend build artifacts
# Note: react-neko-chat's vite.config.ts writes to outDir `../../static/react/neko-chat`
# and app-shell's scripts/build.mjs writes to `../../static/dist/app-shell`
# (relative to each package root), so their build outputs live under `/src/static/...`
# rather than `/src/frontend/<pkg>/dist`.
COPY --from=frontend-builder /src/frontend/plugin-manager/dist /app/frontend/plugin-manager/dist
COPY --from=frontend-builder /src/static/react/neko-chat /app/static/react/neko-chat
COPY --from=frontend-builder /src/static/dist/app-shell /app/static/dist/app-shell

# 7b. Extract built-in Live2D models (assets/<name>.tar.gz → static/<name>/)
RUN cd /app && for model in yui-origin yui-lolita yui-sister; do \
        tar -xzmf "assets/$model.tar.gz" -C static/ || exit 1; \
        test -f "static/$model/$model.moc3" || exit 1; \
    done

# 8. Install the N.E.K.O. project package into the pre-synced .venv.
# Third-party dependencies were synced in step 5b, so this step only installs
# the local package (and its console scripts such as neko-plugin). Retried up
# to 3 times in case fetching the build backend hits a transient timeout.
RUN cd /app && \
    if [ -n "$HTTP_PROXY" ]; then export http_proxy=$HTTP_PROXY; fi; \
    if [ -n "$HTTPS_PROXY" ]; then export https_proxy=$HTTPS_PROXY; fi; \
    for attempt in 1 2 3; do \
        uv sync --frozen --no-dev && break; \
        if [ "$attempt" = 3 ]; then echo "ERROR: uv sync failed after 3 attempts" >&2; exit 1; fi; \
        echo "uv sync failed (attempt $attempt/3), retrying in 15s"; \
        sleep 15; \
    done && \
    unset http_proxy && \
    unset https_proxy

# 8c. Fix ownership after root operations (uv sync + model download create files as root)
RUN chown -R neko:neko /app

# 10. Set remaining environment variables
ENV PATH="/usr/local/bin:/usr/bin:/usr/local/sbin:/usr/sbin:$PATH"
ENV PYTHONPATH="/app:$PYTHONPATH"
# Keep container `uv run` commands (for example `python -m utils.instance_access`)
# on the frozen `--no-dev` production `.venv` rather than re-syncing dev deps.
ENV UV_NO_SYNC=1

# 11. Copy entrypoint script
COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

# ── 镜像身份 ─────────────────────────────────────────────────────────────
# CI 构建时注入，运行时由 entrypoint 打印：中枢排障第一问是"你跑的是哪一版"，
# 而滚动 tag（latest / ci-standard）在容器里反查不出任何东西。
#
# 位置很关键：ENV 的值每个 commit 都不同，声明在所有重活（apt / uv sync /
# 模型资产）之后，才不会让它们每次构建全量失效；它之后只剩一条横幅 RUN。
ARG NEKO_BUILD_VERSION=""
ARG NEKO_BUILD_REVISION=""
ENV NEKO_BUILD_VERSION=${NEKO_BUILD_VERSION} \
    NEKO_BUILD_REVISION=${NEKO_BUILD_REVISION}

# 12. Expose ports
EXPOSE 80 443

# 13. Show build information
RUN echo "========================================" && \
    echo "  N.E.K.O. Standard Image Build Complete" && \
    echo "========================================" && \
    echo "Python version: $(python --version)" && \
    echo "UV version: $(uv --version)" && \
    echo "Nginx version: $(nginx -v 2>&1)" && \
    echo "========================================"

# 14. Set entrypoint
ENTRYPOINT ["/entrypoint.sh"]
