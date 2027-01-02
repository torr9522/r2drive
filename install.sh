#!/usr/bin/env bash
set -Eeuo pipefail

REPO_URL="https://github.com/torr9522/r2drive.git"
APP_DIR="${R2_DRIVE_APP_DIR:-/opt/r2-drive}"
DATA_DIR="${R2_DRIVE_DATA_DIR:-$APP_DIR/data}"
SERVICE_NAME="${R2_DRIVE_SERVICE_NAME:-r2-drive}"
APP_HOST="${R2_DRIVE_HOST:-127.0.0.1}"
APP_PORT="${R2_DRIVE_PORT:-8090}"
SITE_NAME="${R2_DRIVE_SITE_NAME:-dx-wp}"
CADDYFILE_PATH="${R2_DRIVE_CADDYFILE:-/etc/caddy/Caddyfile}"
CADDY_SITE_DIR="${R2_DRIVE_CADDY_SITE_DIR:-/etc/caddy/sites-enabled}"
SYSTEMD_DIR="${R2_DRIVE_SYSTEMD_DIR:-/etc/systemd/system}"
SKIP_CADDY="${R2_DRIVE_SKIP_CADDY:-0}"
DRY_RUN="${R2_DRIVE_INSTALL_DRY_RUN:-0}"
ASSUME_YES="${R2_DRIVE_ASSUME_YES:-0}"
DOMAIN="${R2_DRIVE_DOMAIN:-}"
REQUESTED_VERSION="${1:-${R2_DRIVE_VERSION:-}}"
VERSION=""
TARGET_COMMIT=""

log() {
    printf '[INFO] %s\n' "$*"
}

warn() {
    printf '[WARN] %s\n' "$*" >&2
}

fail() {
    printf '[ERROR] %s\n' "$*" >&2
    exit 1
}

run() {
    if [ "$DRY_RUN" = "1" ]; then
        printf '[DRY-RUN] %q' "$1"
        shift
        for arg in "$@"; do
            printf ' %q' "$arg"
        done
        printf '\n'
        return 0
    fi
    "$@"
}

need_root() {
    if [ "$DRY_RUN" = "1" ]; then
        return
    fi
    if [ "$(id -u)" -ne 0 ]; then
        fail "请使用 root 用户执行安装脚本"
    fi
}

check_debian() {
    if [ ! -r /etc/os-release ]; then
        fail "无法识别系统版本，仅支持 Debian 11+"
    fi
    # shellcheck disable=SC1091
    . /etc/os-release
    if [ "${ID:-}" != "debian" ]; then
        fail "当前系统为 ${PRETTY_NAME:-unknown}，仅支持 Debian 11+"
    fi
    major="${VERSION_ID%%.*}"
    if ! [[ "$major" =~ ^[0-9]+$ ]] || [ "$major" -lt 11 ]; then
        fail "当前 Debian 版本为 ${VERSION_ID:-unknown}，仅支持 Debian 11+"
    fi
    log "系统检查通过：${PRETTY_NAME:-Debian}"
}

prompt_domain() {
    if [ "$SKIP_CADDY" = "1" ] && [ -z "$DOMAIN" ]; then
        return
    fi
    if [ -n "$DOMAIN" ]; then
        return
    fi
    if [ -r /dev/tty ]; then
        printf '请输入网盘域名，例如 drive.example.com: ' > /dev/tty
        read -r DOMAIN < /dev/tty
    else
        printf '请输入网盘域名，例如 drive.example.com: '
        read -r DOMAIN
    fi
    DOMAIN="$(printf '%s' "$DOMAIN" | tr -d '[:space:]')"
    if [ -z "$DOMAIN" ]; then
        fail "域名不能为空"
    fi
    if ! [[ "$DOMAIN" =~ ^[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$ ]]; then
        fail "域名格式不正确：$DOMAIN"
    fi
}

check_port_conflicts() {
    if [ "$DRY_RUN" = "1" ] || ! command -v ss >/dev/null 2>&1; then
        return
    fi
    local app_listeners
    app_listeners="$(ss -ltnp 2>/dev/null | awk -v p=":$APP_PORT" '$4 ~ p"$" {print}' || true)"
    if [ -n "$app_listeners" ] && ! printf '%s\n' "$app_listeners" | grep -q 'python'; then
        fail "端口 $APP_PORT 已被其他进程占用。为避免影响现有服务，请设置 R2_DRIVE_PORT=<空闲端口> 后重试：$app_listeners"
    fi
    if [ "$SKIP_CADDY" != "1" ]; then
        local web_listeners
        web_listeners="$(ss -ltnp 2>/dev/null | awk '$4 ~ /:80$/ || $4 ~ /:443$/ {print}' || true)"
        if [ -n "$web_listeners" ] && printf '%s\n' "$web_listeners" | grep -vq 'caddy'; then
            fail "80 或 443 端口已被非 Caddy 进程占用。本脚本不会强制停止现有 Web/代理服务；请先复用现有反向代理并传入 R2_DRIVE_SKIP_CADDY=1 重试：$web_listeners"
        fi
    fi
}

install_caddy_repo_if_needed() {
    if command -v caddy >/dev/null 2>&1 || apt-cache show caddy >/dev/null 2>&1; then
        return
    fi
    log "当前 APT 源未找到 caddy，添加 Caddy 官方 Debian 源"
    run apt-get install -y debian-keyring debian-archive-keyring apt-transport-https curl gpg
    run install -d -m 0755 /usr/share/keyrings
    if [ "$DRY_RUN" = "1" ]; then
        log "跳过 Caddy GPG key 下载写入（dry-run）"
        return
    fi
    curl -fsSL https://dl.cloudsmith.io/public/caddy/stable/gpg.key \
        | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
    curl -fsSL https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt \
        > /etc/apt/sources.list.d/caddy-stable.list
    apt-get update
}

install_dependencies() {
    log "安装基础依赖：git python3 python3-venv curl ca-certificates"
    run apt-get update
    run apt-get install -y git python3 python3-venv curl ca-certificates
    if [ "$SKIP_CADDY" != "1" ]; then
        if ! command -v caddy >/dev/null 2>&1; then
            install_caddy_repo_if_needed
            run apt-get install -y caddy
        else
            log "检测到已安装 Caddy，跳过重复安装"
        fi
    else
        log "已设置 R2_DRIVE_SKIP_CADDY=1，跳过 Caddy 安装与配置"
    fi
}

confirm_update_existing_repo() {
    if [ ! -d "$APP_DIR" ]; then
        return
    fi
    if [ ! -d "$APP_DIR/.git" ]; then
        fail "$APP_DIR 已存在但不是 Git 仓库。为避免覆盖数据，请手动处理后重试。"
    fi
    if ! git -C "$APP_DIR" diff --quiet || ! git -C "$APP_DIR" diff --cached --quiet; then
        fail "$APP_DIR 存在已修改的 tracked 文件。为避免覆盖人工修改，请先清理或备份后重试。"
    fi
    local untracked
    untracked="$(git -C "$APP_DIR" status --porcelain --untracked-files=all)"
    if [ -n "$untracked" ]; then
        warn "$APP_DIR 存在未跟踪文件；checkout 不会删除它们，将原样保留："
        printf '%s\n' "$untracked"
    fi
}

fetch_source() {
    log "准备源码目录：$APP_DIR"
    if [ -d "$APP_DIR" ]; then
        confirm_update_existing_repo
        run git -C "$APP_DIR" fetch --tags origin
    else
        run mkdir -p "$(dirname "$APP_DIR")"
        run git clone "$REPO_URL" "$APP_DIR"
        run git -C "$APP_DIR" fetch --tags origin
    fi
}

validate_version_name() {
    if [ -n "$REQUESTED_VERSION" ] && [[ ! "$REQUESTED_VERSION" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
        fail "版本必须是正式版本 tag（例如 v2.1.0），不接受 RC、alpha、beta 或 dev tag：$REQUESTED_VERSION"
    fi
}

select_version() {
    validate_version_name
    if [ "$DRY_RUN" = "1" ] && [ ! -d "$APP_DIR/.git" ]; then
        if [ -n "$REQUESTED_VERSION" ]; then
            VERSION="$REQUESTED_VERSION"
        else
            VERSION="$(git ls-remote --tags --refs "$REPO_URL" 'refs/tags/v*' 2>/dev/null \
                | awk -F/ '$NF ~ /^v[0-9]+\.[0-9]+\.[0-9]+$/ {print $NF}' \
                | sort -V | tail -n 1 || true)"
            VERSION="${VERSION:-<latest vX.Y.Z tag>}"
        fi
        log "[DRY-RUN] 将从 GitHub vX.Y.Z tag 选择版本：$VERSION"
        return
    fi
    if [ -n "$REQUESTED_VERSION" ]; then
        VERSION="$REQUESTED_VERSION"
    else
        VERSION="$(git -C "$APP_DIR" ls-remote --tags --refs origin 'refs/tags/v*' \
            | awk -F/ '$NF ~ /^v[0-9]+\.[0-9]+\.[0-9]+$/ {print $NF}' \
            | sort -V | tail -n 1)"
        [ -n "$VERSION" ] || fail "远程仓库没有可用的正式版本 tag"
    fi
    git -C "$APP_DIR" show-ref --tags --verify --quiet "refs/tags/$VERSION" \
        || fail "正式版本 tag 不存在：$VERSION。不会回退到 main。"
    [ "$(git -C "$APP_DIR" cat-file -t "$VERSION")" = "tag" ] \
        || fail "版本 tag 必须是 annotated tag：$VERSION"
    TARGET_COMMIT="$(git -C "$APP_DIR" rev-parse "$VERSION^{}")"
    log "选择正式版本：$VERSION ($TARGET_COMMIT)"
}

checkout_version() {
    if [ "$DRY_RUN" = "1" ]; then
        log "[DRY-RUN] 将 checkout 正式 tag：$VERSION"
        return
    fi
    git -C "$APP_DIR" checkout --detach "$VERSION"
    [ "$(git -C "$APP_DIR" rev-parse HEAD)" = "$TARGET_COMMIT" ] \
        || fail "checkout 后 commit 校验失败"
    git -C "$APP_DIR" describe --tags --always
}

check_python() {
    log "检查 Python 应用与运维工具"
    run python3 -m venv "$APP_DIR/.venv"
    run "$APP_DIR/.venv/bin/python" -m pip install --upgrade pip
    if [ -s "$APP_DIR/requirements.txt" ]; then
        run "$APP_DIR/.venv/bin/python" -m pip install -r "$APP_DIR/requirements.txt"
    else
        log "requirements.txt 为空，跳过 pip 依赖安装"
    fi
    run "$APP_DIR/.venv/bin/python" -m py_compile "$APP_DIR/app.py"
    if [ -f "$APP_DIR/tools/dxwp_audit.py" ]; then
        run "$APP_DIR/.venv/bin/python" -m py_compile "$APP_DIR/tools/dxwp_audit.py"
    fi
    if [ -f "$APP_DIR/tools/dxwp_backup.py" ]; then
        run "$APP_DIR/.venv/bin/python" -m py_compile "$APP_DIR/tools/dxwp_backup.py"
    fi
    if [ -d "$APP_DIR/dxwp" ]; then
        for mod in "$APP_DIR"/dxwp/*.py; do
            [ -f "$mod" ] && run "$APP_DIR/.venv/bin/python" -m py_compile "$mod"
        done
    fi
    if [ -f "$APP_DIR/client/dxwp.py" ]; then
        run "$APP_DIR/.venv/bin/python" -m py_compile "$APP_DIR/client/dxwp.py"
    fi
}

render_service_file() {
    local dst="$1"
    cat > "$dst" <<EOF
[Unit]
Description=dx-wp Personal Cloud Drive (R2 Drive)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=r2-drive
Group=r2-drive
WorkingDirectory=$APP_DIR
Environment=R2_DRIVE_DATA=$DATA_DIR
Environment=R2_DRIVE_HOST=$APP_HOST
Environment=R2_DRIVE_PORT=$APP_PORT
Environment=R2_DRIVE_SITE_NAME=$SITE_NAME
ExecStart=$APP_DIR/.venv/bin/python $APP_DIR/app.py
Restart=always
RestartSec=2
UMask=0077
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=$DATA_DIR
MemoryHigh=384M
MemoryMax=512M
TasksMax=64
IOWeight=50

[Install]
WantedBy=multi-user.target
EOF
    chmod 0644 "$dst"
}

verify_service() {
    log "校验渲染后的 systemd 服务配置"
    if [ "$DRY_RUN" = "1" ]; then
        log "[DRY-RUN] 将渲染临时 $SERVICE_NAME.service (APP_DIR=$APP_DIR) 并执行 systemd-analyze verify"
        return
    fi
    local tmp_dir
    tmp_dir="$(mktemp -d /tmp/r2-drive-verify.XXXXXX)"
    local rendered="$tmp_dir/$SERVICE_NAME.service"
    render_service_file "$rendered"
    local rc=0
    systemd-analyze verify "$rendered" || rc=$?
    rm -rf "$tmp_dir"
    return "$rc"
}

write_caddyfile() {
    if [ "$SKIP_CADDY" = "1" ]; then
        return
    fi
    local site_path="$CADDY_SITE_DIR/$SERVICE_NAME.caddy"
    local import_line="import $CADDY_SITE_DIR/*"
    log "生成独立 Caddy 站点配置：$site_path"
    run mkdir -p "$(dirname "$CADDYFILE_PATH")"
    run mkdir -p "$CADDY_SITE_DIR"
    if [ "$DRY_RUN" = "1" ]; then
        log "仅在缺少时向 $CADDYFILE_PATH 追加：$import_line"
        cat <<EOF
[DRY-RUN] 将写入 $site_path:
$DOMAIN {
    encode zstd gzip
    reverse_proxy $APP_HOST:$APP_PORT
}
EOF
        return
    fi
    if [ ! -e "$CADDYFILE_PATH" ]; then
        install -m 0644 /dev/null "$CADDYFILE_PATH"
    fi
    if ! grep -Fqx "$import_line" "$CADDYFILE_PATH"; then
        cp "$CADDYFILE_PATH" "$CADDYFILE_PATH.bak-$(date +%Y%m%d%H%M%S)"
        printf '\n%s\n' "$import_line" >> "$CADDYFILE_PATH"
    fi
    if [ -e "$site_path" ]; then
        cp "$site_path" "$site_path.bak-$(date +%Y%m%d%H%M%S)"
    fi
    cat > "$site_path" <<EOF
$DOMAIN {
    encode zstd gzip
    reverse_proxy $APP_HOST:$APP_PORT
}
EOF
    chmod 0644 "$CADDYFILE_PATH" "$site_path"
}

install_systemd_service() {
    log "安装 systemd 服务：$SERVICE_NAME"
    run mkdir -p "$SYSTEMD_DIR"
    service_path="$SYSTEMD_DIR/$SERVICE_NAME.service"
    if [ "$DRY_RUN" = "1" ]; then
        if [ -e "$service_path" ]; then
            log "将备份已有 systemd 服务：$service_path.bak-YYYYmmddHHMMSS"
        fi
        log "将写入 $service_path (APP_DIR=$APP_DIR DATA_DIR=$DATA_DIR HOST=$APP_HOST:$APP_PORT SITE_NAME=$SITE_NAME)"
    else
        if [ -e "$service_path" ]; then
            cp "$service_path" "$service_path.bak-$(date +%Y%m%d%H%M%S)"
        fi
        render_service_file "$service_path"
    fi
    run systemctl daemon-reload
    run systemctl enable "$SERVICE_NAME"
    run systemctl restart "$SERVICE_NAME"
}

init_data_dir() {
    log "初始化数据目录：$DATA_DIR"
    if [ "$DRY_RUN" != "1" ] && ! getent passwd r2-drive >/dev/null; then
        useradd --system --home-dir "$APP_DIR" --shell /usr/sbin/nologin r2-drive
    fi
    run mkdir -p "$DATA_DIR"
    run chown -R r2-drive:r2-drive "$DATA_DIR"
    run chmod 750 "$DATA_DIR"
}

server_public_ips() {
    {
        hostname -I 2>/dev/null | tr ' ' '\n'
        curl -4 -fsSL --max-time 5 https://api.ipify.org 2>/dev/null || true
    } | awk 'NF && !seen[$0]++'
}

domain_ips() {
    getent ahostsv4 "$DOMAIN" 2>/dev/null | awk '{print $1}' | awk '!seen[$0]++'
}

check_dns() {
    if [ "$SKIP_CADDY" = "1" ] || [ -z "$DOMAIN" ]; then
        return
    fi
    log "检查 DNS 解析"
    mapfile -t resolved < <(domain_ips)
    mapfile -t local_ips < <(server_public_ips)
    if [ "${#resolved[@]}" -eq 0 ]; then
        warn "域名暂未解析到 IPv4 地址：$DOMAIN"
        return
    fi
    printf '域名解析结果：%s\n' "${resolved[*]}"
    printf '服务器检测到的 IP：%s\n' "${local_ips[*]:-unknown}"
    for rip in "${resolved[@]}"; do
        for lip in "${local_ips[@]}"; do
            if [ "$rip" = "$lip" ]; then
                log "DNS 已解析到当前服务器：$rip"
                return
            fi
        done
    done
    warn "DNS 解析结果未匹配当前服务器 IP，Caddy 可能无法签发 HTTPS 证书。"
}

reload_caddy() {
    if [ "$SKIP_CADDY" = "1" ]; then
        return
    fi
    log "验证并加载 Caddy"
    run caddy validate --config "$CADDYFILE_PATH"
    if [ "$DRY_RUN" = "1" ]; then
        log "[DRY-RUN] 将平滑 reload（已运行）或 enable --now（未运行）caddy"
        return
    fi
    if systemctl is-active --quiet caddy; then
        systemctl reload caddy
    else
        systemctl enable --now caddy
    fi
}

print_certificate_status() {
    if [ "$DRY_RUN" = "1" ] || [ "$SKIP_CADDY" = "1" ] || [ -z "$DOMAIN" ]; then
        log "跳过证书检查"
        return
    fi
    log "检查 HTTPS 证书"
    for _ in $(seq 1 20); do
        cert_info="$(echo | openssl s_client -connect "$DOMAIN:443" -servername "$DOMAIN" 2>/dev/null | openssl x509 -noout -subject -issuer -ext subjectAltName 2>/dev/null || true)"
        if printf '%s\n' "$cert_info" | grep -Fq "DNS:$DOMAIN"; then
            printf '%s\n' "$cert_info"
            return
        fi
        sleep 3
    done
    warn "暂未确认到包含 $DOMAIN 的证书，请检查 DNS、80/443 防火墙和 Caddy 日志。"
}

print_summary() {
    local commit="${TARGET_COMMIT:-未在 dry-run 中解析}"
    local service_state="not started (dry-run)"
    if [ "$DRY_RUN" != "1" ]; then
        service_state="$(systemctl is-active "$SERVICE_NAME" 2>/dev/null || true)"
    fi
    cat <<EOF
================================

dx-wp (R2 Drive) installed successfully

Version:
$VERSION

Commit:
$commit

App path:
$APP_DIR

Data path:
$DATA_DIR

Listen:
$APP_HOST:$APP_PORT

Domain:
${DOMAIN:+https://$DOMAIN}

Service:
$service_state

Tools:
$APP_DIR/tools/dxwp_audit.py
$APP_DIR/tools/dxwp_backup.py

================================
EOF
}

main() {
    need_root
    check_debian
    prompt_domain
    check_port_conflicts
    install_dependencies
    fetch_source
    select_version
    checkout_version
    init_data_dir
    check_python
    write_caddyfile
    verify_service
    install_systemd_service
    check_dns
    reload_caddy
    print_certificate_status
    print_summary
}

main "$@"
