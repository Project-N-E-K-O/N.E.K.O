#!/bin/bash
set -e

# N.E.K.O. Docker Entrypoint Script with Nginx Reverse Proxy
PIDS=()
RELOADER_PID=""

# 端口必须先校验再导出，而且**非法值要拒绝启动**，不能回落。
#
# 为什么不能回落：后端读端口用的是 config.network._read_port_env，它会静默回落到
# 默认端口；但 nginx 渲染、Compose 健康检查、看门狗是**各自独立读环境变量**的。
# 一旦入口脚本保留原始非法值，三者就会各说各话：
#   - nginx 拿 notaport 去渲染 proxy_pass，拒绝启动；
#   - 健康检查探 notaport → 永远失败，正常的容器被标成 unhealthy；
#   - 看门狗 docker exec 进去也探 notaport → 把正常容器重启到预算耗尽。
# 与其让三方对不上，不如在启动第一行就报错。
normalize_port() {
    _port_name="$1"
    _port_default="$2"
    _port_raw="${!_port_name:-}"
    if [ -z "$_port_raw" ]; then
        export "$_port_name=$_port_default"
        return 0
    fi
    # 先去掉前导零再判长度：bash 的 [ -lt ] 在超长数字（如 999999999999999999999）
    # 上会报错返回非零，条件判反，非法值反而漏过去。
    _port_digits=$(printf '%s' "$_port_raw" | sed 's/^0*//')
    case "$_port_digits" in
        ''|*[!0-9]*) _port_valid=0 ;;
        *) if [ "${#_port_digits}" -le 5 ]; then _port_valid=1; else _port_valid=0; fi ;;
    esac
    if [ "$_port_valid" = "1" ] && [ "$_port_digits" -ge 1 ] && [ "$_port_digits" -le 65535 ]; then
        export "$_port_name=$_port_digits"
        return 0
    fi
    echo "❌ $_port_name=$_port_raw 不是 1-65535 的端口号，拒绝启动。" >&2
    echo "   后端会在这个值上回落默认端口，而 nginx / 健康检查 / 看门狗各自读原始值：" >&2
    echo "   健康检查会永远失败，看门狗会把正常容器重启到预算耗尽。" >&2
    echo "   删掉这一行即使用默认 $_port_default。" >&2
    exit 1
}

# 设置环境变量
# 这四个端口同时决定「服务绑哪里」和「nginx 转发到哪」：渲染层会把它们注入路由表。
# 只改其中一个而不改另一个，会出现"服务在新端口、反代打旧端口"。
normalize_port NEKO_MAIN_SERVER_PORT 48911
normalize_port NEKO_MEMORY_SERVER_PORT 48912
normalize_port NEKO_TOOL_SERVER_PORT 48915
normalize_port NEKO_USER_PLUGIN_SERVER_PORT 48916
normalize_port NGINX_PORT 80
normalize_port NGINX_SSL_PORT 443
export SSL_DOMAIN=${SSL_DOMAIN:-project-neko.online}
export SSL_DAYS=${SSL_DAYS:-365000}  # 1000年
export NGINX_AUTO_RELOAD=${NGINX_AUTO_RELOAD:-1}  # 是否启用自动重载，默认启用

# Docker 容器内 Nginx 作为反向代理前置，强制启用 uvicorn proxy_headers
export NEKO_BEHIND_PROXY=true
# Nginx 保留客户端 Host；将配置的部署域名显式加入应用层可信主机。
# loopback 和 IP 字面量由中间件默认允许，因此本地/IP 访问不依赖此项。
export NEKO_TRUSTED_HOSTS="${NEKO_TRUSTED_HOSTS:-${SSL_DOMAIN}}"

# Nginx 配置渲染层（分层模板 + 渲染器，见 docker/nginx/README.md）
# 模板随镜像落在 /app/docker/nginx/，由 render.sh 渲染到 /etc/nginx/。
NGINX_TEMPLATE_DIR="${NGINX_TEMPLATE_DIR:-/app/docker/nginx}"
if [ ! -r "$NGINX_TEMPLATE_DIR/render.sh" ]; then
    echo "❌ Nginx render layer not found: $NGINX_TEMPLATE_DIR/render.sh"
    exit 1
fi
# shellcheck source=docker/nginx/render.sh
. "$NGINX_TEMPLATE_DIR/render.sh"


# 1. 信号处理优化
setup_signal_handlers() {
    trap 'echo "🛑 Received shutdown signal"; nginx -s stop 2>/dev/null || true; for pid in "${PIDS[@]}"; do kill -TERM "$pid" 2>/dev/null || true; done; [ -n "$RELOADER_PID" ] && kill -TERM "$RELOADER_PID" 2>/dev/null || true; wait; exit 0' TERM INT
}

# 2. 环境检查与初始化优化
check_dependencies() {
    echo "🔍 Checking system dependencies..."
    
    # 确保完整的PATH设置
    export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/root/.local/bin:/root/.cargo/bin:$PATH"
    
    # 检查Python可用性
    if ! command -v python &> /dev/null; then
        echo "⚠️ Python3 not found. Installing python3.11..."
        apt-get update && apt-get install -y --no-install-recommends python3.11
    fi
    
    # 检查uv可用性
    if ! command -v uv &> /dev/null; then
        echo "⚠️ uv not found. Installing uv via official script..."
        
        # 使用官方安装脚本并指定安装位置
        wget -LsSf https://astral.sh/uv/install.sh | sh -s -- --install-dir /usr/local/bin
        
        # 确保安装目录在PATH中
        export PATH="/usr/local/bin:$PATH"
        
        # 验证安装
        if ! command -v uv &> /dev/null; then
            echo "❌ Failed to install uv. Attempting manual installation..."
            exit 1
        fi
    fi
    
    # 检查Nginx可用性
    if ! command -v nginx &> /dev/null; then
        echo "⚠️ Nginx not found. Installing nginx..."
        apt-get update && apt-get install -y --no-install-recommends nginx
    fi
    
    # 检查openssl可用性（用于证书验证和生成）
    if ! command -v openssl &> /dev/null; then
        echo "⚠️ OpenSSL not found. Installing openssl..."
        apt-get update && apt-get install -y --no-install-recommends openssl bc
    fi
    
    echo "✅ Dependencies checked:"
    echo "   UV version: $(uv --version 2>/dev/null || echo "Not found")"
    echo "   Python version: $(python3 --version 2>/dev/null || echo "Not found")"
    echo "   Nginx version: $(nginx -v 2>&1 | head -1 || echo "Not found")"
    echo "   OpenSSL version: $(openssl version 2>/dev/null || echo "Not found")"
}

# Configure the process and system timezone before any service or certificate
# code runs.  ``tzdata`` is installed in both image variants; an invalid
# user-provided TZ intentionally falls back to the image default rather than
# preventing the application from starting.
configure_timezone() {
    local timezone="${TZ:-Asia/Shanghai}"
    local zoneinfo="/usr/share/zoneinfo/$timezone"

    if [ ! -f "$zoneinfo" ]; then
        echo "⚠️ Invalid TZ '$timezone'; falling back to Asia/Shanghai"
        timezone="Asia/Shanghai"
        zoneinfo="/usr/share/zoneinfo/$timezone"
    fi

    ln -snf "$zoneinfo" /etc/localtime
    printf '%s\n' "$timezone" > /etc/timezone
    export TZ="$timezone"
    echo "🕒 Container timezone: $timezone"
}

# 输出详细的SSL证书信息（这个就是为了图一乐，不给关！）
print_certificate_fun_info() {
    local cert_file="$1"
    
    echo ""
    echo "🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉"
    echo "🎉   SSL证书详细报告 - 就是为了图一乐！  🎉"
    echo "🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉"
    echo ""
    
    if [ ! -f "$cert_file" ]; then
        echo "❌ 证书文件不存在，无法显示详细信息"
        return
    fi
    
    # 检查证书是否有效
    if ! openssl x509 -in "$cert_file" -noout 2>/dev/null; then
        echo "❌ 无效的证书格式"
        return
    fi
    
    # 获取证书详细信息
    echo "📄 证书基本信息:"
    echo "   🔸 证书文件: $cert_file"
    echo "   🔸 文件大小: $(ls -lh "$cert_file" | awk '{print $5}')"
    echo ""
    
    echo "👤 证书主题信息:"
    openssl x509 -in "$cert_file" -noout -subject 2>/dev/null | \
        sed 's/subject=/\n     📌 /' | tr ',' '\n' | sed 's/^/     🔹 /'
    echo ""
    
    echo "🏢 证书颁发者:"
    openssl x509 -in "$cert_file" -noout -issuer 2>/dev/null | \
        sed 's/issuer=/\n     📌 /' | tr ',' '\n' | sed 's/^/     🔹 /'
    echo ""
    
    echo "📅 证书有效期:"
    local not_before=$(openssl x509 -in "$cert_file" -noout -startdate 2>/dev/null | cut -d= -f2)
    local not_after=$(openssl x509 -in "$cert_file" -noout -enddate 2>/dev/null | cut -d= -f2)
    
    echo "   🔸 生效时间: $not_before"
    echo "   🔸 过期时间: $not_after"
    
    # 计算剩余天数
    local now_seconds=$(date +%s)
    local expire_seconds=$(date -d "$not_after" +%s 2>/dev/null || date -j -f "%b %d %T %Y" "$not_after" +%s 2>/dev/null)
    
    if [ -n "$expire_seconds" ]; then
        local days_left=$(( (expire_seconds - now_seconds) / 86400 ))
        local years_left=$(echo "scale=2; $days_left / 365" | bc)
        
        echo "   🔸 剩余天数: $days_left 天"
        echo "   🔸 剩余年数: $years_left 年"
        
        if [ $days_left -gt 365000 ]; then
            echo "   🎉 哇！这个证书能用 $(echo "scale=0; $days_left/365" | bc) 年以上！"
            echo "   🚀 这是要传给孙子用的节奏啊！"
        elif [ $days_left -gt 36500 ]; then
            echo "   👍 能用 $(echo "scale=0; $days_left/365" | bc) 年以上，不错！"
        elif [ $days_left -gt 3650 ]; then
            echo "   👌 能用 $(echo "scale=0; $days_left/365" | bc) 年，够用了！"
        elif [ $days_left -gt 365 ]; then
            echo "   ⏳ 还有 $(echo "scale=0; $days_left/365" | bc) 年多，不用急！"
        elif [ $days_left -gt 30 ]; then
            echo "   ⚠️ 只剩 $days_left 天了，注意续期！"
        elif [ $days_left -gt 0 ]; then
            echo "   🔴 只剩 $days_left 天了，赶紧续期！"
        else
            echo "   💀 证书已过期！"
        fi
    fi
    echo ""
    
    echo "🌍 证书包含的域名:"
    local san_info=$(openssl x509 -in "$cert_file" -noout -text 2>/dev/null | grep -A1 "Subject Alternative Name:" | tail -1)
    if [ -n "$san_info" ]; then
        echo "   $san_info" | tr ',' '\n' | sed 's/DNS://g' | sed 's/IP Address://g' | sed 's/^/     🌐 /'
    else
        # 如果没有SAN，则显示CN
        local cn=$(openssl x509 -in "$cert_file" -noout -subject 2>/dev/null | grep -o 'CN = [^,]*' | cut -d= -f2 | xargs)
        echo "     🌐 $cn"
    fi
    echo ""
    
    echo "🔐 密钥信息:"
    local key_type=$(openssl x509 -in "$cert_file" -noout -text 2>/dev/null | grep "Public Key Algorithm:" | cut -d: -f2 | xargs)
    local key_size=$(openssl x509 -in "$cert_file" -noout -text 2>/dev/null | grep "Public-Key:" | awk '{print $2}')
    
    echo "   🔸 算法: $key_type"
    echo "   🔸 密钥长度: ${key_size:-未知} 位"
    echo ""
    
    echo "🛡️ 证书扩展:"
    echo "   🔸 密钥用法:"
    openssl x509 -in "$cert_file" -noout -text 2>/dev/null | grep -A2 "X509v3 Key Usage" | tail -1 | sed 's/^/        📋 /'
    echo "   🔸 扩展密钥用法:"
    openssl x509 -in "$cert_file" -noout -text 2>/dev/null | grep -A2 "X509v3 Extended Key Usage" | tail -1 | sed 's/^/        📋 /'
    echo ""
    
    echo "🔢 证书序列号:"
    local serial=$(openssl x509 -in "$cert_file" -noout -serial 2>/dev/null | cut -d= -f2)
    echo "   🔢 $serial"
    echo ""
    
    echo "🔍 证书指纹:"
    echo "   🔸 MD5:"
    openssl x509 -in "$cert_file" -noout -fingerprint -md5 2>/dev/null | cut -d= -f2 | sed 's/^/        👆 /'
    echo "   🔸 SHA1:"
    openssl x509 -in "$cert_file" -noout -fingerprint -sha1 2>/dev/null | cut -d= -f2 | sed 's/^/        👆 /'
    echo "   🔸 SHA256:"
    openssl x509 -in "$cert_file" -noout -fingerprint -sha256 2>/dev/null | cut -d= -f2 | sed 's/^/        👆 /'
    echo ""
    
    # 有趣的证书评级
    echo "⭐ 证书评级:"
    local days_valid=$(( (expire_seconds - $(date -d "$not_before" +%s 2>/dev/null || date -j -f "%b %d %T %Y" "$not_before" +%s 2>/dev/null)) / 86400 ))
    
    if [ $days_valid -gt 365000 ]; then
        echo "   🌟🌟🌟🌟🌟 五星神级证书！"
        echo "   🎊 这证书能用到公元 $(date -d "$not_after" +%Y 2>/dev/null || date -j -f "%b %d %T %Y" "$not_after" +%Y 2>/dev/null) 年！"
        echo "   👑 您的后代都会感谢您的！"
    elif [ $days_valid -gt 36500 ]; then
        echo "   🌟🌟🌟🌟 四星优秀证书！"
        echo "   👍 能用 100 年以上，非常不错！"
    elif [ $days_valid -gt 3650 ]; then
        echo "   🌟🌟🌟 三星良好证书！"
        echo "   👌 10 年以上有效期，够用了！"
    elif [ $days_valid -gt 365 ]; then
        echo "   🌟🌟 二星标准证书！"
        echo "   📅 1 年以上有效期，符合标准！"
    else
        echo "   🌟 一星短期证书！"
        echo "   ⏰ 有效期较短，记得及时续期！"
    fi
    echo ""
    
    echo "💡 小贴士:"
    local current_year=$(date +%Y)
    local expire_year=$(date -d "$not_after" +%Y 2>/dev/null || date -j -f "%b %d %T %Y" "$not_after" +%Y 2>/dev/null)
    
    if [ -n "$expire_year" ] && [ "$expire_year" -gt 2100 ]; then
        echo "   🚀 这个证书能用到 $expire_year 年！"
        echo "   🌌 那时人类可能已经在火星定居了！"
    elif [ -n "$expire_year" ] && [ "$expire_year" -gt 2050 ]; then
        echo "   📡 这个证书能用到 $expire_year 年！"
        echo "   🤖 那时人工智能可能已经统治世界了！"
    elif [ -n "$expire_year" ] && [ "$expire_year" -gt 2030 ]; then
        echo "   📱 这个证书能用到 $expire_year 年！"
        echo "   🎮 那时可能已经有脑机接口游戏了！"
    else
        echo "   ⏳ 记得在过期前续期证书哦！"
    fi
    echo ""
    
    echo "🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉"
    echo "🎉        报告结束 - 希望您玩得开心！         🎉"
    echo "🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉"
    echo ""
}

# SSL证书验证函数
validate_ssl_certificate() {
    local cert_file="$1"
    local key_file="$2"
    
    echo "🔍 Validating SSL certificate and key..."
    
    # 1. 检查文件是否存在
    if [ ! -f "$cert_file" ]; then
        echo "❌ SSL certificate file not found: $cert_file"
        return 1
    fi
    
    if [ ! -f "$key_file" ]; then
        echo "❌ SSL key file not found: $key_file"
        return 1
    fi
    
    # 2. 检查证书格式是否有效
    echo "   Checking certificate format..."
    if ! openssl x509 -in "$cert_file" -noout 2>/dev/null; then
        echo "❌ Invalid certificate format: $cert_file"
        echo "   The certificate must be in PEM format"
        return 1
    fi
    
    # 3. 检查私钥格式是否有效
    echo "   Checking private key format..."
    local key_type="unknown"
    
    # 尝试确定密钥类型（非交互式：传入空口令，避免加密私钥在 TTY 下卡死等待输入）
    if openssl rsa -in "$key_file" -passin pass: -noout </dev/null 2>/dev/null; then
        key_type="rsa"
        echo "   Key type: RSA"
    elif openssl ec -in "$key_file" -passin pass: -noout </dev/null 2>/dev/null; then
        key_type="ec"
        echo "   Key type: EC"
    elif openssl pkey -in "$key_file" -passin pass: -noout </dev/null 2>/dev/null; then
        key_type="pkey"
        echo "   Key type: Generic"
    else
        echo "❌ Invalid private key format: $key_file"
        echo "   The key must be an unencrypted PEM private key (RSA, EC, or PKCS#8)"
        return 1
    fi
    
    # 4. 检查证书和密钥是否匹配
    echo "   Checking certificate-key pair match..."
    
    if [ "$key_type" = "rsa" ]; then
        # RSA密钥验证
        cert_modulus=$(openssl x509 -in "$cert_file" -noout -modulus </dev/null 2>/dev/null | openssl md5)
        key_modulus=$(openssl rsa -in "$key_file" -passin pass: -noout -modulus </dev/null 2>/dev/null | openssl md5 2>/dev/null)
        
        if [ -z "$cert_modulus" ] || [ -z "$key_modulus" ]; then
            echo "❌ Failed to extract modulus from certificate or key"
            return 1
        fi
        
        if [ "$cert_modulus" = "$key_modulus" ]; then
            echo "✅ Certificate and RSA key match"
            return 0
        else
            echo "❌ Certificate and RSA key do not match!"
            echo "   Certificate modulus: $cert_modulus"
            echo "   Key modulus: $key_modulus"
            return 1
        fi
        
    elif [ "$key_type" = "ec" ] || [ "$key_type" = "pkey" ]; then
        # EC或通用密钥验证
        cert_pubkey=$(openssl x509 -in "$cert_file" -pubkey -noout </dev/null 2>/dev/null)
        key_pubkey=$(openssl pkey -in "$key_file" -passin pass: -pubout </dev/null 2>/dev/null)
        
        if [ -z "$cert_pubkey" ] || [ -z "$key_pubkey" ]; then
            echo "❌ Failed to extract public key from certificate or key"
            return 1
        fi
        
        # 清理公钥字符串以便比较
        cert_pubkey_clean=$(echo "$cert_pubkey" | sed '/^-----/d' | tr -d '\n')
        key_pubkey_clean=$(echo "$key_pubkey" | sed '/^-----/d' | tr -d '\n')
        
        if [ "$cert_pubkey_clean" = "$key_pubkey_clean" ]; then
            echo "✅ Certificate and $key_type key match"
            return 0
        else
            echo "❌ Certificate and $key_type key do not match!"
            return 1
        fi
    fi
    
    return 1
}

# 生成自签名SSL证书函数
generate_ssl_certificate() {
    local cert_file="$1"
    local key_file="$2"
    local domain="$3"
    local days="$4"
    
    echo "🔐 Generating self-signed SSL certificate for $domain..."
    echo "   Validity: $days days (~$(($days/365)) years)"
    
    # 创建证书目录
    mkdir -p "$(dirname "$cert_file")"
    
    # 生成RSA私钥（4096位）
    echo "   Generating RSA private key (4096 bits)..."
    openssl genrsa -out "$key_file" 4096 2>/dev/null
    
    if [ $? -ne 0 ] || [ ! -f "$key_file" ]; then
        echo "❌ Failed to generate private key"
        return 1
    fi
    
    # 创建OpenSSL配置文件，包含完整的扩展
    local openssl_config="/tmp/openssl.cnf"
    cat > "$openssl_config" <<EOF
[req]
default_bits = 4096
prompt = no
default_md = sha256
x509_extensions = v3_ca
distinguished_name = dn

[dn]
C = CN
ST = Beijing
L = Beijing
O = Project N.E.K.O
CN = $domain

[v3_ca]
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid:always,issuer
basicConstraints = critical, CA:TRUE, pathlen:0
keyUsage = critical, digitalSignature, keyEncipherment, keyCertSign
extendedKeyUsage = serverAuth, clientAuth
subjectAltName = @alt_names

[alt_names]
DNS.1 = $domain
DNS.2 = *.$domain
DNS.3 = localhost
IP.1 = 127.0.0.1
EOF
    
    # 生成自签名证书
    echo "   Generating self-signed certificate..."
    openssl req -new -x509 \
        -key "$key_file" \
        -out "$cert_file" \
        -days "$days" \
        -sha256 \
        -config "$openssl_config" \
        2>/dev/null
    
    if [ $? -ne 0 ] || [ ! -f "$cert_file" ]; then
        echo "❌ Failed to generate certificate"
        rm -f "$openssl_config"
        return 1
    fi
    
    # 清理临时文件
    rm -f "$openssl_config"
    
    # 验证生成的证书
    echo "   Verifying generated certificate..."
    if ! openssl x509 -in "$cert_file" -noout -subject -nameopt RFC2253 2>/dev/null | grep -qF "CN=$domain"; then
        echo "❌ Generated certificate does not contain expected domain"
        return 1
    fi
    
    # 检查证书扩展
    echo "   Checking certificate extensions..."
    if ! openssl x509 -in "$cert_file" -noout -text 2>/dev/null | grep -q "X509v3 Key Usage"; then
        echo "❌ Generated certificate missing Key Usage extension"
        return 1
    fi
    
    if ! openssl x509 -in "$cert_file" -noout -text 2>/dev/null | grep -q "X509v3 Extended Key Usage"; then
        echo "❌ Generated certificate missing Extended Key Usage extension"
        return 1
    fi
    
    # 设置正确的文件权限
    chmod 600 "$key_file"
    chmod 644 "$cert_file"
    
    echo "✅ SSL certificate generated successfully"
    echo "   Domain: $domain"
    echo "   Certificate: $cert_file"
    echo "   Private Key: $key_file"
    
    return 0
}

_archive_invalid_ssl_file() {
    local target="$1"
    _ARCHIVED_SSL_DEST=""
    if [ ! -e "$target" ] && [ ! -L "$target" ]; then
        return 0
    fi
    local ts
    ts=$(date -u +%Y%m%dT%H%M%SZ 2>/dev/null || echo "unknown")
    local dest="${target}.invalid-${ts}"
    local n=1
    while [ -e "$dest" ] || [ -L "$dest" ]; do
        dest="${target}.invalid-${ts}-${n}"
        n=$((n + 1))
    done
    if ! mv -f "$target" "$dest"; then
        echo "❌ Failed to archive invalid/partial SSL file: $target -> $dest" >&2
        return 1
    fi
    _ARCHIVED_SSL_DEST="$dest"
    echo "📦 Archived invalid/partial SSL file: $target -> $dest"
    return 0
}

_archive_invalid_ssl_pair() {
    local cert_file="$1"
    local key_file="$2"
    local archived_cert=""
    if ! _archive_invalid_ssl_file "$cert_file"; then
        return 1
    fi
    archived_cert="$_ARCHIVED_SSL_DEST"
    if ! _archive_invalid_ssl_file "$key_file"; then
        if [ -n "$archived_cert" ] && [ ! -e "$cert_file" ] && [ ! -L "$cert_file" ]; then
            if mv -f "$archived_cert" "$cert_file"; then
                echo "↩️ Restored archived certificate after key archive failure: $cert_file" >&2
            else
                echo "⚠️ Failed to roll back archived certificate: $archived_cert -> $cert_file" >&2
                echo "   Certificate remains at $archived_cert; restore it manually before restarting." >&2
            fi
        fi
        return 1
    fi
    return 0
}

ensure_ssl_certificates() {
    local cert_file="$1"
    local key_file="$2"

    # Fresh install: neither cert nor key exists -> generate self-signed pair.
    if [ ! -e "$cert_file" ] && [ ! -L "$cert_file" ] && [ ! -e "$key_file" ] && [ ! -L "$key_file" ]; then
        echo "🔐 SSL certificate and key not found. Generating new certificate..."
        if ! generate_ssl_certificate "$cert_file" "$key_file" "$SSL_DOMAIN" "$SSL_DAYS"; then
            echo "❌ Failed to generate SSL certificate"
            if [ "${DISABLE_SSL:-0}" != "1" ]; then
                return 1
            fi
        fi
    elif [ ! -f "$cert_file" ] || [ ! -f "$key_file" ]; then
        echo "❌ Incomplete SSL certificate pair detected (only one of cert/key exists or is non-regular)."
        echo "   Certificate: $cert_file"
        echo "   Key: $key_file"
        if [ "${AUTO_REGENERATE_CERT:-0}" = "1" ]; then
            echo "🔄 AUTO_REGENERATE_CERT=1: archiving partial files and regenerating self-signed SSL certificate..."
            if ! _archive_invalid_ssl_pair "$cert_file" "$key_file"; then
                echo "❌ Refusing to regenerate SSL certificate because existing files could not be archived."
                if [ "${DISABLE_SSL:-0}" != "1" ]; then
                    return 1
                fi
                echo "⚠️ SSL disabled, continuing without HTTPS..."
                return 0
            fi
            if generate_ssl_certificate "$cert_file" "$key_file" "$SSL_DOMAIN" "$SSL_DAYS"; then
                echo "✅ Successfully regenerated SSL certificate"
            else
                echo "❌ Failed to regenerate valid SSL certificate"
                if [ "${DISABLE_SSL:-0}" != "1" ]; then
                    return 1
                fi
            fi
        else
            echo "   Existing SSL files have been preserved untouched."
            echo "   Please supply both valid files, remove them to generate a fresh self-signed pair,"
            echo "   set AUTO_REGENERATE_CERT=1 (archives invalid files to *.invalid-<ts> and regenerates),"
            echo "   or set DISABLE_SSL=1 to skip SSL."
            if [ "${DISABLE_SSL:-0}" != "1" ]; then
                return 1
            else
                echo "⚠️ SSL disabled, continuing without HTTPS..."
                return 0
            fi
        fi
    else
        echo "🔐 Using existing SSL certificate and key"
    fi

    # Validate SSL certificate and key pair.
    if [ -f "$cert_file" ] && [ -f "$key_file" ]; then
        if ! validate_ssl_certificate "$cert_file" "$key_file"; then
            echo "❌ SSL certificate validation failed."
            if [ "${AUTO_REGENERATE_CERT:-0}" = "1" ]; then
                echo "🔄 AUTO_REGENERATE_CERT=1: archiving invalid SSL files and regenerating..."
                if ! _archive_invalid_ssl_pair "$cert_file" "$key_file"; then
                    echo "❌ Refusing to regenerate SSL certificate because existing files could not be archived."
                    if [ "${DISABLE_SSL:-0}" != "1" ]; then
                        return 1
                    fi
                    echo "⚠️ SSL disabled, continuing without HTTPS..."
                    return 0
                fi
                if generate_ssl_certificate "$cert_file" "$key_file" "$SSL_DOMAIN" "$SSL_DAYS"; then
                    echo "✅ Successfully regenerated SSL certificate"
                else
                    echo "❌ Failed to regenerate valid SSL certificate"
                    if [ "${DISABLE_SSL:-0}" != "1" ]; then
                        return 1
                    fi
                fi
            else
                echo "❌ SSL certificate validation failed. Existing files have been preserved untouched."
                echo "   Certificate: $cert_file"
                echo "   Key: $key_file"
                echo "   Note: passphrase-protected private keys are not supported in non-interactive container startup."
                echo "   You can either:"
                echo "   1. Fix/decrypt the certificate and key files"
                echo "   2. Set AUTO_REGENERATE_CERT=1 to archive invalid files (*.invalid-<ts>) and regenerate"
                echo "   3. Set environment variable DISABLE_SSL=1 to skip SSL"
                if [ "${DISABLE_SSL:-0}" != "1" ]; then
                    return 1
                else
                    echo "⚠️ SSL disabled, continuing without HTTPS..."
                fi
            fi
        fi
    else
        echo "❌ SSL certificate or key file missing"
        if [ "${DISABLE_SSL:-0}" != "1" ]; then
            return 1
        fi
    fi
    return 0
}

# setup_nginx_proxy sets up and writes the Nginx main and site configuration for the container, creating proxy rules (including WebSocket support), static file serving, a health endpoint, bounded request body limits with streaming proxy, and validates the resulting configuration.
setup_nginx_proxy() {
    echo "🌐 Setting up Nginx reverse proxy..."
    
    # 创建必要的日志目录
    mkdir -p /var/log/nginx
    
    # 生成SSL证书和密钥（如果不存在）
    echo "🔐 Setting up SSL certificates..."
    local ssl_dir="${NEKO_SSL_DIR:-/home/neko/ssl}"
    mkdir -p "$ssl_dir"
    
    local cert_file="$ssl_dir/N.E.K.O.crt"
    local key_file="$ssl_dir/N.E.K.O.key"
    
    if ! ensure_ssl_certificates "$cert_file" "$key_file"; then
        exit 1
    fi
    
    # 输出详细的证书信息（就是为了图一乐！）
    if [ "${DISABLE_SSL:-0}" != "1" ] && [ -f "$cert_file" ]; then
        print_certificate_fun_info "$cert_file"
    fi
    
    # 生成分层 Nginx 配置：L0 全局层 / L1a 监听器层 / L1b server 骨架 / L1c 路由表。
    # HTTP 与 HTTPS 两种模式的差异只存在于 L1a（listener.conf）；路由表与转发头
    # 片段两种模式共用一份，因此不存在"改了一处忘了另一处"的静默回归。
    # 分层依据、不变量与改法见 docker/nginx/README.md。
    # 失败必须中止启动：渲染一半的配置交给 nginx -t 是"先崩后查"，而渲染器自己
    # 已经知道哪里失败了（模板缺失 / 变量未注入 / 写入失败）。
    if ! render_nginx_configuration "$cert_file" "$key_file"; then
        echo "❌ 渲染 Nginx 配置失败（模板缺失 / 变量未注入 / 写入失败），停止启动"
        exit 1
    fi

    # 测试Nginx配置
    echo "🔧 Testing Nginx configuration..."
    if nginx -t; then
        echo "✅ Nginx configuration is valid"
    else
        echo "❌ Nginx configuration test failed"
        # 显示详细的错误信息
        nginx -t 2>&1
        exit 1
    fi
}

# 4. Nginx热重载器函数
start_nginx_reloader() {
    if [ "${NGINX_AUTO_RELOAD}" != "1" ]; then
        echo "⚠️ Nginx auto-reloader disabled"
        return 0
    fi
    
    echo "🔄 Starting Nginx configuration auto-reloader (every 5 minutes)..."
    
    # 记录初始配置文件的修改时间。分层之后配置由多个文件组成，全部纳入指纹：
    # 用户覆盖 snippets/ 或 locations.conf 时同样能触发重载。
    local ssl_dir="${NEKO_SSL_DIR:-/home/neko/ssl}"
    local ssl_cert="$ssl_dir/N.E.K.O.crt"
    local ssl_key="$ssl_dir/N.E.K.O.key"
    local -a nginx_confs=(
        /etc/nginx/nginx.conf
        /etc/nginx/conf.d/neko-proxy.conf
        "$NGINX_NEKO_DIR/listener.conf"
        "$NGINX_NEKO_DIR/locations.conf"
    )
    # 片段目录同样参与指纹；glob 未匹配时保持字面量，用 -e 兜住
    for _nginx_snippet in "$NGINX_NEKO_DIR"/snippets/*.conf; do
        if [ -e "$_nginx_snippet" ]; then
            nginx_confs+=("$_nginx_snippet")
        fi
    done
    
    local last_conf_time=$(stat -c %Y "${nginx_confs[@]}" 2>/dev/null)
    local last_ssl_time=""
    
    if [ -f "$ssl_cert" ] && [ -f "$ssl_key" ]; then
        last_ssl_time=$(stat -c %Y "$ssl_cert" "$ssl_key" 2>/dev/null)
    fi
    
    # 热重载循环
    while true; do
        sleep 300  # 每5分钟检查一次
        
        echo "🔄 Checking for configuration changes..."
        
        local changed=0
        
        # 检查Nginx配置文件是否变化
        local current_conf_time=$(stat -c %Y "${nginx_confs[@]}" 2>/dev/null)
        if [ "$current_conf_time" != "$last_conf_time" ]; then
            echo "📄 Nginx configuration files changed"
            changed=1
            last_conf_time="$current_conf_time"
        fi
        
        # 检查SSL证书文件是否变化（如果SSL启用）
        if [ "${DISABLE_SSL:-0}" != "1" ] && [ -f "$ssl_cert" ] && [ -f "$ssl_key" ]; then
            local current_ssl_time=$(stat -c %Y "$ssl_cert" "$ssl_key" 2>/dev/null)
            if [ "$current_ssl_time" != "$last_ssl_time" ]; then
                echo "🔐 SSL certificate files changed"
                changed=1
                last_ssl_time="$current_ssl_time"
                
                # 重新验证SSL证书
                if validate_ssl_certificate "$ssl_cert" "$ssl_key"; then
                    echo "✅ SSL certificate validation passed"
                else
                    echo "❌ SSL certificate validation failed"
                    echo "   Skipping reload until certificate issues are fixed"
                    continue
                fi
            fi
        fi
        
        # 如果有变化，执行热重载
        if [ "$changed" -eq 1 ]; then
            echo "🔄 Configuration changed, reloading Nginx..."
            
            # 测试Nginx配置
            if nginx -t; then
                echo "✅ Nginx configuration test passed"
                
                # 执行热重载
                if nginx -s reload; then
                    echo "✅ Nginx successfully reloaded"
                else
                    echo "❌ Nginx reload failed, trying restart..."
                    # 如果热重载失败，尝试重启
                    nginx -s quit 2>/dev/null || true
                    sleep 2
                    nginx -g "daemon off;" &
                    local nginx_pid=$!
                    # 更新Nginx PID
                    for i in "${!PIDS[@]}"; do
                        if [[ "${PIDS[$i]}" =~ ^[0-9]+$ ]] && ! kill -0 "${PIDS[$i]}" 2>/dev/null; then
                            PIDS[$i]=$nginx_pid
                            echo "✅ Nginx restarted with PID: $nginx_pid"
                            break
                        fi
                    done
                fi
            else
                echo "❌ Nginx configuration test failed, skipping reload"
                echo "   Check configuration with: nginx -t"
            fi
        else
            echo "✅ No configuration changes detected"
        fi
    done
}

# 5. 配置管理优化
migrate_legacy_bootstrap_config() {
    # Older images generated this file below /app, which is normally a
    # container-writable layer rather than a persistent mount.  When it is
    # still available (for example an operator retains an old /app/config
    # mount), seed the new runtime root before setup_configuration decides
    # whether a bootstrap file exists.  An explicit force update intentionally
    # wins over this compatibility path.
    local LEGACY_CONFIG_FILE="${NEKO_LEGACY_CONFIG_FILE:-/app/config/core_config.json}"
    local CONFIG_ROOT="${NEKO_STORAGE_SELECTED_ROOT:-${XDG_DATA_HOME:-/home/neko/.local/share}/N.E.K.O}"
    local RUNTIME_CONFIG_FILE="$CONFIG_ROOT/config/core_config.json"
    local RUNTIME_CONFIG_DIR="$(dirname "$RUNTIME_CONFIG_FILE")"
    local TEMP_CONFIG_FILE=""

    if [ -n "${NEKO_FORCE_ENV_UPDATE:-}" ] || [ -f "$RUNTIME_CONFIG_FILE" ] || [ ! -f "$LEGACY_CONFIG_FILE" ]; then
        return 0
    fi

    mkdir -p "$RUNTIME_CONFIG_DIR"
    if ! TEMP_CONFIG_FILE=$(umask 077 && mktemp "$RUNTIME_CONFIG_DIR/.core_config.json.migrate.XXXXXX"); then
        echo "❌ Failed to create a temporary file for legacy configuration migration"
        return 1
    fi
    if ! cp "$LEGACY_CONFIG_FILE" "$TEMP_CONFIG_FILE"; then
        rm -f "$TEMP_CONFIG_FILE"
        echo "❌ Failed to copy legacy configuration into the persistent runtime root"
        return 1
    fi
    if [ "$(id -u)" -eq 0 ] && ! chown -h 1000:1000 "$TEMP_CONFIG_FILE"; then
        rm -f "$TEMP_CONFIG_FILE"
        echo "❌ Failed to set ownership on migrated configuration file"
        return 1
    fi
    if ! chmod 600 "$TEMP_CONFIG_FILE" || ! mv -f "$TEMP_CONFIG_FILE" "$RUNTIME_CONFIG_FILE"; then
        rm -f "$TEMP_CONFIG_FILE"
        echo "❌ Failed to finalize legacy configuration migration"
        return 1
    fi
    echo "📦 Migrated legacy /app/config/core_config.json into the persistent runtime root"
}

setup_configuration() {
    echo "📝 Setting up configuration..."
    # Keep the bootstrap file in the same runtime root selected by
    # ConfigManager.  /app/config belongs to the image layer and would be lost
    # whenever the container is recreated.
    local CONFIG_ROOT="${NEKO_STORAGE_SELECTED_ROOT:-${XDG_DATA_HOME:-/home/neko/.local/share}/N.E.K.O}"
    local CONFIG_DIR="$CONFIG_ROOT/config"
    local CORE_CONFIG_FILE="$CONFIG_DIR/core_config.json"
    
    mkdir -p "$CONFIG_DIR"
    
    # 只有在配置文件不存在或强制更新时才生成
    if [ ! -f "$CORE_CONFIG_FILE" ] || [ -n "${NEKO_FORCE_ENV_UPDATE:-}" ]; then
        local TEMP_CONFIG_FILE=""
        if ! TEMP_CONFIG_FILE=$(umask 077 && mktemp "$CONFIG_DIR/.core_config.json.XXXXXX"); then
            echo "❌ Failed to create a temporary configuration file"
            return 1
        fi
        if ! cat > "$TEMP_CONFIG_FILE" <<EOF
{
  "coreApiKey": "${NEKO_CORE_API_KEY:-}",
  "coreApi": "${NEKO_CORE_API:-qwen}",
  "assistApi": "${NEKO_ASSIST_API:-qwen}",
  "assistApiKeyQwen": "${NEKO_ASSIST_API_KEY_QWEN:-}",
  "assistApiKeyOpenai": "${NEKO_ASSIST_API_KEY_OPENAI:-}",
  "assistApiKeyGlm": "${NEKO_ASSIST_API_KEY_GLM:-}",
  "assistApiKeyStep": "${NEKO_ASSIST_API_KEY_STEP:-}",
  "assistApiKeySilicon": "${NEKO_ASSIST_API_KEY_SILICON:-}",
  "assistApiKeyGrok": "${NEKO_ASSIST_API_KEY_GROK:-}",
  "assistApiKeyDoubao": "${NEKO_ASSIST_API_KEY_DOUBAO:-}",
  "mcpToken": "${NEKO_MCP_TOKEN:-}"
}
EOF
        then
            rm -f "$TEMP_CONFIG_FILE"
            echo "❌ Failed to write temporary configuration file"
            return 1
        fi
        if [ "$(id -u)" -eq 0 ] && ! chown -h 1000:1000 "$TEMP_CONFIG_FILE"; then
            rm -f "$TEMP_CONFIG_FILE"
            echo "❌ Failed to set ownership on configuration file"
            return 1
        fi
        if ! chmod 600 "$TEMP_CONFIG_FILE" || ! mv -f "$TEMP_CONFIG_FILE" "$CORE_CONFIG_FILE"; then
            rm -f "$TEMP_CONFIG_FILE"
            echo "❌ Failed to install configuration file"
            return 1
        fi
        echo "✅ Configuration file created/updated"
    else
        if [ -f "$CORE_CONFIG_FILE" ] && [ ! -L "$CORE_CONFIG_FILE" ]; then
            if [ "$(id -u)" -eq 0 ] && ! chown -h 1000:1000 "$CORE_CONFIG_FILE"; then
                echo "⚠️ Failed to set ownership on existing configuration file; permissions were not tightened: $CORE_CONFIG_FILE"
            elif ! chmod 600 "$CORE_CONFIG_FILE"; then
                echo "⚠️ Failed to tighten permissions to 600 on existing configuration file: $CORE_CONFIG_FILE"
            fi
        fi
        echo "📄 Using existing configuration"
    fi
    
    # 安全显示配置（隐藏敏感信息）
    echo "🔧 Runtime Configuration:"
    echo "   Core API: ${NEKO_CORE_API:-qwen}"
    echo "   Assist API: ${NEKO_ASSIST_API:-qwen}"
    echo "   Main Server Port: ${NEKO_MAIN_SERVER_PORT:-48911}"
    echo "   Nginx HTTP Port: ${NGINX_PORT}"
    echo "   Nginx HTTPS Port: ${NGINX_SSL_PORT}"
    echo "   SSL Domain: ${SSL_DOMAIN}"
    echo "   SSL Validity: ${SSL_DAYS} days (~$(($SSL_DAYS/365)) years)"
    echo "   SSL Enabled: $([ "${DISABLE_SSL:-0}" = "1" ] && echo "No" || echo "Yes")"
    echo "   Auto-regenerate cert: $([ "${AUTO_REGENERATE_CERT:-0}" = "1" ] && echo "Yes" || echo "No")"
    echo "   Nginx auto-reload: $([ "${NGINX_AUTO_RELOAD:-1}" = "1" ] && echo "Enabled (every 5 min)" || echo "Disabled")"
}

# 6. 依赖管理优化
setup_dependencies() {
    echo "📦 Setting up dependencies..."
    cd /app
    
    # 激活虚拟环境（如果存在）
    if [ -f ".venv/bin/activate" ]; then
        source .venv/bin/activate
    fi
    
    # 使用uv sync安装依赖
    echo "   Installing Python dependencies using uv..."
    
    # 检查是否存在uv.lock
    local -a uv_dev_args=(--no-dev)
    if [ "${NEKO_INSTALL_DEV_DEPS:-0}" = "1" ]; then
        uv_dev_args=()
    fi
    #
    # 带 --frozen：镜像里的 uv.lock 与 pyproject.toml 是同一个 commit 的，运行时
    # 只需要补齐/校验环境，不该重新解析依赖（那会联网、且可能改掉锁）。缺锁时才
    # 退回普通 uv sync。
    if [ -f "uv.lock" ]; then
        # --locked：先断言 uv.lock 与 pyproject.toml 一致，再按锁安装。
        # 注意不能用 --frozen —— 它的语义是"同步但不更新锁"，锁过期时**不会报错**，
        # 而是照旧装旧依赖集合；那会让"源码挂进容器"的开发场景静默缺依赖。
        #
        # 锁过期时 --locked 会失败，那不是配置错误，是"源码比锁新"：退回普通
        # sync 重新解析并告警，让容器起得来，而不是把开发挡在门外。
        # 生产镜像里两者一致，这条永不触发。
        if ! uv sync --locked "${uv_dev_args[@]+"${uv_dev_args[@]}"}"; then
            echo "⚠️ uv sync --frozen 失败：容器里的 pyproject.toml 与 uv.lock 不一致"
            echo "   常见于把源码挂进容器做开发（源码比锁新）。退回普通 uv sync 重新解析依赖。"
            echo "   生产镜像里两者应当一致；若未挂载源码也出现本提示，请检查镜像版本。"
            uv sync "${uv_dev_args[@]+"${uv_dev_args[@]}"}"
        fi
    else
        # 如果没有锁定文件，尝试初始化
        if [ -f "pyproject.toml" ]; then
            uv sync "${uv_dev_args[@]+"${uv_dev_args[@]}"}"
        else
            echo "⚠️ No pyproject.toml found. Initializing project..."
            uv init --non-interactive
            uv sync "${uv_dev_args[@]+"${uv_dev_args[@]}"}"
        fi
    fi
    
    # uv sync 以 root 运行，生成的文件归 root；服务以 neko 用户运行，须修正权限。
    #
    # 只改属主不对的条目（与数据目录那段同一写法）。镜像里这些目录本来就是 neko
    # 的，无条件 chown -R 会对每个来自镜像层的 inode 发起 chown，在 overlayfs 上
    # 触发 copy-up —— 等于每次启动都把整棵 .venv 复制进容器可写层，低配机器上
    # 是实打实的磁盘与启动时间开销。稳态下这一遍是纯遍历、不产生写入。
    echo "🔧 Aligning /app ownership for neko user (only wrong entries)..."
    for _app_dir in /app/.venv /app/docs /app/templates /app/static; do
        [ -e "$_app_dir" ] || continue
        find "$_app_dir" \( ! -user neko -o ! -group neko \) -exec chown -h neko:neko {} + 2>/dev/null \
            || echo "⚠️ Could not align ownership of $_app_dir (non-fatal)"
    done
    unset _app_dir
    
    echo "✅ Dependencies installed successfully"
}

ensure_shared_instance_id() {
    local py_bin="${1:-python3}"
    local raw_id="${NEKO_INSTANCE_ID:-}"
    local trimmed_id="${raw_id//[[:space:]]/}"
    if [ -n "$trimmed_id" ]; then
        export NEKO_INSTANCE_ID
        return 0
    fi

    local generated_id=""
    if [ -r /proc/sys/kernel/random/uuid ]; then
        generated_id="$(tr -d '\n\r-' < /proc/sys/kernel/random/uuid 2>/dev/null || true)"
    fi
    if [ -z "$generated_id" ] && command -v "$py_bin" >/dev/null 2>&1; then
        generated_id="$("$py_bin" -c 'import uuid; print(uuid.uuid4().hex)' 2>/dev/null || true)"
    fi
    if [ -z "$generated_id" ] && command -v openssl >/dev/null 2>&1; then
        generated_id="$(openssl rand -hex 16 2>/dev/null || true)"
    fi
    if [ -z "$generated_id" ]; then
        echo "❌ Failed to generate shared NEKO_INSTANCE_ID" >&2
        return 1
    fi
    export NEKO_INSTANCE_ID="$generated_id"
}

# One credential per container start for main_server <-> plugin server tool
# registration. Each of the two processes gets its own copy in a file that it
# reads and deletes at import; the value is never exported or printed.
prepare_tool_registration_token_files() {
    local py_bin="${1:-python3}"
    local token=""
    if command -v "$py_bin" >/dev/null 2>&1; then
        token="$("$py_bin" -c 'import secrets; print(secrets.token_urlsafe(32))' 2>/dev/null || true)"
    fi
    if [ -z "$token" ] && command -v openssl >/dev/null 2>&1; then
        token="$(openssl rand -hex 32 2>/dev/null || true)"
    fi
    if [ -z "$token" ]; then
        echo "❌ Failed to generate the tool registration credential" >&2
        return 1
    fi
    TOOL_REGISTRATION_TOKEN_DIR="$(mktemp -d)" || return 1
    chmod 700 "$TOOL_REGISTRATION_TOKEN_DIR"
    local name
    for name in main agent; do
        (umask 077 && printf '%s' "$token" > "$TOOL_REGISTRATION_TOKEN_DIR/$name") || return 1
    done
    token=""
    if id neko >/dev/null 2>&1; then
        chown -R neko "$TOOL_REGISTRATION_TOKEN_DIR" 2>/dev/null || true
    fi
}

# Wait until the server started as PID $2 has read and deleted its credential
# file $1 (it does so at import). Stops early if that process exits. On
# failure the credential directory is removed: a server that has not loaded
# its file would hold a different credential than the other one.
wait_for_tool_registration_credential() {
    local file="$TOOL_REGISTRATION_TOKEN_DIR/$1"
    local pid="$2"
    local waited=0
    while [ -e "$file" ] && [ "$waited" -lt 600 ] && kill -0 "$pid" 2>/dev/null; do
        sleep 0.5
        waited=$((waited + 1))
    done
    if [ -e "$file" ]; then
        rm -rf "$TOOL_REGISTRATION_TOKEN_DIR"
        echo "❌ $1 server did not load the tool registration credential" >&2
        return 1
    fi
}

# 7. 服务启动优化
start_services() {
    echo "🚀 Starting N.E.K.O. services..."
    cd /app
    
    # Use the virtual environment's Python interpreter
    local VENV_PYTHON="/app/.venv/bin/python"
    
    # Verify venv exists
    if [ ! -f "$VENV_PYTHON" ]; then
        echo "❌ Virtual environment not found at /app/.venv!"
        echo "   Attempting to use system python3 as fallback..."
        VENV_PYTHON="python3"
    fi

    # 三个独立进程必须在启动前拿到同一个 NEKO_INSTANCE_ID，否则各自随机生成
    # AUTOSTART_CSRF_TOKEN，导致 plugin server 的 console_proxy 与知识/剧场桥接
    # 转发给主服务的写请求全部因 CSRF 不匹配被 403/502 拒绝 (#4019 P4/R04)。
    ensure_shared_instance_id "$VENV_PYTHON" || return 1

    # Finish or undo a character rename / delete the previous run died in the
    # middle of, as the desktop launcher does before it starts the servers.
    # It runs in the foreground and must be done before the memory server
    # starts: once that server opens a character's database, the character's
    # directories cannot be moved back. Same user and environment as the
    # servers, so it resolves the same data root. It never stops the start.
    # No time limit: normally a few directory renames, but on a slow volume
    # a `docker stop` meanwhile kills it after the grace period, and each run
    # cut short counts as one of a journal's three recovery attempts. It logs
    # how long it took, here and in the main server's log file.
    echo "   Recovering interrupted character renames / deletes..."
    runuser -u neko -- "$VENV_PYTHON" -m launcher_core.character_operation_recovery \
        || echo "⚠️ Character operation recovery did not finish; starting the services anyway"

    prepare_tool_registration_token_files "$VENV_PYTHON" || return 1
    
    # PR #1265: 4 个 server 入口搬进 app/ 子包；这里跟着改成 app/<name>.py
    # PR #2265: agent_server 拆成包（app/agent_server/），存在性检查落在包的
    # __main__.py 上；启动命令对包用 python -m（直跑 __main__.py 会丢 repo
    # 根的 sys.path，config 等顶层包会 import 不到）。
    # PR #2264: memory_server 同样包化（app/memory_server/），走同一机制；
    # 其 __main__.py 顶部另带 sys.path bootstrap，文件直跑亦等价，但统一用 -m。
    local services=("app/memory_server/__main__.py" "app/main_server/__main__.py" "app/agent_server/__main__.py")

    for service in "${services[@]}"; do
        if [ ! -f "$service" ]; then
            echo "❌ Service file $service not found!"
            # 对关键服务直接失败
            if [[ "$service" == "app/main_server/__main__.py" ]] || [[ "$service" == "app/memory_server/__main__.py" ]]; then
                return 1
            fi
            continue
        fi

        echo "   Starting $service as neko user..."
        # 启动服务并记录PID（以 neko 用户运行，使用 venv 的 Python）
        if [[ "$service" == "app/agent_server/__main__.py" ]]; then
            runuser -u neko -- env NEKO_TOOL_REGISTRATION_TOKEN_FILE="$TOOL_REGISTRATION_TOKEN_DIR/agent" \
                "$VENV_PYTHON" -m app.agent_server &
        elif [[ "$service" == "app/memory_server/__main__.py" ]]; then
            runuser -u neko -- "$VENV_PYTHON" -m app.memory_server &
        elif [[ "$service" == "app/main_server/__main__.py" ]]; then
            runuser -u neko -- env NEKO_TOOL_REGISTRATION_TOKEN_FILE="$TOOL_REGISTRATION_TOKEN_DIR/main" \
                "$VENV_PYTHON" -m app.main_server &
        else
            runuser -u neko -- "$VENV_PYTHON" "$service" &
        fi
        local pid=$!
        PIDS+=("$pid")
        echo "     Started $service with PID: $pid (running as neko)"
        # Each server deletes its credential file at import. agent_server starts
        # only after main_server has loaded its copy.
        if [[ "$service" == "app/main_server/__main__.py" ]]; then
            wait_for_tool_registration_credential main "$pid" || return 1
        elif [[ "$service" == "app/agent_server/__main__.py" ]]; then
            wait_for_tool_registration_credential agent "$pid" || return 1
        fi
        sleep 5  # 给服务启动留出更多时间
    done
    
    # Both servers have read their copies by now; nothing of the credential
    # stays on disk even if a server was skipped.
    rm -rf "$TOOL_REGISTRATION_TOKEN_DIR"

    # 健康检查
    echo "🔍 Performing health checks..."
    sleep 15
    
    # 检查进程是否运行
    for pid in "${PIDS[@]}"; do
        if kill -0 "$pid" 2>/dev/null; then
            echo "✅ Process $pid is running"
        else
            echo "❌ Process $pid failed to start"
            return 1
        fi
    done
    
    # 检查主服务端口（内部检查）
    if command -v ss &> /dev/null; then
        if ss -tuln | grep -q ":${NEKO_MAIN_SERVER_PORT} "; then
            echo "✅ Main server is listening on port ${NEKO_MAIN_SERVER_PORT}"
        else
            echo "❌ Main server failed to bind to port"
            return 1
        fi
    else
        echo "⚠️ Port check skipped (ss command not available)"
    fi
    
    echo "🎉 All N.E.K.O services started successfully!"
}

# 8. 启动Nginx代理
start_nginx_proxy() {
    echo "🌐 Starting Nginx reverse proxy..."
    
    # 启动Nginx
    nginx -g "daemon off;" &
    local nginx_pid=$!
    PIDS+=("$nginx_pid")
    
    sleep 3
    
    # 检查Nginx是否运行
    if kill -0 "$nginx_pid" 2>/dev/null; then
        echo "✅ Nginx is running with PID: $nginx_pid"
    else
        echo "❌ Nginx failed to start"
        return 1
    fi
    
    # 检查Nginx端口
    if command -v ss &> /dev/null; then
        echo "🔌 Checking HTTP port (${NGINX_PORT})..."
        if ss -tuln | grep -q ":${NGINX_PORT} "; then
            echo "✅ Nginx is listening on HTTP port ${NGINX_PORT}"
        else
            echo "❌ Nginx failed to bind to HTTP port ${NGINX_PORT}"
            return 1
        fi
        
        if [ "${DISABLE_SSL:-0}" != "1" ]; then
            echo "🔌 Checking HTTPS port (${NGINX_SSL_PORT})..."
            if ss -tuln | grep -q ":${NGINX_SSL_PORT} "; then
                echo "✅ Nginx is listening on HTTPS port ${NGINX_SSL_PORT}"
            else
                echo "❌ Nginx failed to bind to HTTPS port ${NGINX_SSL_PORT}"
                return 1
            fi
        fi
    fi
    
    echo "🌐 Nginx proxy accessible at:"
    echo "   HTTP: http://localhost:${NGINX_PORT}"
    if [ "${DISABLE_SSL:-0}" != "1" ]; then
        echo "   HTTPS: https://localhost:${NGINX_SSL_PORT}"
    else
        echo "   HTTPS: Disabled"
    fi
    echo "📊 Original service at: http://127.0.0.1:${NEKO_MAIN_SERVER_PORT}"
    
    # 启动Nginx热重载器
    if [ "${NGINX_AUTO_RELOAD}" = "1" ]; then
        start_nginx_reloader &
        RELOADER_PID=$!
        echo "🔄 Nginx auto-reloader started with PID: $RELOADER_PID"
    fi
    
    return 0
}

# ── 旧版挂载布局检测 ──────────────────────────────────────────
# 数据挂载从 ./N.E.K.O + ./ssl 两条合并成了 ./neko-home 一条。被落下的旧目录在
# 宿主机上，根本没挂进容器，所以这里无法自动迁移；能做的只是在认出「这是一次升级」
# 时把话说清楚，免得用户把一个空数据目录当成正常的全新安装。仍可访问的旧
# /app/config/core_config.json 会被迁移；已经随旧容器删除的那份则无法自动恢复。
# 快照必须在本脚本自己往 /home/neko 和 /app/logs 写东西之前取。
LEGACY_LAYOUT_HINT=""

detect_legacy_layout() {
    local data_root="/home/neko/.local/share/N.E.K.O"

    # 放错位置的旧目录先查，且不拿「数据根是否为空」当前提。用户很可能是先用新版
    # 起了一次（应用于是往数据根写了一份默认配置），发现东西不见了才去搬旧目录，
    # 而后搬错层 —— 那正是最该提醒的时刻，此时数据根恰恰是非空的。这两个目录名
    # 应用自己永远不会在家目录根下创建，出现即是人为放置。
    #
    # 痕迹一：旧的 N.E.K.O 目录被整个当成了 neko-home，数据根的子目录直接躺在家目录里
    if [ -d /home/neko/config ] || [ -d /home/neko/memory ]; then
        LEGACY_LAYOUT_HINT="wrong-level"
        return 0
    fi

    # 痕迹二：旧目录搬进 neko-home 了，但没落到 XDG 路径下
    if [ -d /home/neko/N.E.K.O ]; then
        LEGACY_LAYOUT_HINT="wrong-depth"
        return 0
    fi

    # 剩下这条必须以数据根为空为前提：日志有历史 + 数据根有内容 = 正常运行中
    if [ -n "$(ls -A "$data_root" 2>/dev/null)" ]; then
        return 0
    fi

    # 痕迹三：./logs 里有历史日志 → 这个部署以前跑起来过，而数据目录却是空的。
    # 典型的「直接 pull 新镜像重启」，旧数据还留在宿主机的 ./N.E.K.O 里。
    if [ -n "$(find /app/logs -type f -name '*.log' 2>/dev/null | head -n 1)" ]; then
        LEGACY_LAYOUT_HINT="stale-logs"
    fi

    return 0
}

# ── 插件数据持久化边界检测 ────────────────────────────────────
# 插件数据默认全部落在持久化根内的以下位置：
#   <root>/plugins                      插件状态（配置 / 数据）
#   <root>/plugin_host_state.json       插件控制面状态（权限 / 启停 / 安装记录）
#   <root>/plugins.lock.json            插件安装锁（plugin_host_state.json 默认落在其同目录）
#   <root>/.neko-plugin-installations   用户安装的插件代码（含 vendor/ 依赖）
#   <root>/.neko-plugin-packages        安装包落地（.neko-plugin / .neko-bundle）
#   <root>/.neko-package-profiles       包 profile
#
# 以下环境变量可以把它们挪走。一旦指向挂载之外，插件数据就不会随容器保存 ——
# 容器重建即丢，而且**没有任何报错**，直到用户发现插件配置和依赖都没了。
# 这里只检测、不改写，也不阻止启动。
warn_plugin_roots_outside_mount() {
    local var value
    for var in PLUGIN_CONFIG_ROOT PLUGIN_PACKAGES_ROOT PACKAGE_PROFILES_ROOT NEKO_PLUGIN_HOST_STATE_PATH NEKO_PLUGIN_INSTALL_LOCK_PATH; do
        value="${!var:-}"
        [ -n "$value" ] || continue
        case "$value" in
            /home/neko/*) ;;
            *)
                echo "⚠️  $var=$value 指向持久化挂载 (/home/neko) 之外"
                echo "    对应用户插件数据不会随容器保存，容器重建后会丢失。"
                echo "    默认位置在 /home/neko/.local/share/N.E.K.O 下；确实要自定义"
                echo "    目录时，请把那个目录也加进 compose 的 volumes。"
                ;;
        esac
    done
}

warn_legacy_layout() {
    if [ -z "$LEGACY_LAYOUT_HINT" ]; then
        return 0
    fi

    echo ""
    echo "=================================================="
    echo "⚠️  检测到旧版部署的痕迹"
    case "$LEGACY_LAYOUT_HINT" in
        wrong-level)
            echo "   /home/neko 下直接出现了 config/ 或 memory/ —— 旧的 N.E.K.O 目录"
            echo "   可能被整个当成了 neko-home。它应该放在下面这一层："
            echo "       neko-home/.local/share/N.E.K.O/"
            echo "   若那个位置已经有本次启动生成的默认配置，别直接覆盖，按内容合并："
            echo "       cp -a neko-home/config neko-home/memory ... neko-home/.local/share/N.E.K.O/"
            ;;
        wrong-depth)
            echo "   /home/neko/N.E.K.O 存在，但服务读的是 .local/share 下的路径。"
            echo "   请把它的内容并到：neko-home/.local/share/N.E.K.O/"
            echo "       cp -a neko-home/N.E.K.O/. neko-home/.local/share/N.E.K.O/ \\"
            echo "         && rm -rf neko-home/N.E.K.O"
            ;;
        stale-logs)
            echo "   日志目录里有历史日志，说明这个部署以前跑过，而数据目录是空的。"
            echo "   本版本把 ./N.E.K.O + ./ssl 两个挂载合并成了 ./neko-home 一个。"
            echo "   先看宿主机上的 N.E.K.O/ 是不是空的："
            echo "     · 非空 —— 数据还在，停容器后执行（直接 mv 会多套一层，本次"
            echo "       启动已经在 neko-home 下建好了同名目录）："
            echo "         mkdir -p neko-home/.local/share/N.E.K.O neko-home/ssl"
            echo "         cp -a N.E.K.O/. neko-home/.local/share/N.E.K.O/ && rm -rf N.E.K.O"
            echo "         cp -a ssl/.     neko-home/ssl/                 && rm -rf ssl"
            echo "     · 空 —— 此前跟的是旧版 README，其挂载目标从来对不上服务的实际"
            echo "       写入位置，数据只存在于旧容器里。若那个容器已被重建或删除，"
            echo "       这部分数据无法找回。"
            ;;
    esac
    echo "   详见 README「从旧版本升级」一节。全新安装可忽略本提示。"
    echo "=================================================="
    echo ""
}

# 9. 主执行流程
main() {
    echo "=================================================="
    echo "   N.E.K.O. Container with Nginx Proxy - Startup"
    echo "=================================================="

    # 镜像/应用身份。中枢排障第一问就是"你跑的是哪一版"，而滚动 tag
    # （latest / ci-standard）在容器里反查不出任何东西。镜像版本与 revision 由 CI
    # 在构建时注入（本地 docker build 为空 → unknown）；应用版本从代码常量读，
    # 不启 Python 进程。
    _app_version=$(awk -F'"' '/^APP_VERSION *=/{print $2; exit}' /app/config/application.py 2>/dev/null)
    echo "🏷️  Image: ${NEKO_BUILD_VERSION:-unknown} @ ${NEKO_BUILD_REVISION:-unknown} (app ${_app_version:-unknown})"
    unset _app_version

    # 先取快照：后面的 setup_* 会往 /home/neko 和 /app/logs 里写东西
    detect_legacy_layout

    setup_signal_handlers
    check_dependencies
    configure_timezone
    migrate_legacy_bootstrap_config
    setup_configuration
    setup_dependencies
    setup_nginx_proxy
    # 确保数据目录对 neko 用户可写（Docker volume 可能以 root 创建）。
    #
    # 只认应用真正要写的两棵子树，不扫整个 home。合并挂载之后 /home/neko 是宿主
    # 目录，用户完全可以往它下面再挂别的东西；递归整棵树意味着那些嵌套挂载的宿主
    # 侧对象会被改成 neko —— 挂进来的要是个 docker socket，等于把 docker 控制权
    # 交给以 neko 运行的业务进程和插件代码。（-xdev 挡不住：同一宿主文件系统的
    # bind mount 设备号相同。）
    #
    # /home/neko 本身只非递归地给一次：neko 要能在自己家里创建 .cache 之类的
    # 目录，否则运行期任何往 $HOME 写东西的库都会踩坑；但它下面挂了什么不归我们管。
    #
    # ssl/ 因此天然不在范围内。私钥由 root 生成并 chmod 600，nginx 主进程也以
    # root 读取，业务进程没有任何理由读得到它。
    #
    # 只改属主不对的条目：稳态下这一遍是纯遍历、不产生写入。chown 必须带 -h，
    # 否则它会解引用符号链接去改**目标**（`chown -R` 默认 -P 有这层保护，换成
    # find 驱动就没有了）。
    #
    # 失败必须停：三个业务进程都以 neko 跑，数据目录不可写的话它们会在运行期
    # 各处零散报错，比在这里干脆退出难诊断得多。
    #
    # 属主写字面量 1000:1000 而不是 neko:neko —— 两者在本镜像里是同一个（Dockerfile
    # 用 `useradd -u 1000 -g 1000` 固定住了），但这些路径是 bind mount 出去的，落到
    # 宿主机上只有数字有意义：宿主那边没有叫 neko 的账户，它看到的就是 1000，而 1000
    # 恰是绝大多数发行版第一个普通用户的号，对上之后用户不必 sudo 就能管自己的备份。
    # 写死数字也让这层契约在文件里是可见的：改 Dockerfile 里的号就必须同步改这里。
    # 状态目录不接受软链。两条 chown 都带了 -h（不带会解引用命令行参数去改目标），
    # 但那挡不住 find：路径中间那几段的符号链接是内核在解析路径时就跟随掉的，
    # find 根本无从拒绝，于是它会走到 /home/neko 之外的树上，把那里每个不属于
    # 1000 的条目都改掉。与其想办法处理，不如直接不收 —— 想把数据放到别的磁盘，
    # 该在 compose 里把 neko-home 挂到那个位置，而不是在里面做软链。
    for _state_dir in /home/neko/.local /home/neko/.local/share \
                      /home/neko/.local/share/N.E.K.O; do
        if [ -L "$_state_dir" ]; then
            echo "❌ $_state_dir 是符号链接，数据目录不支持这样放"
            echo "   启动时的属主修复会顺着它改到 /home/neko 之外的宿主路径上。"
            echo "   请把它换成真实目录；想让数据落在别的位置，就在 compose 里把"
            echo "   neko-home 直接挂到那个位置。"
            exit 1
        fi
    done
    unset _state_dir

    mkdir -p /home/neko/.local/share/N.E.K.O
    if ! chown -h 1000:1000 /home/neko /home/neko/.local /home/neko/.local/share \
        || ! find /home/neko/.local/share/N.E.K.O \
               \( ! -uid 1000 -o ! -gid 1000 \) -exec chown -h 1000:1000 {} + ; then
        echo "❌ 无法把数据目录的属主改为 1000:1000（容器内的 neko）"
        echo "   宿主机的挂载可能不允许改属主 —— NFS 带 root_squash、CIFS 没带"
        echo "   cifsacl、或只读挂载都会这样。容器内的服务以 neko 身份运行，"
        echo "   数据目录写不进去会在启动之后才零散暴露，所以这里直接停。"
        exit 1
    fi

    # ./logs 挂载点：宿主机上不存在时 Docker 会以 root 创建一个空目录，镜像里给
    # /app/logs 的属主就被盖掉了，DEBUG 级 dev 日志和后备日志目录随之写不进去。
    # 只在它为空时改挂载点本身（不递归）：宿主侧的 ./logs 若是指向别处的符号链接，
    # Docker 挂的是链接目标，容器里的 -L 识别不出来；限定空目录就不会去改一个已有
    # 内容的宿主目录（比如 /var/log）的属主。已有内容时交给管理员处理：宿主侧的
    # docker/preflight.sh 看得见符号链接，由它确认之后再改。
    # 主日志在数据目录里，这里失败不影响服务，所以只警告不退出。
    if [ -d /app/logs ] && [ ! -L /app/logs ] && [ -z "$(ls -A /app/logs 2>/dev/null)" ]; then
        chown -h 1000:1000 /app/logs 2>/dev/null \
            || echo "⚠️ 无法把 /app/logs 的属主改为 1000:1000，DEBUG 日志可能无法写入"
    elif [ -d /app/logs ] && [ "$(stat -c '%u' /app/logs 2>/dev/null)" != 1000 ]; then
        echo "⚠️ /app/logs 非空且属主不是 1000，DEBUG 日志和后备日志可能无法写入。"
        echo "   在宿主机仓库根目录执行预检（会拒绝符号链接，只改目录本身）："
        echo "       sudo sh docker/preflight.sh"
        echo "   覆盖文件改过挂载路径时，按覆盖文件里写的原样传入两个路径："
        echo "       sudo sh docker/preflight.sh <neko-home 路径> <logs 路径>"
    fi

    # 放在服务启动前打印：此时前面的初始化日志已经刷完，这两条不会被淹掉
    warn_plugin_roots_outside_mount
    warn_legacy_layout

    # 启动N.E.K.O服务
    if ! start_services; then
        echo "❌ Failed to start N.E.K.O services"
        exit 1
    fi
    
    # 启动Nginx代理
    if ! start_nginx_proxy; then
        echo "❌ Failed to start Nginx proxy"
        exit 1
    fi
    
    echo "🎉🎉 All systems operational!"
    echo " Project Address: https://github.com/Project-N-E-K-O/N.E.K.O"
    echo "🌐 Web UI accessible via:"
    echo "   HTTP: http://localhost:${NGINX_PORT}"
    if [ "${DISABLE_SSL:-0}" != "1" ]; then
        echo "   HTTPS: https://localhost:${NGINX_SSL_PORT}"
    fi
    echo "🔐 SSL Certificate:"
    echo "   Domain: ${SSL_DOMAIN}"
    echo "   Validity: ${SSL_DAYS} days (~$(($SSL_DAYS/365)) years)"
    echo "🔄 Nginx auto-reload: $([ "${NGINX_AUTO_RELOAD:-1}" = "1" ] && echo "Enabled (every 5 minutes)" || echo "Disabled")"
    echo "Use CTRL+C to stop all services"
    
    # 等待所有进程
    wait
}

# 执行主函数
if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
    main "$@"
fi
