#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cf-best.py — edge-forge 测速脚本（Python 3 标准库，Windows/macOS/Linux 通用）

两个模式：
  1) CF 多地区优选（默认）：扫 Cloudflare 官方 IPv4 段，按实际落点机房（colo）
     分组排名（日本首选，另有韩国/香港/台湾/新加坡/荷兰/德国/美国），输出优选 IP 名单报告。
     原理：优选 IP 必须是 CF 官方 IP；节点地址填 IP，SNI/Host 填你的隧道域名。
  2) DMIT 机房测速（--dmit，想买 DMIT 时选机房用）：测 DMIT 东京/香港/洛杉矶测试 IP 的延迟丢包，帮选机房。

提醒：测速时关掉代理/VPN（否则测的是代理线路）；晚高峰（20:30-23:00）测最准；
电信、联通要分开测两份名单。优选 IP 会随 CF 路由变化失效，建议定期重测。

手机上跑（iPhone 的 a-Shell mini 等终端 App）加 --phone：自动降低并发与抽样量、
减小下载测速体积，防发热和被运营商限速，报告输出也更紧凑。

端口：CF 的 HTTPS 端口有 443/2053/2083/2087/2096/8443 六个，不同端口在运营商处
封锁/限速程度可能不同。默认六个端口全测（电脑版抽样 600×6=3600 个组合，
手机 --phone 自动下调抽样防发热）；只想测部分端口用 --ports 逗号分隔选，
如 --ports 443 只测 443。每个 IP×端口组合分别测，报告排名带 IP:端口。
默认地区八个全开、每地区保留 3 个 IP、运营商标签默认电信，
所以最短命令只需 --domain（手机版再加 --phone）。

版本：--version 查看（edge-forge cf-best x.y.z），报告头也带版本号，
方便确认下载到的是不是最新版（下载失败误跑旧版时先查这个）。

多运营商：一条线路只能测当前运营商。电信 / 联通 / 移动分别在各自网络跑，
每次 CF 优选除 .md 外同步输出同名 .json；再用
--merge 电信.json 联通.json 移动.json 合并归类（同运营商多份取最新）。
"""

import argparse
import concurrent.futures
import datetime
import ipaddress
import json
import os
import platform
import random
import re
import socket
import ssl
import subprocess
import sys
import time
import urllib.request

__version__ = "0.1.8"

# ---------------------------------------------------------------------------
# 基础数据
# ---------------------------------------------------------------------------

# Cloudflare 官方 IPv4 段（内置兜底；启动时尝试从官网更新）
BUILTIN_CF_RANGES = [
    "173.245.48.0/20", "103.21.244.0/22", "103.22.200.0/22", "103.31.4.0/22",
    "141.101.64.0/18", "108.162.192.0/18", "190.93.240.0/20", "188.114.96.0/20",
    "197.234.240.0/22", "198.41.128.0/17", "162.158.0.0/15", "104.16.0.0/13",
    "104.24.0.0/14", "172.64.0.0/13", "131.0.72.0/22",
]
CF_RANGES_URL = "https://www.cloudflare.com/ips-v4"

# 地区定义：顺序即报告顺序，日本置顶。colo 为 CF 机房代码。
REGIONS = [
    ("jp", "日本", ["NRT", "KIX"]),
    ("kr", "韩国", ["ICN"]),
    ("hk", "香港", ["HKG"]),
    ("tw", "台湾", ["TPE"]),
    ("sg", "新加坡", ["SIN"]),
    ("nl", "荷兰", ["AMS"]),
    ("de", "德国", ["FRA"]),
    ("us", "美国", ["LAX", "SJC", "SEA", "ORD", "DFW", "IAD", "ATL", "MIA",
                     "EWR", "SFO", "PDX", "PHX", "DEN", "IAH", "BOS", "CLT"]),
]
REGION_BY_COLO = {colo: key for key, _name, colos in REGIONS for colo in colos}
REGION_NAME = {key: name for key, name, _c in REGIONS}
REGION_NAME["other"] = "其它"

# 多运营商合并顺序与标签归一化：一台机器一条线路只能测当前运营商，
# 三家分别在各自网络跑，再把 JSON 报告合并归类。
ISP_ORDER = ["电信", "联通", "移动", "其它"]
ISP_ALIASES = {
    "telecom": "电信", "china telecom": "电信", "电信": "电信",
    "unicom": "联通", "china unicom": "联通", "联通": "联通",
    "mobile": "移动", "china mobile": "移动", "移动": "移动",
    "other": "其它", "其它": "其它", "其他": "其它",
}

# DMIT 官方公开测试 IP（来源：lg.dmit.sh 及公开评测整理，核实日期 2026-12-24；
# 测试 IP 可能随商家调整变化，测不通不代表机房不好，可去 lg.dmit.sh 查最新）
DMIT_TARGETS = [
    ("东京 TYO Pro", "191.222.210.210", "回程 CN2 GIA 优化"),
    ("香港 HKG Pro", "191.222.216.216", "电信 CN2 GIA / 联通优化 / 移动 CMI"),
    ("洛杉矶 LAX Pro", "179.255.100.100", "三网回程强制 CN2 GIA"),
    ("洛杉矶 LAX EB", "154.17.229.24", "联通 AS9929 + 移动 CMIN2（电信跨网）"),
]

# Cloudflare 支持的 HTTPS 端口（官方公布的六个）。同一 IP 不同端口在运营商处
# 封锁/限速可能不同，所以值得逐个测；节点行端口填测出的那个，SNI 不变。
CF_HTTPS_PORTS = [443, 2053, 2083, 2087, 2096, 8443]

TRACE_FALLBACK_HOST = "www.cloudflare.com"   # 域名 trace 全失败时的降级探测域名


def trace_fallback_note(domain):
    """隧道域名 trace 无结果时的说明。Tunnel 主机名的 /cdn-cgi/trace 本就可能
    不通（请求经隧道进源站），不等于域名填错，降级探测落点是正常路径。"""
    return ("隧道域名 %s 的 /cdn-cgi/trace 未返回落点：CF Tunnel 主机名的该路径"
            "本就可能不通（请求经隧道到源站），不等于域名填错。已降级用 %s "
            "探测落点，这是正常路径；只要节点本身用该域名能连通，名单可正常使用。"
            "若节点本身也连不上，再检查域名拼写、DNS 橙云与隧道绑定。"
            % (domain, TRACE_FALLBACK_HOST))
SPEED_HOST = "speed.cloudflare.com"          # CF 官方测速端点域名


def colo_region(colo):
    """机房代码 -> 地区 key，未知归 other。"""
    return REGION_BY_COLO.get((colo or "").strip().upper(), "other")


def parse_ports(value):
    """解析 --ports：逗号分隔端口，或 all = 六个全测。返回按官方顺序去重的
    端口列表；空/非法/非 CF 端口抛 ValueError。接受字符串或可迭代对象。"""
    if value is None:
        return list(CF_HTTPS_PORTS)
    if isinstance(value, str):
        text = value.strip().lower()
        if text == "all":
            return list(CF_HTTPS_PORTS)
        parts = [x.strip() for x in text.split(",") if x.strip()]
    else:
        parts = [str(x).strip() for x in value if str(x).strip()]
    if not parts:
        raise ValueError("端口不能为空，可选 %s 或 all"
                         % ",".join(str(x) for x in CF_HTTPS_PORTS))
    ports = []
    for part in parts:
        if part.lower() == "all":
            return list(CF_HTTPS_PORTS)
        try:
            port = int(part)
        except ValueError:
            raise ValueError("非法端口 %r，可选 %s 或 all"
                             % (part, ",".join(str(x) for x in CF_HTTPS_PORTS)))
        if port not in CF_HTTPS_PORTS:
            raise ValueError("端口 %d 不是 CF 的 HTTPS 端口，可选 %s 或 all"
                             % (port, ",".join(str(x) for x in CF_HTTPS_PORTS)))
        if port not in ports:
            ports.append(port)
    return [p for p in CF_HTTPS_PORTS if p in ports]


def expand_combos(ips, ports):
    """IP 列表 × 端口列表 -> [(ip, port), ...] 组合列表。"""
    return [(ip, port) for ip in ips for port in ports]


# ---------------------------------------------------------------------------
# CF 优选：抽样 / 延迟 / trace / 测速
# ---------------------------------------------------------------------------

def fetch_cf_ranges(timeout=5):
    """尝试从 CF 官网更新 IP 段，失败用内置列表。返回 (ranges, 来源说明)。"""
    try:
        req = urllib.request.Request(CF_RANGES_URL, headers={"User-Agent": "cf-best/0.1.8"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            text = resp.read().decode("utf-8", "replace")
        ranges = []
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            ipaddress.ip_network(line)  # 校验，非法行直接抛错走兜底
            ranges.append(line)
        if len(ranges) >= 5:
            return ranges, "官网实时更新"
    except Exception:
        pass
    return list(BUILTIN_CF_RANGES), "内置列表（官网更新失败）"


def sample_ips(ranges, total, rng):
    """每段均匀抽样（保证各段都有覆盖），总量约 total，去重。"""
    nets = [ipaddress.ip_network(r) for r in ranges]
    per = max(1, total // len(nets))
    ips = []
    seen = set()
    for net in nets:
        size = net.num_addresses
        want = min(per, size)
        picked = 0
        guard = 0
        while picked < want and guard < want * 20:
            guard += 1
            offset = rng.randrange(size)
            ip = str(net.network_address + offset)
            if ip in seen:
                continue
            seen.add(ip)
            ips.append(ip)
            picked += 1
    rng.shuffle(ips)
    return ips


def tcp_latency(ip, port=443, timeout=2.0):
    """TCP 连接耗时 ms，失败返回 None。"""
    start = time.perf_counter()
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return (time.perf_counter() - start) * 1000.0
    except OSError:
        return None


def https_get_via_ip(ip, host, path, timeout=6.0, max_bytes=65536, port=443):
    """直连 IP 发 HTTPS 请求：SNI/Host 用 host。返回 (status, body_bytes)。"""
    ctx = ssl.create_default_context()
    raw = socket.create_connection((ip, port), timeout=timeout)
    try:
        with ctx.wrap_socket(raw, server_hostname=host) as tls:
            req = ("GET %s HTTP/1.1\r\nHost: %s\r\nUser-Agent: cf-best/0.1.8\r\n"
                   "Accept: */*\r\nConnection: close\r\n\r\n" % (path, host))
            tls.sendall(req.encode("ascii"))
            chunks = []
            got = 0
            while got < max_bytes:
                data = tls.recv(16384)
                if not data:
                    break
                chunks.append(data)
                got += len(data)
            raw_resp = b"".join(chunks)
    finally:
        try:
            raw.close()
        except OSError:
            pass
    head, _, body = raw_resp.partition(b"\r\n\r\n")
    m = re.search(rb"HTTP/\d\.\d (\d{3})", head)
    status = int(m.group(1)) if m else 0
    # 粗处理 chunked：trace 响应小且通常带 Content-Length，这里只做尽力剥离
    if b"transfer-encoding: chunked" in head.lower():
        body = _dechunk(body)
    return status, body


def _dechunk(body):
    out = []
    while body:
        line, _, rest = body.partition(b"\r\n")
        try:
            size = int(line.strip() or b"0", 16)
        except ValueError:
            break
        if size == 0:
            break
        out.append(rest[:size])
        body = rest[size + 2:]
    return b"".join(out)


def trace_colo(ip, host, timeout=6.0, port=443):
    """GET /cdn-cgi/trace 解析 colo，失败返回 None。"""
    try:
        status, body = https_get_via_ip(ip, host, "/cdn-cgi/trace",
                                        timeout=timeout, port=port)
    except (OSError, ssl.SSLError):
        return None
    if status != 200:
        return None
    m = re.search(rb"(?m)^colo=([A-Z]{3})\s*$", body)
    return m.group(1).decode("ascii") if m else None


def download_speed(ip, nbytes=5_000_000, timeout=10.0, port=443):
    """经 CF 测速端点下载测速，返回 Mbps，失败返回 None。"""
    ctx = ssl.create_default_context()
    start = time.perf_counter()
    got = 0
    try:
        raw = socket.create_connection((ip, port), timeout=timeout)
        with ctx.wrap_socket(raw, server_hostname=SPEED_HOST) as tls:
            tls.settimeout(timeout)
            req = ("GET /__down?bytes=%d HTTP/1.1\r\nHost: %s\r\n"
                   "User-Agent: cf-best/0.1.8\r\nConnection: close\r\n\r\n"
                   % (nbytes, SPEED_HOST))
            tls.sendall(req.encode("ascii"))
            header_done = False
            buf = b""
            while time.perf_counter() - start < timeout:
                data = tls.recv(65536)
                if not data:
                    break
                if not header_done:
                    buf += data
                    idx = buf.find(b"\r\n\r\n")
                    if idx < 0:
                        continue
                    if not re.search(rb"HTTP/\d\.\d 200", buf[:idx]):
                        return None
                    header_done = True
                    got += len(buf) - (idx + 4)
                else:
                    got += len(data)
                if got >= nbytes:
                    break
    except (OSError, ssl.SSLError):
        return None
    elapsed = time.perf_counter() - start
    if got < 100_000 or elapsed <= 0:
        return None
    return got * 8 / elapsed / 1_000_000.0


def run_cf_scan(args):
    rng = random.Random(args.seed)
    ports = parse_ports(getattr(args, "ports", [443]))
    ranges, src = fetch_cf_ranges()
    print("CF IP 段：%d 段（%s）" % (len(ranges), src))
    ips = sample_ips(ranges, args.sample, rng)
    combos = expand_combos(ips, ports)
    print("抽样 %d 个 IP × %d 个端口（%s）= %d 个组合，并发测 TCP 延迟…"
          % (len(ips), len(ports), ",".join(str(x) for x in ports), len(combos)))
    notes = []
    if getattr(args, "sample_adjusted_from", None):
        notes.append("手机模式选了 %d 个端口，抽样已自动从约 %d 个 IP 下调到约 %d 个"
                     "（组合总数不变，防发热）；要测更多 IP 可显式加 --sample。"
                     % (len(ports), args.sample_adjusted_from, args.sample))

    lat = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        for combo, ms in zip(combos,
                             pool.map(lambda c: tcp_latency(c[0], c[1]), combos)):
            if ms is not None:
                lat[combo] = ms
    print("延迟初筛通过 %d/%d" % (len(lat), len(combos)))
    if not lat:
        print("全部连接失败：请确认已关代理、网络能直连外网的 %s 端口。"
              % "/".join(str(x) for x in ports))
        return [], notes + ["延迟初筛全部失败，未能测速。"]

    # 取延迟最低的一批组合做 trace 查落点
    candidates = sorted(lat, key=lat.get)[:args.trace_limit]
    print("对延迟最低的 %d 个组合查落点机房（SNI/Host=%s）…"
          % (len(candidates), args.domain))
    colo_map = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(40, args.workers)) as pool:
        for combo, colo in zip(candidates,
                               pool.map(lambda c: trace_colo(c[0], args.domain,
                                                             port=c[1]),
                                        candidates)):
            if colo:
                colo_map[combo] = colo

    if not colo_map:
        # Tunnel 主机名的 trace 本就可能不通，降级用 CF 官网域名探测落点（正常路径）
        print("隧道域名 %s 的 trace 未返回落点（Tunnel 主机名常见，不等于填错），"
              "降级用 %s 探测落点。" % (args.domain, TRACE_FALLBACK_HOST))
        notes.append(trace_fallback_note(args.domain))
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(40, args.workers)) as pool:
            for combo, colo in zip(candidates,
                                   pool.map(lambda c: trace_colo(
                                       c[0], TRACE_FALLBACK_HOST, port=c[1]),
                                       candidates)):
                if colo:
                    colo_map[combo] = colo
    print("落点确认 %d/%d" % (len(colo_map), len(candidates)))
    if not colo_map:
        notes.append("落点探测全部失败，无法按地区分组。")
        return [], notes

    results = [{"ip": ip, "port": port, "colo": colo,
                "latency_ms": lat[(ip, port)], "speed_mbps": None}
               for (ip, port), colo in colo_map.items()]

    if not args.no_speed:
        speed_targets = select_speed_targets(results, args.regions, args.keep)
        print("对 %d 个候选组合做下载测速（每组合约 %.0f MB）…"
              % (len(speed_targets), args.speed_bytes / 1e6))
        speed_workers = 4 if getattr(args, "phone", False) else 8
        with concurrent.futures.ThreadPoolExecutor(max_workers=speed_workers) as pool:
            speeds = pool.map(
                lambda r: download_speed(r["ip"], args.speed_bytes,
                                         port=r.get("port", 443)),
                speed_targets)
            for row, mbps in zip(speed_targets, speeds):
                row["speed_mbps"] = mbps
        ok = sum(1 for r in speed_targets if r["speed_mbps"])
        print("测速成功 %d/%d" % (ok, len(speed_targets)))
        if ok == 0:
            notes.append("下载测速全部失败，排名仅按延迟。")
    else:
        notes.append("已跳过下载测速（--no-speed），排名仅按延迟。")

    return results, notes


def _pick_diverse(rows, limit):
    """按延迟挑测速候选，优先不同 IP：第一轮每 IP 只取延迟最低的端口，
    名额还有剩再补同 IP 的其它端口。避免同一 IP 的六个端口占满候选、
    别的 IP 没机会测速进榜。"""
    ordered = sorted(rows, key=lambda x: x["latency_ms"])
    picked, seen_ips = [], set()
    for r in ordered:
        if len(picked) >= limit:
            break
        if r["ip"] not in seen_ips:
            seen_ips.add(r["ip"])
            picked.append(r)
    if len(picked) < limit:
        chosen = {(r["ip"], r.get("port", 443)) for r in picked}
        for r in ordered:
            if len(picked) >= limit:
                break
            if (r["ip"], r.get("port", 443)) not in chosen:
                picked.append(r)
    return picked


def select_speed_targets(results, regions, keep):
    """下载测速候选：勾选地区（及「其它」）每区 keep*2 个组合（优先不同 IP）；
    勾选地区有无落点的，再补全场 keep*2 个作备选，避免测速 0 个。"""
    wanted = set(regions)
    by_region = {}
    for r in results:
        by_region.setdefault(colo_region(r["colo"]), []).append(r)
    targets = []
    seen = set()
    for key, rows in by_region.items():
        if key in wanted or key == "other":
            for r in _pick_diverse(rows, keep * 2):
                combo = (r["ip"], r.get("port", 443))
                if combo not in seen:
                    seen.add(combo)
                    targets.append(r)
    if any(not by_region.get(k) for k in wanted):
        for r in _pick_diverse(results, keep * 2):
            combo = (r["ip"], r.get("port", 443))
            if combo not in seen:
                seen.add(combo)
                targets.append(r)
    return targets


def landing_distribution(results):
    """落点分布：[(地区key, 总数, [(colo, 计数), ...]), ...]，按地区顺序、
    其它最后，只列有落点的地区。没勾选的地区也如实显示。
    按 IP×端口组合计数：同一 IP 测了两个端口算两个组合。"""
    counts = {}
    for r in results:
        region = colo_region(r["colo"])
        counts.setdefault(region, {})
        colo = (r["colo"] or "").strip().upper()
        counts[region][colo] = counts[region].get(colo, 0) + 1
    dist = []
    for key in [k for k, _n, _c in REGIONS] + ["other"]:
        if key in counts:
            colos = sorted(counts[key].items(), key=lambda kv: (-kv[1], kv[0]))
            dist.append((key, sum(counts[key].values()), colos))
    return dist


def sort_key(row):
    """有测速的按速度降序优先，其次延迟升序。"""
    speed = row.get("speed_mbps")
    return (0, -speed, row["latency_ms"]) if speed else (1, 0, row["latency_ms"])


def dedupe_by_ip(rows):
    """同一 IP 只留表现最好的一个端口进主榜（下载速度优先、延迟次之），
    其余端口作附注。返回 [(最佳行, [同 IP 其它端口行...]), ...]，按最佳行排名。
    keep 数量因此指不同 IP 个数，不会被同一 IP 的多端口占满。"""
    groups = {}
    for r in sorted(rows, key=sort_key):
        groups.setdefault(r["ip"], []).append(r)
    entries = [(g[0], g[1:]) for g in groups.values()]
    entries.sort(key=lambda e: sort_key(e[0]))
    return entries


def other_ports_note(others):
    """同 IP 其它端口附注，如「同 IP 其它端口: 2096(42ms) 2053(55ms)」。"""
    if not others:
        return ""
    return "同 IP 其它端口: " + " ".join(
        "%d(%.0fms)" % (r.get("port", 443), r["latency_ms"]) for r in others)


def fallback_entries(results, keep):
    """备选：实际落点里表现最好的 keep 个不同 IP（同 IP 只留最佳端口）。"""
    return dedupe_by_ip(results)[:keep]


def fallback_rows(results, keep):
    """备选最佳行（不含同 IP 其它端口附注）。"""
    return [r for r, _others in fallback_entries(results, keep)]


def row_addr(row):
    """排名行地址：IP:端口（旧数据无 port 时按 443）。"""
    return "%s:%d" % (row["ip"], row.get("port", 443))


def build_report(results, regions, keep, isp, domain, notes=None, now=None,
                 compact=False, ports=None):
    """纯函数：由测速结果生成 Markdown 报告（日本置顶，无落点如实写）。
    compact=True（--phone）时省掉说明段，只留排名和一句用法，手机上好翻看。"""
    now = now or datetime.datetime.now()
    notes = notes or []
    by_region = {}
    for r in results:
        by_region.setdefault(colo_region(r["colo"]), []).append(r)
    for rows in by_region.values():
        rows.sort(key=sort_key)

    out = []
    out.append("# Cloudflare 优选 IP 报告")
    out.append("")
    out.append("- 脚本版本：edge-forge cf-best %s" % __version__)
    out.append("- 时间：%s" % now.strftime("%Y-%m-%d %H:%M:%S"))
    out.append("- 运营商标签：%s" % isp)
    out.append("- 隧道域名：%s" % domain)
    if ports:
        out.append("- 测速端口：%s（每地区同一 IP 只留最佳端口进榜、其余端口行后标注，落点分布按组合计数；"
                   "节点行端口填测出的那个，SNI 不变）"
                   % ",".join(str(x) for x in ports))
    if not compact:
        out.append("- 说明：节点地址填优选 IP，SNI/Host 填隧道域名；"
                   "优选 IP 会失效，建议定期重测。")
    for n in notes:
        out.append("- 注意：%s" % n)
    out.append("")

    dist = landing_distribution(results)
    if dist:
        out.append("## 落点分布（确认落点 %d 个组合）" % len(results))
        out.append("")
        if compact:
            out.append("；".join(
                "%s %d（%s）" % (REGION_NAME[k], total,
                                  "、".join("%s %d" % c for c in colos))
                for k, total, colos in dist))
        else:
            out.append("| 地区 | 个数 | 机房 |")
            out.append("|---|---|---|")
            for k, total, colos in dist:
                out.append("| %s | %d | %s |"
                           % (REGION_NAME[k], total,
                              "、".join("%s %d" % c for c in colos)))
        out.append("")

    ordered = [k for k, _n, _c in REGIONS if k in regions]
    for key in ordered:
        rows = by_region.get(key, [])
        out.append("## %s" % REGION_NAME[key])
        out.append("")
        if not rows:
            out.append("无落点：本次抽样没有 IP 落到%s（任播落点由运营商路由决定，"
                       "可加大 --sample 重测，或换时段再测）。" % REGION_NAME[key])
            out.append("")
            continue
        entries = dedupe_by_ip(rows)[:keep]
        has_note = any(others for _r, others in entries)
        out.append("| 排名 | IP:端口 | 机房 | 延迟 ms | 下载 Mbps |%s"
                   % (" 备注 |" if has_note else ""))
        out.append("|---|---|---|---|---|%s" % ("---|" if has_note else ""))
        for i, (r, others) in enumerate(entries, 1):
            speed = "%.1f" % r["speed_mbps"] if r.get("speed_mbps") else "-"
            note = (" %s |" % (other_ports_note(others) or "-")) if has_note else ""
            out.append("| %d | %s | %s | %.0f | %s |%s"
                       % (i, row_addr(r), r["colo"], r["latency_ms"], speed, note))
        out.append("")

    missing = [k for k in ordered if not by_region.get(k)]
    if missing and results:
        out.append("## 备选（%s无落点时先用这些）"
                   % "、".join(REGION_NAME[k] for k in missing))
        out.append("")
        out.append("实际落点里表现最好的几个不同 IP（下载速度优先、延迟次之，"
                   "同 IP 只留最佳端口），标注了实际地区，节点行换地址方法相同：")
        out.append("")
        entries = fallback_entries(results, keep)
        has_note = any(others for _r, others in entries)
        out.append("| IP:端口 | 机房 | 实际地区 | 延迟 ms | 下载 Mbps |%s"
                   % (" 备注 |" if has_note else ""))
        out.append("|---|---|---|---|---|%s" % ("---|" if has_note else ""))
        for r, others in entries:
            speed = "%.1f" % r["speed_mbps"] if r.get("speed_mbps") else "-"
            note = (" %s |" % (other_ports_note(others) or "-")) if has_note else ""
            out.append("| %s | %s | %s | %.0f | %s |%s"
                       % (row_addr(r), r["colo"],
                          REGION_NAME[colo_region(r["colo"])],
                          r["latency_ms"], speed, note))
        out.append("")

    other = by_region.get("other", [])
    if other:
        out.append("## 其它落点（如实列出）")
        out.append("")
        entries = dedupe_by_ip(other)[:keep]
        has_note = any(others for _r, others in entries)
        out.append("| IP:端口 | 机房 | 延迟 ms | 下载 Mbps |%s"
                   % (" 备注 |" if has_note else ""))
        out.append("|---|---|---|---|%s" % ("---|" if has_note else ""))
        for r, others in entries:
            speed = "%.1f" % r["speed_mbps"] if r.get("speed_mbps") else "-"
            note = (" %s |" % (other_ports_note(others) or "-")) if has_note else ""
            out.append("| %s | %s | %.0f | %s |%s"
                       % (row_addr(r), r["colo"], r["latency_ms"], speed, note))
        out.append("")

    if compact:
        out.append("用法：节点行地址填优选 IP、端口填上表测出的端口（冒号后），"
                   "SNI/Host 保持 %s。" % domain)
        out.append("")
        return "\n".join(out)
    out.append("## 怎么用这份名单")
    out.append("")
    out.append("把现有节点行的服务器地址换成上表的优选 IP、端口换成测出的端口"
               "（上表冒号前是 IP、冒号后是端口，分开填），其余原样不动；"
               "SNI / Host 保持隧道域名 %s。" % domain)
    out.append("")
    out.append("- 改前地址：%s" % domain)
    out.append("- 改后地址：<优选 IP>（从上表挑，冒号前）")
    out.append("- 改后端口：<测出的端口>（上表冒号后，如 8443；测的 443 就填 443）")
    out.append("- SNI / Host：改前改后都是 %s" % domain)
    out.append("")
    return "\n".join(out)


# ---------------------------------------------------------------------------
# JSON 报告与多运营商合并
# ---------------------------------------------------------------------------

def normalize_isp(value):
    """运营商标签归一化；未知标签归入「其它」，避免合并时多出散乱分节。"""
    text = str(value or "").strip()
    return ISP_ALIASES.get(text.lower(), ISP_ALIASES.get(text, "其它"))


def _json_number(value):
    return round(float(value), 2) if value is not None else None


def _entry_json(row, others, rank=None, include_actual_region=False):
    entry = {
        "ip": row["ip"],
        "port": int(row.get("port", 443)),
        "address": row_addr(row),
        "colo": (row.get("colo") or "").strip().upper(),
        "latency_ms": _json_number(row.get("latency_ms")),
        "speed_mbps": _json_number(row.get("speed_mbps")),
        "other_ports": [
            {"port": int(r.get("port", 443)),
             "latency_ms": _json_number(r.get("latency_ms")),
             "speed_mbps": _json_number(r.get("speed_mbps"))}
            for r in others
        ],
    }
    if rank is not None:
        entry = {"rank": rank, **entry}
    if include_actual_region:
        region = colo_region(row.get("colo"))
        entry["actual_region"] = region
        entry["actual_region_name"] = REGION_NAME[region]
    return entry


def build_report_data(results, regions, keep, isp, domain, notes=None,
                      now=None, ports=None):
    """把一次 CF 优选结果整理成可 JSON 序列化的结构化报告。

    与 Markdown 报告同源：落点分布、各地区去重排名、无落点备选和其它落点
    都保留，方便电信 / 联通 / 移动分别测完后合并归类。
    """
    now = now or datetime.datetime.now()
    selected = [key for key, _name, _colos in REGIONS if key in regions]
    by_region = {}
    for row in results:
        by_region.setdefault(colo_region(row["colo"]), []).append(row)

    rankings = {}
    for key in selected:
        entries = dedupe_by_ip(by_region.get(key, []))[:keep]
        rankings[key] = [
            _entry_json(row, others, rank=i)
            for i, (row, others) in enumerate(entries, 1)
        ]

    missing = [key for key in selected if not by_region.get(key)]
    fallback = []
    if missing and results:
        fallback = [
            _entry_json(row, others, include_actual_region=True)
            for row, others in fallback_entries(results, keep)
        ]

    other_entries = dedupe_by_ip(by_region.get("other", []))[:keep]
    return {
        "schema_version": 1,
        "report_type": "cloudflare_best",
        "script_version": __version__,
        "generated_at": now.isoformat(timespec="seconds"),
        "isp": normalize_isp(isp),
        "domain": domain,
        "ports": parse_ports(ports if ports is not None else [443]),
        "regions": selected,
        "keep": keep,
        "distribution": [
            {
                "region": key,
                "region_name": REGION_NAME[key],
                "count": total,
                "colos": dict(colos),
            }
            for key, total, colos in landing_distribution(results)
        ],
        "rankings": rankings,
        "missing_regions": missing,
        "fallback": fallback,
        "other": [
            _entry_json(row, others, rank=i, include_actual_region=True)
            for i, (row, others) in enumerate(other_entries, 1)
        ],
        "notes": list(notes or []),
    }


def json_path_for(report_path):
    """Markdown 报告路径 -> 同名 JSON 路径。"""
    root, ext = os.path.splitext(report_path)
    return (root if ext else report_path) + ".json"


def _parse_report_time(value):
    if isinstance(value, datetime.datetime):
        return value
    text = str(value or "").strip().replace("Z", "+00:00")
    if not text:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(text)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y%m%d-%H%M%S"):
            try:
                parsed = datetime.datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
        else:
            return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone().replace(tzinfo=None)
    return parsed


def load_merge_reports(paths):
    """读取待合并的 JSON 报告；格式不对时抛 ValueError 并指出文件。"""
    reports = []
    for path in paths:
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except OSError as e:
            raise ValueError("读不到合并文件 %s：%s" % (path, e))
        except json.JSONDecodeError as e:
            raise ValueError("合并文件 %s 不是有效 JSON：%s" % (path, e))
        if not isinstance(data, dict) or not isinstance(data.get("rankings"), dict):
            raise ValueError(
                "合并文件 %s 不是 cf-best 的 JSON 报告（缺 rankings）" % path)
        report = dict(data)
        report["isp"] = normalize_isp(data.get("isp"))
        generated = _parse_report_time(data.get("generated_at"))
        if generated is None:
            generated = datetime.datetime.fromtimestamp(os.path.getmtime(path))
            report["generated_at"] = generated.isoformat(timespec="seconds")
        report["_generated_dt"] = generated
        report["_source_file"] = str(path)
        reports.append(report)
    return reports


def select_latest_reports(reports):
    """同运营商多份报告取 generated_at 最新一份；时间相同取后传入的。"""
    latest = {}
    discarded = []
    for index, report in enumerate(reports):
        isp = normalize_isp(report.get("isp"))
        generated = report.get("_generated_dt") or _parse_report_time(
            report.get("generated_at")) or datetime.datetime.min
        candidate = (generated, index, report)
        if isp not in latest:
            latest[isp] = candidate
        elif candidate[:2] > latest[isp][:2]:
            discarded.append(latest[isp][2])
            latest[isp] = candidate
        else:
            discarded.append(report)
    return ({isp: item[2] for isp, item in latest.items()}, discarded)


def _format_entry(entry):
    if not entry:
        return "无落点"
    address = entry.get("address") or "%s:%s" % (
        entry.get("ip", ""), entry.get("port", 443))
    latency = entry.get("latency_ms")
    speed = entry.get("speed_mbps")
    parts = [address]
    if entry.get("colo"):
        parts.append(str(entry["colo"]))
    if latency is not None:
        parts.append("%.0fms" % float(latency))
    if speed is not None:
        parts.append("%.1fMbps" % float(speed))
    return " ".join(parts)


def _report_time_text(report):
    generated = report.get("_generated_dt") or _parse_report_time(
        report.get("generated_at"))
    if generated:
        return generated.strftime("%Y-%m-%d %H:%M:%S")
    return str(report.get("generated_at") or "未知时间")


def build_merged_report(reports, now=None):
    """纯函数：把多份运营商 JSON 报告合并成归类 Markdown。

    开头是地区 × 运营商最佳组合一览；随后按电信 / 联通 / 移动 / 其它分节，
    每节地区日本置顶。缺哪家明确写「未测」，同运营商多份只用最新一份。
    """
    now = now or datetime.datetime.now()
    latest, discarded = select_latest_reports(reports)

    region_keys = [key for key, _name, _colos in REGIONS]
    if any((report.get("other") or []) for report in latest.values()):
        region_keys.append("other")

    out = [
        "# Cloudflare 优选 IP 多运营商合并报告",
        "",
        "- 脚本版本：edge-forge cf-best %s" % __version__,
        "- 合并时间：%s" % now.strftime("%Y-%m-%d %H:%M:%S"),
        "- 说明：一台机器一条线路只能测当前运营商；电信 / 联通 / 移动须分别"
        "在各自网络跑，再把 JSON 报告合并。节点地址填 IP、端口填测出的端口，"
        "SNI / Host 保持各报告的隧道域名。",
    ]
    if discarded:
        details = "；".join(
            "%s %s（%s）" % (
                normalize_isp(r.get("isp")), _report_time_text(r),
                os.path.basename(r.get("_source_file", "未知文件")))
            for r in discarded)
        out.append("- 同运营商多份报告已取最新一份，未采用旧报告：%s" % details)
    out.extend([
        "",
        "## 汇总：地区 × 运营商最佳组合",
        "",
        "| 地区 | %s |" % " | ".join(ISP_ORDER),
        "|---|---|---|---|---|",
    ])

    for key in region_keys:
        cells = []
        for isp in ISP_ORDER:
            report = latest.get(isp)
            if report is None:
                cells.append("未测")
                continue
            if key == "other":
                entries = report.get("other") or []
            else:
                selected = report.get("regions") or []
                if selected and key not in selected:
                    cells.append("未测该地区")
                    continue
                entries = (report.get("rankings") or {}).get(key) or []
            cells.append(_format_entry(entries[0]) if entries else "无落点")
        out.append("| %s | %s |" % (REGION_NAME[key], " | ".join(cells)))
    out.append("")

    for isp in ISP_ORDER:
        out.append("## %s" % isp)
        out.append("")
        report = latest.get(isp)
        if report is None:
            out.append("未测：没有收到%s的 JSON 报告。请在%s网络下关代理跑一次"
                       " cf-best.py，再把同名 .json 一起合并。" % (isp, isp))
            out.append("")
            continue

        out.append("- 报告时间：%s" % _report_time_text(report))
        if report.get("_source_file"):
            out.append("- 来源文件：%s" % os.path.basename(report["_source_file"]))
        if report.get("domain"):
            out.append("- 隧道域名：%s" % report["domain"])
        if report.get("ports"):
            out.append("- 测速端口：%s" % ",".join(
                str(p) for p in report["ports"]))
        distribution = report.get("distribution") or []
        if distribution:
            out.append("- 落点分布：%s" % "；".join(
                "%s %s" % (item.get("region_name") or REGION_NAME.get(
                    item.get("region"), item.get("region", "")),
                           item.get("count", 0))
                for item in distribution))
        out.append("")

        selected = report.get("regions") or region_keys
        ordered = [key for key in region_keys if key in selected or key == "other"]
        for key in ordered:
            entries = ((report.get("other") or []) if key == "other"
                       else (report.get("rankings") or {}).get(key) or [])
            if key == "other" and not entries:
                continue
            out.append("### %s" % REGION_NAME[key])
            out.append("")
            if not entries:
                out.append("无落点：%s本次抽样没有 IP 落到%s。"
                           % (isp, REGION_NAME[key]))
                out.append("")
                continue
            out.append("| 排名 | IP:端口 | 机房 | 延迟 ms | 下载 Mbps |")
            out.append("|---|---|---|---|---|")
            for i, entry in enumerate(entries, 1):
                latency = entry.get("latency_ms")
                speed = entry.get("speed_mbps")
                out.append("| %d | %s | %s | %s | %s |" % (
                    entry.get("rank", i),
                    entry.get("address") or "%s:%s" % (
                        entry.get("ip", ""), entry.get("port", 443)),
                    entry.get("colo", "-"),
                    "%.0f" % float(latency) if latency is not None else "-",
                    "%.1f" % float(speed) if speed is not None else "-",
                ))
            out.append("")

        fallback = report.get("fallback") or []
        if fallback:
            missing = report.get("missing_regions") or []
            title = "备选"
            if missing:
                title += "（%s无落点时先用这些）" % "、".join(
                    REGION_NAME.get(key, key) for key in missing)
            out.append("### %s" % title)
            out.append("")
            out.append("| IP:端口 | 机房 | 实际地区 | 延迟 ms | 下载 Mbps |")
            out.append("|---|---|---|---|---|")
            for entry in fallback:
                latency = entry.get("latency_ms")
                speed = entry.get("speed_mbps")
                out.append("| %s | %s | %s | %s | %s |" % (
                    entry.get("address") or "%s:%s" % (
                        entry.get("ip", ""), entry.get("port", 443)),
                    entry.get("colo", "-"),
                    entry.get("actual_region_name") or REGION_NAME.get(
                        entry.get("actual_region"), "-"),
                    "%.0f" % float(latency) if latency is not None else "-",
                    "%.1f" % float(speed) if speed is not None else "-",
                ))
            out.append("")

    return "\n".join(out)


# ---------------------------------------------------------------------------
# DMIT 测速
# ---------------------------------------------------------------------------

def parse_ping_output(text):
    """解析 ping 输出，返回 (平均延迟ms或None, 丢包%或None)。兼容中英文。"""
    loss = None
    m = re.search(r"(\d+(?:\.\d+)?)%\s*(?:packet\s*)?loss", text)
    if not m:
        m = re.search(r"丢失\s*=\s*\d+\s*\((\d+)%", text)
    if m:
        loss = float(m.group(1))
    avg = None
    m = re.search(r"(?:rtt|round-trip)[^=]*=\s*[\d.]+/([\d.]+)/", text)
    if not m:
        m = re.search(r"Average\s*=\s*(\d+)ms", text)
    if not m:
        m = re.search(r"平均\s*=\s*(\d+)ms", text)
    if m:
        avg = float(m.group(1))
    return avg, loss


def ping_host(ip, count=10):
    """ICMP ping，返回 (avg_ms, loss_pct)，失败返回 (None, None)。"""
    system = platform.system()
    if system == "Windows":
        cmd = ["ping", "-n", str(count), "-w", "2000", ip]
    elif system == "Darwin":
        cmd = ["ping", "-c", str(count), "-i", "0.2", "-W", "2000", ip]
    else:
        cmd = ["ping", "-c", str(count), "-i", "0.2", "-W", "2", ip]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=count * 2 + 15)
    except (OSError, subprocess.TimeoutExpired):
        return None, None
    return parse_ping_output(proc.stdout + proc.stderr)


def tcp_probe(ip, tries=5):
    """ping 不可用时降级：TCP 连接测时（443/80 哪个通算哪个）。"""
    times = []
    for _ in range(tries):
        ms = tcp_latency(ip, 443, timeout=2.0)
        if ms is None:
            ms = tcp_latency(ip, 80, timeout=2.0)
        if ms is not None:
            times.append(ms)
    if not times:
        return None, 100.0
    return sum(times) / len(times), (tries - len(times)) * 100.0 / tries


def run_dmit(args):
    now = datetime.datetime.now()
    print("DMIT 机房测速（测试 IP 来源 lg.dmit.sh 公开信息，核实日期 2026-12-24）")
    print("提醒：关代理、晚高峰测最准；电信/联通分开测。")
    rows = []
    for label, ip, note in DMIT_TARGETS:
        print("测 %s %s …" % (label, ip))
        avg, loss = ping_host(ip, args.ping_count)
        method = "ping"
        if avg is None:
            avg, loss = tcp_probe(ip)
            method = "TCP 连接（ping 无结果降级）"
        rows.append({"label": label, "ip": ip, "note": note,
                     "avg": avg, "loss": loss, "method": method})
        if avg is not None:
            print("  平均 %.0f ms，丢包 %s%%（%s）"
                  % (avg, ("%.0f" % loss) if loss is not None else "?", method))
        else:
            print("  测不通（%s）" % method)

    ok = [r for r in rows if r["avg"] is not None]
    ok.sort(key=lambda r: (r["loss"] or 0, r["avg"]))
    out = ["# DMIT 机房测速报告", "",
           "- 脚本版本：edge-forge cf-best %s" % __version__,
           "- 时间：%s" % now.strftime("%Y-%m-%d %H:%M:%S"),
           "- 运营商标签：%s" % args.isp,
           "- 测试 IP 来源：lg.dmit.sh 公开信息，核实日期 2026-12-24", "",
           "| 机房 | 测试 IP | 平均延迟 ms | 丢包 % | 线路 |",
           "|---|---|---|---|---|"]
    for r in rows:
        avg = "%.0f" % r["avg"] if r["avg"] is not None else "测不通"
        loss = "%.0f" % r["loss"] if r["loss"] is not None else "-"
        out.append("| %s | %s | %s | %s | %s |"
                   % (r["label"], r["ip"], avg, loss, r["note"]))
    out.append("")
    if ok:
        best = ok[0]
        out.append("建议：本次 %s 下 %s 表现最好（平均 %.0f ms、丢包 %s%%）。"
                   "买机前建议晚高峰再测一轮确认；电信+联通双线优先 Pro 系列"
                   "（回程 CN2 GIA），EB 对联通友好但电信跨网，T1 无回国优化。"
                   % (args.isp, best["label"], best["avg"],
                      ("%.0f" % best["loss"]) if best["loss"] is not None else "?"))
    else:
        out.append("全部测不通：请确认已关代理；测试 IP 可能已变更，"
                   "可去 lg.dmit.sh 查最新测试地址。")
    out.append("")
    return "\n".join(out)


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------

# 默认值：电脑版 / 手机版（--phone）。用户显式传的参数永远优先。
DEFAULTS = {"sample": 600, "trace_limit": 120, "workers": 100,
            "speed_bytes": 5_000_000, "ping_count": 10}
PHONE_DEFAULTS = {"sample": 240, "trace_limit": 60, "workers": 24,
                  "speed_bytes": 2_000_000, "ping_count": 6}


def parse_args(argv=None):
    """解析参数并填默认值（--phone 时用手机版默认值）。可被单元测试直接调用。"""
    p = argparse.ArgumentParser(
        description="edge-forge 测速：CF 多地区优选 IP / DMIT 机房测速。"
                    "测速前请关掉代理，晚高峰测最准。")
    p.add_argument("--version", action="version",
                   version="edge-forge cf-best %s" % __version__,
                   help="显示脚本版本")
    p.add_argument("--domain", default="", help="隧道域名（CF 优选模式必填），如 tunnel.example.com")
    p.add_argument("--isp", default="telecom",
                   help="运营商标签：电信 / 联通 / 移动 / 其它（默认电信，只写进报告）")
    p.add_argument("--regions", default="jp,kr,hk,tw,sg,nl,de,us",
                   help="要看的地区，逗号分隔：jp,kr,hk,tw,sg,nl,de,us（默认全开，日本置顶）")
    p.add_argument("--keep", type=int, default=3, help="每地区保留的不同 IP 个数（默认 3）")
    p.add_argument("--ports", default="all",
                   help="要测的 CF HTTPS 端口，逗号分隔：443,2053,2083,2087,2096,8443"
                        "（默认六个全测；只测 443 写 --ports 443，耗时约 1/6）")
    p.add_argument("--sample", type=int, default=None,
                   help="抽样 IP 总数（默认约 600，--phone 时 240）")
    p.add_argument("--trace-limit", type=int, default=None,
                   help="查落点的候选数，取延迟最低的这些（默认 120，--phone 时 60）")
    p.add_argument("--workers", type=int, default=None,
                   help="并发数（默认 100，--phone 时 24，防发热限速）")
    p.add_argument("--no-speed", action="store_true", help="跳过下载测速，只按延迟排名")
    p.add_argument("--speed-bytes", type=int, default=None,
                   help="每 IP 下载测速字节数（默认 5MB，--phone 时 2MB，省流量）")
    p.add_argument("--dmit", action="store_true", help="DMIT 机房测速模式")
    p.add_argument("--ping-count", type=int, default=None,
                   help="DMIT 模式 ping 包数（默认 10，--phone 时 6）")
    p.add_argument("--phone", action="store_true",
                   help="手机模式（a-Shell mini 等终端 App）：降低并发与抽样量、"
                        "减小测速体积，防发热和被运营商限速，报告更紧凑")
    p.add_argument("--seed", type=int, default=None, help="随机种子（复现抽样用，一般不用填）")
    p.add_argument("--merge", nargs="+", metavar="JSON",
                   help="合并多份运营商 JSON 报告并归类，如 "
                        "--merge 电信.json 联通.json 移动.json"
                        "（通配符由 shell 展开；同运营商多份取最新）")
    p.add_argument("--output", default="",
                   help="报告文件路径（默认 cf-best-report-<时间>.md；"
                        "合并模式默认 cf-best-merged-<时间>.md）")
    args = p.parse_args(argv)

    try:
        args.ports = parse_ports(args.ports)
    except ValueError as e:
        p.error(str(e))

    sample_explicit = args.sample is not None
    defaults = PHONE_DEFAULTS if args.phone else DEFAULTS
    for key, value in defaults.items():
        if getattr(args, key) is None:
            setattr(args, key, value)

    # 手机模式多端口：总探测量 = IP 数×端口数，未显式给 --sample 时自动
    # 下调抽样保持组合总数不变，防发热；报告里会注明（sample_adjusted_from）。
    args.sample_adjusted_from = None
    if args.phone and len(args.ports) > 1 and not sample_explicit:
        args.sample_adjusted_from = args.sample
        args.sample = max(40, -(-args.sample // len(args.ports)))

    args.isp = normalize_isp(args.isp)
    args.regions = [r.strip().lower() for r in args.regions.split(",") if r.strip()]
    unknown = [r for r in args.regions if r not in REGION_NAME]
    if unknown:
        p.error("未知地区 %s，可选 jp,kr,hk,tw,sg,nl,de,us" % ",".join(unknown))
    return args


def main(argv=None):
    args = parse_args(argv)

    report_data = None
    if args.merge:
        if args.dmit:
            print("错误：--merge 不能与 --dmit 同时使用", file=sys.stderr)
            return 2
        try:
            reports = load_merge_reports(args.merge)
        except ValueError as e:
            print("错误：%s" % e, file=sys.stderr)
            return 2
        now = datetime.datetime.now()
        report = build_merged_report(reports, now=now)
        default_output = "cf-best-merged-%s.md" % now.strftime("%Y%m%d-%H%M%S")
    else:
        if any(os.environ.get(k) for k in ("https_proxy", "HTTPS_PROXY",
                                           "http_proxy", "HTTP_PROXY", "all_proxy")):
            print("提醒：检测到代理环境变量，测速前请关掉代理/VPN，"
                  "否则测的是代理线路、结果不准。")

        if args.phone:
            print("手机模式：并发 %d、抽样约 %d 个 IP × %d 个端口，已降速防发热；"
                  "请关掉 Surge 等代理再测。"
                  % (args.workers, args.sample, len(args.ports)))

        if args.dmit:
            report = run_dmit(args)
            default_output = "cf-best-report-%s.md" % datetime.datetime.now().strftime(
                "%Y%m%d-%H%M%S")
        else:
            if not args.domain:
                print("错误：CF 优选模式需要 --domain 隧道域名"
                      "（或加 --dmit 测 DMIT 机房、--merge 合并 JSON 报告）",
                      file=sys.stderr)
                return 2
            results, notes = run_cf_scan(args)
            now = datetime.datetime.now()
            report = build_report(results, args.regions, args.keep, args.isp,
                                  args.domain, notes, now=now,
                                  compact=args.phone, ports=args.ports)
            report_data = build_report_data(
                results, args.regions, args.keep, args.isp, args.domain,
                notes, now=now, ports=args.ports)
            default_output = "cf-best-report-%s.md" % now.strftime("%Y%m%d-%H%M%S")

    print()
    print(report)
    out_path = args.output or default_output
    try:
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(report)
        print("报告已存：%s" % out_path)
    except OSError as e:
        print("报告存文件失败：%s" % e, file=sys.stderr)
        return 1

    if report_data is not None:
        data_path = json_path_for(out_path)
        try:
            with open(data_path, "w", encoding="utf-8") as f:
                json.dump(report_data, f, ensure_ascii=False, indent=2)
                f.write("\n")
            print("JSON 报告已存：%s（多运营商合并用）" % data_path)
        except OSError as e:
            print("JSON 报告存文件失败：%s" % e, file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
