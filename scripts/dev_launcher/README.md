# 开发版启动器后端（developer mode）

在启动源码版 N.E.K.O 之前自动同步、装依赖、构建前端的一套命令行工具。
它是桌面启动壳的后端：不含任何窗口、不依赖 GUI 库，人和 Electron 外壳都能直接驱动它。

```
定位仓库 → 脏检查 → 记录 HEAD → 拉取（FastGithub/镜像/直连）
        → 依赖（uv sync，仅在锁文件变化时）
        → 前端（build 或 dev server）
        → 源码启动 → 健康检查
```

## 快速开始

```bash
# 1. 生成配置，把 repo.path 改成你的检出目录
uv run python -m scripts.dev_launcher --init-config

# 2. 空跑一遍，看看会做什么（不改任何文件）
uv run python -m scripts.dev_launcher --dry-run

# 3. 正式运行
uv run python -m scripts.dev_launcher --config dev_launcher.toml
```

`--no-update` 跳过 git 更新；`--no-launch` 只更新不启动。

## 配置

```toml
[repo]
path = "D:/path/to/N.E.K.O"
branch = "main"

[update]
enabled = true
on_dirty = "skip"          # skip | stash
timeout_seconds = 30
mirrors = []               # 可选镜像，按顺序尝试
remote = "origin"

[frontend]
mode = "build"             # build | dev
dev_servers = ["plugin-manager", "react-neko-chat"]
dev_port = 5173

[fastgithub]
# 默认关闭。不安装 FastGithub、不装根证书，只探测本机是否已有实例在监听。
enabled = false
proxy = "http://127.0.0.1:38457"

[launch]
enabled = true
command = ["uv", "run", "python", "launcher.py"]

[startup]
timeout_seconds = 45       # 进程还活着就延长到 slow_seconds
slow_seconds = 180
```

## 行为约定

- **不写全局 git 配置**：需要代理时只用 `git -c http.proxy=...`。
- **不丢改动**：`on_dirty = "skip"`（默认）遇到脏工作区直接跳过更新；`stash` 会 stash → 拉取 → pop，
  pop 冲突时停下并保留 stash，不会自动解决。
- **只做 fast-forward**：分叉时只提示，不合并。
- **拉取失败不阻止启动**：全部路线失败只打日志，用本地版本继续。
- **依赖按需**：`pyproject.toml` / `uv.lock` / `requirements.txt` 有变化才 `uv sync`。
- **前端按需**：`frontend/` 或构建脚本有变化（或产物缺失）才构建；`mode = "dev"` 时改为起 dev server。
- **就绪判定不只看端口**：三个服务的 `/health` 必须都返回 `app = "N.E.K.O"`、`status = ok`，
  且 `instance_id` 一致；或者收到 `NEKO_EVENT startup_ready`。

## 测试

```bash
python -m pytest tests/unit/test_dev_launcher.py
```

覆盖配置解析、真实 git 仓库上的 pull/分叉/stash、健康检查的实例标识、事件解析与就绪等待、
失败归类与诊断报告。
