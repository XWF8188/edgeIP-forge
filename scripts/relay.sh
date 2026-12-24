#!/bin/sh
# edgeIP-forge / relay.sh
#
# 在任何 Debian / Ubuntu / Alpine VPS 或 NAT 小鸡（amd64 / arm64）上用 realm
# 做端口转发，两种模式可同时存在、互不覆盖：
#   relay   中转：本机监听端口 -> 现有节点服务器（TCP / UDP / 双开）
#   reverse 反代：本机监听端口（默认 443）-> Cloudflare 边缘 IP:443，
#           手机连你的入口机，流量再进 Cloudflare 隧道到落地 VPS。
#           和网上公开反代 IP 效果相同，区别是机器是自己的。
#
# 参数全部经环境变量传入（见 usage）。需要 root。
# NAT 小鸡注意：监听端口必须用商家映射给你的端口，443 多半用不了。
#
# realm 来源：GitHub 官方仓库 zhboner/realm 的 release 资产，默认固定 v2.6.2；
# REALM_VERSION=latest 改走最新版。未做哈希校验（无可信渠道取得官方校验和），
# 只校验下载非空、二进制非空可执行；下载走 HTTPS 且只认 github.com 官方仓库。

set -eu

EF_VERSION=0.1.0
ACTION=${ACTION:-install}
# 新参数 EF_* 优先，旧参数名兼容
EF_MODE=${EF_MODE:-relay}
EF_LISTEN=${EF_LISTEN:-${LISTEN_PORT:-}}
EF_TARGET=${EF_TARGET:-${TARGET_HOST:-}}
EF_TARGET_PORT=${EF_TARGET_PORT:-${TARGET_PORT:-}}
EF_PROTOCOL=${EF_PROTOCOL:-${MODE:-both}}
REALM_VERSION=${REALM_VERSION:-v2.6.2}

BIN=/usr/local/bin/edgeIP-forge-relay
SHORTCODE=/usr/local/bin/edgeIP-forge
CONF_DIR=/etc/edgeIP-forge
# 旧版（改名前 edge-forge）路径：查看/卸载时一并检测，旧装的也能卸干净
OLD_BIN=/usr/local/bin/edge-forge-relay
OLD_SHORTCODE=/usr/local/bin/edge-forge
OLD_CONF_DIR=/etc/edge-forge

usage() {
    cat <<EOF
edgeIP-forge relay $EF_VERSION
用法（参数经环境变量传入，需要 root）：

  安装 / 更新中转（转发到现有节点）：
    EF_MODE=relay EF_LISTEN=20000 EF_TARGET=203.0.113.10 EF_TARGET_PORT=443 \
      EF_PROTOCOL=both sh relay.sh

  安装 / 更新自建 CF 反代（转发到 Cloudflare 边缘）：
    EF_MODE=reverse EF_LISTEN=443 EF_TARGET=104.16.0.1 EF_TARGET_PORT=443 \
      sh relay.sh

  查看部署信息：  ACTION=info sh relay.sh   （或直接运行 edgeIP-forge）
  卸载全部：      ACTION=uninstall sh relay.sh   （或 edgeIP-forge uninstall）

参数说明：
  ACTION         install（默认）/ uninstall / info / version
  EF_MODE        relay（中转，默认）/ reverse（CF 反代）
  EF_LISTEN      本机监听端口，1-65535，安装必填；反代默认建议 443，
                 NAT 小鸡必须填商家映射端口
  EF_TARGET      目标地址：中转填现有节点 IP/域名；
                 反代填模块一测出的 CF 优选 IP（或域名）
  EF_TARGET_PORT 目标端口：中转填节点端口；反代默认 443
  EF_PROTOCOL    tcp / udp / both，默认 both；反代固定 tcp
  REALM_VERSION  realm 版本 tag，默认 v2.6.2；填 latest 用最新版
  旧参数名 LISTEN_PORT / TARGET_HOST / TARGET_PORT / MODE 仍兼容。
EOF
}

die() { echo "错误：$*" >&2; exit 1; }

require_root() {
    [ "$(id -u)" = "0" ] || die "需要 root 权限运行，请用 root 登录或加 sudo。"
}

valid_port() {
    case $1 in ''|*[!0-9]*) return 1 ;; esac
    [ "$1" -ge 1 ] && [ "$1" -le 65535 ]
}

detect_init() {
    if [ -d /run/systemd/system ] && command -v systemctl >/dev/null 2>&1; then
        echo systemd
    elif command -v rc-service >/dev/null 2>&1 && command -v rc-update >/dev/null 2>&1; then
        echo openrc
    elif command -v systemctl >/dev/null 2>&1; then
        echo systemd
    else
        die "无法判断 init 系统（既没有 systemd 也没有 OpenRC），本脚本只支持 Debian/Ubuntu/Alpine。"
    fi
}

# 按模式设置路径变量：svc_name conf_toml conf_env unit_file init_file log_file
# 以及旧版对应的 old_svc_name old_conf_toml old_conf_env old_unit_file old_init_file
set_paths() {
    svc_name="edgeIP-forge-$1"
    conf_toml="$CONF_DIR/$1.toml"
    conf_env="$CONF_DIR/$1.env"
    unit_file="/etc/systemd/system/$svc_name.service"
    init_file="/etc/init.d/$svc_name"
    log_file="/var/log/$svc_name.log"
    old_svc_name="edge-forge-$1"
    old_conf_toml="$OLD_CONF_DIR/$1.toml"
    old_conf_env="$OLD_CONF_DIR/$1.env"
    old_unit_file="/etc/systemd/system/$old_svc_name.service"
    old_init_file="/etc/init.d/$old_svc_name"
}

status_of_svc() {  # $1=服务名 $2=unit 文件 $3=init 文件；无服务文件返回 1
    if [ -f "$2" ] && command -v systemctl >/dev/null 2>&1; then
        systemctl is-active "$1" 2>/dev/null || echo "未运行（systemd）"
    elif [ -f "$3" ] && command -v rc-service >/dev/null 2>&1; then
        if rc-service "$1" status >/dev/null 2>&1; then
            echo "运行中（OpenRC）"
        else
            echo "未运行（OpenRC）"
        fi
    else
        return 1
    fi
}

service_status() {  # $1=模式名（新服务优先，没有再看旧版服务）
    set_paths "$1"
    status_of_svc "$svc_name" "$unit_file" "$init_file" \
        || status_of_svc "$old_svc_name" "$old_unit_file" "$old_init_file" \
        || echo "未安装"
}

show_one() {  # $1=模式名 $2=标题
    set_paths "$1"
    if [ ! -f "$conf_env" ] && [ -f "$old_conf_env" ]; then
        # 旧版安装：读旧目录配置
        conf_env=$old_conf_env
        conf_toml=$old_conf_toml
    fi
    if [ ! -f "$conf_env" ]; then
        echo "$2：未安装"
        return 0
    fi
    EF_LISTEN= EF_TARGET= EF_TARGET_PORT= EF_PROTOCOL=
    # env 文件由本脚本生成，内容为简单 KEY=value
    # shellcheck disable=SC1090
    . "$conf_env"
    echo "$2："
    echo "  监听端口：${EF_LISTEN:-?}"
    echo "  转发目标：${EF_TARGET:-?}:${EF_TARGET_PORT:-?}"
    echo "  转发协议：${EF_PROTOCOL:-?}"
    echo "  服务状态：$(service_status "$1")"
    echo "  配置文件：$conf_toml"
}

do_info() {
    echo "edgeIP-forge 部署信息（relay $EF_VERSION）"
    show_one relay "中转（relay）"
    show_one reverse "自建 CF 反代（reverse）"
    echo "  卸载命令：edgeIP-forge uninstall（删全部本项目文件/服务）"
}

remove_one_service() {  # $1=服务名 $2=unit 文件 $3=init 文件
    if [ -f "$2" ]; then
        command -v systemctl >/dev/null 2>&1 && \
            systemctl disable --now "$1" >/dev/null 2>&1 || true
        rm -f "$2"
        command -v systemctl >/dev/null 2>&1 && \
            systemctl daemon-reload >/dev/null 2>&1 || true
    fi
    if [ -f "$3" ]; then
        command -v rc-service >/dev/null 2>&1 && \
            rc-service "$1" stop >/dev/null 2>&1 || true
        command -v rc-update >/dev/null 2>&1 && \
            rc-update del "$1" default >/dev/null 2>&1 || true
        rm -f "$3"
    fi
}

remove_service() {  # $1=模式名（新旧服务都清）
    set_paths "$1"
    remove_one_service "$svc_name" "$unit_file" "$init_file"
    remove_one_service "$old_svc_name" "$old_unit_file" "$old_init_file"
}

do_uninstall() {
    require_root
    remove_service relay
    remove_service reverse
    rm -rf "$CONF_DIR" "$OLD_CONF_DIR"
    rm -f "$BIN" "$SHORTCODE" "$OLD_BIN" "$OLD_SHORTCODE"
    echo "已卸载 edgeIP-forge 全部部署（中转+反代服务、$CONF_DIR、$OLD_CONF_DIR、$BIN、$SHORTCODE 及旧版文件已删除，其它文件未动）。"
}

# 短码命令自包含：info 显示两种部署，uninstall 删全部
write_shortcode() {
    cat > "$SHORTCODE" <<'SHORTCODE_EOF'
#!/bin/sh
# edgeIP-forge 短码命令
#   edgeIP-forge            查看中转 / 反代部署信息
#   edgeIP-forge uninstall  卸载全部（只删本项目文件/服务）
set -eu
EF_VERSION=0.1.0
BIN=/usr/local/bin/edgeIP-forge-relay
SHORTCODE=/usr/local/bin/edgeIP-forge
CONF_DIR=/etc/edgeIP-forge
# 旧版（改名前 edge-forge）路径：查看/卸载时一并检测
OLD_BIN=/usr/local/bin/edge-forge-relay
OLD_SHORTCODE=/usr/local/bin/edge-forge
OLD_CONF_DIR=/etc/edge-forge

status_of_svc() {
    if [ -f "/etc/systemd/system/$1.service" ] && command -v systemctl >/dev/null 2>&1; then
        systemctl is-active "$1" 2>/dev/null || echo "未运行（systemd）"
    elif [ -f "/etc/init.d/$1" ] && command -v rc-service >/dev/null 2>&1; then
        if rc-service "$1" status >/dev/null 2>&1; then echo "运行中（OpenRC）";
        else echo "未运行（OpenRC）"; fi
    else
        return 1
    fi
}
status_of() {
    status_of_svc "edgeIP-forge-$1" \
        || status_of_svc "edge-forge-$1" \
        || echo "未安装"
}
show_one() {
    env_file="$CONF_DIR/$1.env"
    conf_dir=$CONF_DIR
    if [ ! -f "$env_file" ] && [ -f "$OLD_CONF_DIR/$1.env" ]; then
        env_file="$OLD_CONF_DIR/$1.env"
        conf_dir=$OLD_CONF_DIR
    fi
    if [ ! -f "$env_file" ]; then echo "$2：未安装"; return 0; fi
    EF_LISTEN= EF_TARGET= EF_TARGET_PORT= EF_PROTOCOL=
    # shellcheck disable=SC1090
    . "$env_file"
    echo "$2："
    echo "  监听端口：${EF_LISTEN:-?}"
    echo "  转发目标：${EF_TARGET:-?}:${EF_TARGET_PORT:-?}"
    echo "  转发协议：${EF_PROTOCOL:-?}"
    echo "  服务状态：$(status_of "$1")"
    echo "  配置文件：$conf_dir/$1.toml"
}
remove_one_service() {
    if [ -f "/etc/systemd/system/$1.service" ]; then
        command -v systemctl >/dev/null 2>&1 && \
            systemctl disable --now "$1" >/dev/null 2>&1 || true
        rm -f "/etc/systemd/system/$1.service"
        command -v systemctl >/dev/null 2>&1 && \
            systemctl daemon-reload >/dev/null 2>&1 || true
    fi
    if [ -f "/etc/init.d/$1" ]; then
        command -v rc-service >/dev/null 2>&1 && \
            rc-service "$1" stop >/dev/null 2>&1 || true
        command -v rc-update >/dev/null 2>&1 && \
            rc-update del "$1" default >/dev/null 2>&1 || true
        rm -f "/etc/init.d/$1"
    fi
}
remove_service() {
    remove_one_service "edgeIP-forge-$1"
    remove_one_service "edge-forge-$1"
}

case ${1:-info} in
    info)
        echo "edgeIP-forge 部署信息（relay $EF_VERSION）"
        show_one relay "中转（relay）"
        show_one reverse "自建 CF 反代（reverse）"
        echo "  卸载命令：edgeIP-forge uninstall（删全部本项目文件/服务）"
        ;;
    version|--version)
        echo "edgeIP-forge relay $EF_VERSION"
        ;;
    uninstall)
        [ "$(id -u)" = "0" ] || { echo "错误：卸载需要 root 权限。" >&2; exit 1; }
        remove_service relay
        remove_service reverse
        rm -rf "$CONF_DIR" "$OLD_CONF_DIR"
        rm -f "$BIN" "$OLD_BIN" "$OLD_SHORTCODE"
        echo "已卸载 edgeIP-forge 全部部署（中转+反代服务、$CONF_DIR、$OLD_CONF_DIR、$BIN、$SHORTCODE 及旧版文件已删除，其它文件未动）。"
        exec rm -f "$SHORTCODE"
        ;;
    *)
        echo "用法：edgeIP-forge（查看信息） / edgeIP-forge uninstall（卸载全部） / edgeIP-forge version" >&2
        exit 1
        ;;
esac
SHORTCODE_EOF
    chmod 0755 "$SHORTCODE"
}

do_install() {
    require_root
    case $EF_MODE in
        relay|reverse) ;;
        *) die "EF_MODE 不合法：$EF_MODE（只能是 relay / reverse）" ;;
    esac
    if [ "$EF_MODE" = "reverse" ]; then
        EF_LISTEN=${EF_LISTEN:-443}
        EF_TARGET_PORT=${EF_TARGET_PORT:-443}
        EF_PROTOCOL=tcp
    fi
    if [ -z "$EF_LISTEN" ] || [ -z "$EF_TARGET" ] || [ -z "$EF_TARGET_PORT" ]; then
        echo "错误：安装需要 EF_LISTEN、EF_TARGET、EF_TARGET_PORT 三个参数。" >&2
        usage >&2
        exit 1
    fi
    valid_port "$EF_LISTEN" || die "EF_LISTEN 不合法：$EF_LISTEN（应为 1-65535 的数字）"
    valid_port "$EF_TARGET_PORT" || die "EF_TARGET_PORT 不合法：$EF_TARGET_PORT（应为 1-65535 的数字）"
    case $EF_TARGET in
        *[[:space:]]*|*\"*|*\'*|*/*|*\;*|*\&*|*\|*|*\$*|*\`*)
            die "EF_TARGET 不合法：$EF_TARGET（只填 IP 或域名，不要带协议、路径或空格）" ;;
    esac
    case $EF_PROTOCOL in
        tcp)  no_tcp=false; use_udp=false ;;
        udp)  no_tcp=true;  use_udp=true ;;
        both) no_tcp=false; use_udp=true ;;
        *) die "EF_PROTOCOL 不合法：$EF_PROTOCOL（只能是 tcp / udp / both）" ;;
    esac
    # 与另一模式监听端口冲突时提前报错，避免装完起不来（新旧目录都看）
    other=relay; [ "$EF_MODE" = "relay" ] && other=reverse
    for other_env in "$CONF_DIR/$other.env" "$OLD_CONF_DIR/$other.env"; do
        if [ -f "$other_env" ]; then
            other_listen=$(sed -n 's/^EF_LISTEN=//p' "$other_env" | head -n 1)
            if [ "$other_listen" = "$EF_LISTEN" ]; then
                die "监听端口 $EF_LISTEN 已被 $other 模式占用，换一个端口。"
            fi
        fi
    done
    # 旧版同模式服务先停掉删掉，避免新旧抢同一监听端口
    set_paths "$EF_MODE"
    remove_one_service "$old_svc_name" "$old_unit_file" "$old_init_file"
    rm -f "$OLD_CONF_DIR/$EF_MODE.toml" "$OLD_CONF_DIR/$EF_MODE.env"

    remote_host=$EF_TARGET
    case $EF_TARGET in
        \[*\]) : ;;
        *:* ) remote_host="[$EF_TARGET]" ;;
    esac

    arch=$(uname -m)
    case $arch in
        x86_64|amd64)   asset=realm-x86_64-unknown-linux-musl.tar.gz ;;
        aarch64|arm64)  asset=realm-aarch64-unknown-linux-musl.tar.gz ;;
        *) die "不支持的架构：$arch（只支持 amd64 / arm64）" ;;
    esac
    if [ "$REALM_VERSION" = "latest" ]; then
        url="https://github.com/zhboner/realm/releases/latest/download/$asset"
    else
        url="https://github.com/zhboner/realm/releases/download/$REALM_VERSION/$asset"
    fi
    init_system=$(detect_init)

    tmpdir=$(mktemp -d)
    # shellcheck disable=SC2064
    trap "rm -rf '$tmpdir'" EXIT INT TERM
    echo "正在下载 realm（$REALM_VERSION，$asset）..."
    if command -v curl >/dev/null 2>&1; then
        curl -fL --retry 3 -o "$tmpdir/$asset" "$url" \
            || die "下载失败：$url（检查网络，或换 REALM_VERSION=latest 再试）"
    elif command -v wget >/dev/null 2>&1; then
        wget -O "$tmpdir/$asset" "$url" \
            || die "下载失败：$url（检查网络，或换 REALM_VERSION=latest 再试）"
    else
        die "找不到 curl 或 wget，请先安装其一（Debian/Ubuntu: apt install curl；Alpine: apk add curl）。"
    fi
    [ -s "$tmpdir/$asset" ] || die "下载到的文件为空：$url"
    command -v tar >/dev/null 2>&1 || die "找不到 tar，请先安装 tar。"
    tar -xzf "$tmpdir/$asset" -C "$tmpdir" \
        || die "解压失败：$asset（文件可能损坏或不是预期的压缩包）"
    if [ -f "$tmpdir/realm" ]; then
        realm_bin=$tmpdir/realm
    else
        realm_bin=$(find "$tmpdir" -type f -name realm | head -n 1)
    fi
    [ -n "$realm_bin" ] && [ -s "$realm_bin" ] \
        || die "压缩包里没找到 realm 二进制，或文件为空。"
    chmod 0755 "$realm_bin"
    [ -x "$realm_bin" ] || die "realm 二进制不可执行。"

    set_paths "$EF_MODE"
    mkdir -p "$CONF_DIR"
    cat > "$conf_toml" <<EOF
# edgeIP-forge $EF_MODE 配置（由 relay.sh 生成，勿手改；改参数请重跑安装）
[log]
level = "warn"

[network]
no_tcp = $no_tcp
use_udp = $use_udp

[[endpoints]]
listen = "0.0.0.0:$EF_LISTEN"
remote = "$remote_host:$EF_TARGET_PORT"
EOF
    cat > "$conf_env" <<EOF
EF_MODE=$EF_MODE
EF_LISTEN=$EF_LISTEN
EF_TARGET=$EF_TARGET
EF_TARGET_PORT=$EF_TARGET_PORT
EF_PROTOCOL=$EF_PROTOCOL
EOF
    chmod 0644 "$conf_toml" "$conf_env"

    cp "$realm_bin" "$BIN.tmp"
    chmod 0755 "$BIN.tmp"
    mv "$BIN.tmp" "$BIN"

    if [ "$init_system" = "systemd" ]; then
        cat > "$unit_file" <<EOF
[Unit]
Description=edgeIP-forge $EF_MODE (realm)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
ExecStart=$BIN -c $conf_toml
Restart=on-failure
RestartSec=5s
LimitNOFILE=1048576

[Install]
WantedBy=multi-user.target
EOF
        systemctl daemon-reload
        systemctl enable "$svc_name" >/dev/null
        systemctl restart "$svc_name" \
            || die "服务启动失败，请看日志：journalctl -u $svc_name -n 50"
    else
        cat > "$init_file" <<EOF
#!/sbin/openrc-run
# edgeIP-forge $EF_MODE (realm)
name="$svc_name"
description="edgeIP-forge $EF_MODE (realm)"
command="$BIN"
command_args="-c $conf_toml"
command_background="yes"
pidfile="/run/$svc_name.pid"
output_log="$log_file"
error_log="$log_file"

depend() {
    need net
    after firewall
}
EOF
        chmod 0755 "$init_file"
        rc-update add "$svc_name" default >/dev/null
        rc-service "$svc_name" restart \
            || die "服务启动失败，请看日志：$log_file"
    fi

    write_shortcode
    rm -f "$OLD_SHORTCODE"
    trap - EXIT INT TERM
    rm -rf "$tmpdir"

    echo ""
    if [ "$EF_MODE" = "reverse" ]; then
        echo "安装成功：edgeIP-forge 自建 CF 反代已启动（relay $EF_VERSION）"
        echo "  入口地址：本机公网 IP:$EF_LISTEN（监听端口 $EF_LISTEN，TCP）"
        echo "  目标 Cloudflare：$EF_TARGET:$EF_TARGET_PORT"
        echo "  查看信息：edgeIP-forge"
        echo "  卸载命令：edgeIP-forge uninstall"
        echo ""
        echo "Surge 节点行改法（隧道节点 XHTTP / WS）："
        echo "  地址换成这台入口机的公网 IP，端口换成 $EF_LISTEN，"
        echo "  SNI / Host 保持你的隧道域名不变，其余参数全部不变。"
        echo "  链路：手机 -> 本机入口 -> Cloudflare -> 隧道 -> 落地 VPS。"
    else
        echo "安装成功：edgeIP-forge 中转已启动（relay $EF_VERSION）"
        echo "  入口地址：本机公网 IP:$EF_LISTEN（监听端口 $EF_LISTEN，模式：$EF_PROTOCOL）"
        echo "  转发目标：$EF_TARGET:$EF_TARGET_PORT"
        echo "  查看信息：edgeIP-forge"
        echo "  卸载命令：edgeIP-forge uninstall"
        echo ""
        echo "Surge 使用提示："
        echo "  把现有节点的服务器地址改成这台入口机的 IP、端口改成 $EF_LISTEN，"
        echo "  其余参数全部不变，节点就会经这台机器转发。"
        echo "  UDP 类节点（如 Hysteria2 / TUIC / MASQUE）要求 EF_PROTOCOL 含 udp（udp 或 both），"
        echo "  当前为 $EF_PROTOCOL。"
    fi
    echo "  NAT 小鸡提醒：监听端口必须用商家映射给你的端口，"
    echo "  并确认商家面板 / 系统防火墙已放行 $EF_LISTEN（both 时 TCP 和 UDP 都要放行）。"
}

case $ACTION in
    install)   do_install ;;
    uninstall) do_uninstall ;;
    info)      do_info ;;
    version)   echo "edgeIP-forge relay $EF_VERSION" ;;
    *)
        echo "错误：ACTION 不合法：$ACTION（只能是 install / uninstall / info / version）" >&2
        usage >&2
        exit 1
        ;;
esac
