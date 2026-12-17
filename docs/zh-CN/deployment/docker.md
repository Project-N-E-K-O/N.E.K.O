# Docker 部署

远程实例自带首次连接授权：首次输入key一次，之后正常社区登录。
外置nginx/NAS鉴权可叠加，本机桌面与真实回环调试代理保持兼容。
远程响应不含Linux路径/社区令牌；平台默认relay无需每个Docker域名注册。
认证平台及Electron配套发布后才可解除#3289合并门槛，Linux+Windows实机待社区验收。
[契约与测试步骤](/design/security/community-remote-access)。
取得key：docker compose exec --user neko -w /app neko-main uv run --no-sync python -m utils.instance_access
声明 HTTPS 的 NEKO_INSTANCE_PUBLIC_ORIGIN 时，外层80端口必须关闭或仅重定向到HTTPS，不得转发同Host明文请求；私有HTTP upstream必须隔离。Host匹配本身不能证明TLS。
默认允许明文 HTTP（如 `http://NAS地址:48911`、`DISABLE_SSL=1` 或 SSH 隧道），因为很多自建环境拿不到证书（家宽无80/443、按IP访问、域名需备案等）。此时配对页会提示key和会话未加密，会话cookie以单独名称签发且不带Secure。条件允许时优先HTTPS/WSS；外置TLS网关按需设置NEKO_INSTANCE_PUBLIC_ORIGIN。设置 `NEKO_REQUIRE_HTTPS=1` 可拒绝明文远程配对与凭证。浏览器只在HTTPS或`localhost`下允许麦克风，`http://IP` 访问时语音输入不可用，文字聊天正常。
NEKO_COMMUNITY_WEB_REDIRECT_URI默认留空使用平台relay。

维护中的 Compose 是 `docker/docker-compose.yml`。Nginx 前置，宿主 48911 为 HTTP、48912 为 HTTPS。

```bash
git clone https://github.com/Project-N-E-K-O/N.E.K.O.git
cd N.E.K.O/docker
cp env.template .env
# 审核 .env，只保留当前代码支持的值
docker compose up -d
```

打开 `https://127.0.0.1:48912`（推荐）或 `http://宿主地址:48911`。需要可复现时固定 `NEKO_IMAGE` 或 `NEKO_IMAGE_VERSION`。`latest` 为 standard 别名，`latest-full` 为 full。

入口脚本只在 `/home/neko/.local/share/N.E.K.O/config/core_config.json` 不存在时生成初始配置。API 环境变量不是实时通用覆盖；设置 `NEKO_FORCE_ENV_UPDATE` 会显式重新生成并覆盖该持久化初始配置，务必先备份。启动后请在 Web UI 确认。

| 宿主 | 容器 | 用途 |
| --- | --- | --- |
| `./neko-home` | `/home/neko` | 配置、角色、记忆、用户插件及其状态、功能数据、TLS 证书与私钥 |
| `./logs` | `/app/logs` | 日志 |

`TZ` 默认是 `Asia/Shanghai`，可在 `.env` 改为任意 IANA 时区（例如 `Etc/UTC`）。升级前备份 `neko-home` 和 `logs`；严禁公开数据或私钥目录。不要用 `PLUGIN_CONFIG_ROOT`、`PLUGIN_PACKAGES_ROOT` 或 `PACKAGE_PROFILES_ROOT` 指向 `neko-home` 之外的路径，否则对应用户插件数据不会随容器持久化。

首次启动前、以及把数据搬进来之后，可以在 `docker/` 下执行一次 `sudo sh preflight.sh`。它直接在宿主机运行，不拉取任何镜像：`neko-home` 或 `logs` 是符号链接时拒绝继续（Docker 会挂载链接目标，容器会接管它的属主）；目录不存在时创建；把两个目录本身（不含其中内容）的属主设为 uid/gid 1000。覆盖文件挂载了其他目录时，把覆盖文件里写的路径原样作为参数传入（相对路径与 Compose 一样按 `docker/` 解析）；路径上任何一段是符号链接都会被拒绝。

::: danger 从旧版双挂载升级
旧版本分别挂载 `./N.E.K.O` 与 `./ssl`。不迁移就直接拉新镜像，容器会对着一个**空的**数据目录启动：服务照常运行、API Key 也会从环境变量重新生成，看上去没有异常，但人格、记忆、插件都不在。旧数据没有被删除，只是不再挂进容器。

顺序不能颠倒：`docker compose down` 会**删除**容器，而有些状态只存在于容器里。

```bash
# 1. 先导出只存在于容器内的东西，必须赶在删容器之前。
#    若宿主机的 N.E.K.O/ 是空的，说明此前跟的是旧版 README 的快速开始，其挂载
#    目标（/root/Documents/N.E.K.O）与服务实际写入的位置从来对不上，应用数据也
#    在容器里。
#    末尾的 /. 表示复制目录内容，避免出现 N.E.K.O/N.E.K.O 这样多套一层。
mkdir -p neko-home/.local/share/N.E.K.O neko-home/ssl
# 判据用「容器实际挂了什么」，而不是「宿主目录里有没有东西」：旧版 README 把
# ./N.E.K.O 挂到了 /root/Documents/N.E.K.O，那是服务从不写入的路径，所以那个宿主
# 目录里可能有你自己放的文件，而真数据仍然只在容器可写层里。
if ! MOUNTS=$(docker inspect neko --format '{{range .Mounts}}{{println .Destination}}{{end}}' 2>/dev/null); then
  echo "无法检查容器 neko；请停止迁移，切勿删除容器。" >&2
  exit 1
fi

# 第 2 步要用：真数据是从容器里捞出来的，就不能再被宿主机上那个旧目录覆盖
EXPORTED_APP_DATA=""

if printf '%s\n' "$MOUNTS" | grep -qx /home/neko; then
  echo "容器已按新布局挂载，没有待导出的内容"
else
  # 旧入口脚本把初始配置写到 /app/config；即使应用数据本身已挂载，API 配置
  # 仍可能只在容器可写层。删容器前先用它覆盖新生成的默认配置。
  if ! LEGACY_CORE_CONFIG_STATE=$(docker exec neko sh -c 'if [ -f /app/config/core_config.json ]; then printf present; elif [ -e /app/config/core_config.json ]; then printf invalid; else printf missing; fi'); then
    echo "无法检查旧的初始配置；请停止迁移。" >&2
    exit 1
  fi
  case "$LEGACY_CORE_CONFIG_STATE" in
    present)
      if ! docker cp neko:/app/config/core_config.json ./neko-home/.local/share/N.E.K.O/config/core_config.json; then
        echo "旧初始配置导出失败；请停止迁移，切勿删除容器。" >&2
        exit 1
      fi
      ;;
    missing) echo "（容器内没有旧的 /app/config/core_config.json）" ;;
    *) echo "旧初始配置不是普通文件；请停止迁移。" >&2; exit 1 ;;
  esac

  # 应用数据先导，这部分丢了找不回来。容器没把数据目录挂出去，就说明它只存在于
  # 容器可写层。
  if ! printf '%s\n' "$MOUNTS" | grep -qx /home/neko/.local/share/N.E.K.O; then
    if ! docker cp neko:/home/neko/.local/share/N.E.K.O/. ./neko-home/.local/share/N.E.K.O/; then
      echo "应用数据导出失败；请停止迁移，切勿删除容器。" >&2
      exit 1
    fi
    EXPORTED_APP_DATA=1
  fi
fi
```

**确认第 1 步成功后再往下。** `docker compose down` 会删除容器，而在宿主 `N.E.K.O/` 为空的情况下，容器是那部分数据唯一的副本——导出若因权限、磁盘满或 daemon 没起而失败，请先解决再继续。

```bash
# 2. 停容器，再把宿主机上的旧目录按内容合并。若已经用新布局启动过一次，目标目录
#    已经存在（还带一张新生成的自签证书），直接 mv 会把旧目录套进去多一层。
#    同名文件以旧数据为准。
docker compose down
# 合并迁移文件时使用当前宿主用户；新容器启动后会将运行时状态恢复为 uid/gid 1000，
# 因此宿主账号不是 1000 时，之后备份或编辑可能需要 sudo（或配置匹配的组权限）。
[ "$(id -u)" = 1000 ] || sudo chown -R "$(id -u):$(id -g)" neko-home
# 宿主机上那份只有在「第 1 步没从容器里救数据」时才是权威：旧版 README 把该目录
# 挂到了服务从不写入的路径，里面的东西会覆盖掉唯一正确的那份。
if [ -n "$EXPORTED_APP_DATA" ]; then
  echo "应用数据已在第 1 步从容器导出，不合并宿主机上的 N.E.K.O/"
elif [ -d N.E.K.O ]; then
  cp -a N.E.K.O/. neko-home/.local/share/N.E.K.O/ && rm -rf N.E.K.O
fi
[ -d ssl ] && cp -a ssl/. neko-home/ssl/ && rm -rf ssl

# 3. 重新启动
docker compose up -d
```

`./logs` 不受影响。容器内的应用用户固定为 uid/gid **1000**；宿主账号也是 1000 时通常可直接管理 `neko-home/`，其他账号在容器启动后可能需要 `sudo` 或配置合适的组/ACL。
:::

当前 Compose 没有 `build:`，旧的 `docker compose build` 说法无效。本地构建应在仓库根目录执行：

```bash
docker build -f docker/Dockerfile -t neko-local:standard .
docker build -f docker/Dockerfile.full -t neko-local:full .
```

两个 Dockerfile 都需要 BuildKit（Docker 23 起默认使用；也可以用 `docker buildx build`），因为前端阶段用了 `FROM --platform=$BUILDPLATFORM`。

随后设置 `NEKO_IMAGE`。入口脚本生成的是自签名证书，不等于公网可信 TLS。诊断用 `docker compose ps`、`docker logs neko` 和 `curl -f http://127.0.0.1:48911/health`。

在 2 核 2G 等低配云服务器上部署，请继续阅读[低配云服务器部署](./low-spec-server)：内存、磁盘、安全配置与可选的宿主机自愈看门狗。
