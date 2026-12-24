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
"""

import argparse
import concurrent.futures
import datetime
import ipaddress
import platform
import random
import re
import socket
import ssl
import subprocess
import sys
import time
import urllib.request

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

# DMIT 官方公开测试 IP（来源：lg.dmit.sh 及公开评测整理，核实日期 2026-12-24；
# 测试 IP 可能随商家调整变化，测不通不代表机房不好，可去 lg.dmit.sh 查最新）
DMIT_TARGETS = [
    ("东京 TYO Pro", "191.222.210.210", "回程 CN2 GIA 优化"),
    ("香港 HKG Pro", "191.222.216.216", "电信 CN2 GIA / 联通优化 / 移动 CMI"),
    ("洛杉矶 LAX Pro", "179.255.100.100", "三网回程强制 CN2 GIA"),
    ("洛杉矶 LAX EB", "154.17.229.24", "联通 AS9929 + 移动 CMIN2（电信跨网）"),
]

TRACE_FALLBACK_HOST = "www.cloudflare.com"   # 域名 trace 全失败时的降级探测域名
SPEED_HOST = "speed.cloudflare.com"          # CF 官方测速端点域名


def colo_region(colo):
    """机房代码 -> 地区 key，未知归 other。"""
    return REGION_BY_COLO.get((colo or "").strip().upper(), "other")


# ---------------------------------------------------------------------------
# CF 优选：抽样 / 延迟 / trace / 测速
# ---------------------------------------------------------------------------

def fetch_cf_ranges(timeout=5):
    """尝试从 CF 官网更新 IP 段，失败用内置列表。返回 (ranges, 来源说明)。"""
    try:
        req = urllib.request.Request(CF_RANGES_URL, headers={"User-Agent": "cf-best/0.1"})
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


def https_get_via_ip(ip, host, path, timeout=6.0, max_bytes=65536):
    """直连 IP 发 HTTPS 请求：SNI/Host 用 host。返回 (status, body_bytes)。"""
    ctx = ssl.create_default_context()
    raw = socket.create_connection((ip, 443), timeout=timeout)
    try:
        with ctx.wrap_socket(raw, server_hostname=host) as tls:
            req = ("GET %s HTTP/1.1\r\nHost: %s\r\nUser-Agent: cf-best/0.1\r\n"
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


def trace_colo(ip, host, timeout=6.0):
    """GET /cdn-cgi/trace 解析 colo，失败返回 None。"""
    try:
        status, body = https_get_via_ip(ip, host, "/cdn-cgi/trace", timeout=timeout)
    except (OSError, ssl.SSLError):
        return None
    if status != 200:
        return None
    m = re.search(rb"(?m)^colo=([A-Z]{3})\s*$", body)
    return m.group(1).decode("ascii") if m else None


def download_speed(ip, nbytes=5_000_000, timeout=10.0):
    """经 CF 测速端点下载测速，返回 Mbps，失败返回 None。"""
    ctx = ssl.create_default_context()
    start = time.perf_counter()
    got = 0
    try:
        raw = socket.create_connection((ip, 443), timeout=timeout)
        with ctx.wrap_socket(raw, server_hostname=SPEED_HOST) as tls:
            tls.settimeout(timeout)
            req = ("GET /__down?bytes=%d HTTP/1.1\r\nHost: %s\r\n"
                   "User-Agent: cf-best/0.1\r\nConnection: close\r\n\r\n"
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
    ranges, src = fetch_cf_ranges()
    print("CF IP 段：%d 段（%s）" % (len(ranges), src))
    ips = sample_ips(ranges, args.sample, rng)
    print("抽样 %d 个 IP，并发测 TCP 443 延迟…" % len(ips))

    lat = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        for ip, ms in zip(ips, pool.map(lambda x: tcp_latency(x), ips)):
            if ms is not None:
                lat[ip] = ms
    print("延迟初筛通过 %d/%d" % (len(lat), len(ips)))
    if not lat:
        print("全部连接失败：请确认已关代理、网络能直连外网 443 端口。")
        return [], ["延迟初筛全部失败，未能测速。"]

    # 取延迟最低的一批做 trace 查落点
    candidates = sorted(lat, key=lat.get)[:args.trace_limit]
    print("对延迟最低的 %d 个查落点机房（SNI/Host=%s）…" % (len(candidates), args.domain))
    notes = []
    colo_map = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(40, args.workers)) as pool:
        for ip, colo in zip(candidates,
                            pool.map(lambda x: trace_colo(x, args.domain), candidates)):
            if colo:
                colo_map[ip] = colo

    if not colo_map:
        # 域名不在 CF / 未开橙云 / 证书不匹配时 trace 会全失败，降级用 CF 官网域名探测落点
        print("用域名 %s 查落点全部失败，降级用 %s 探测（只影响落点判断，"
              "不验证你的域名）。" % (args.domain, TRACE_FALLBACK_HOST))
        notes.append("域名 %s 的 trace 全部失败（常见原因：域名未接入 Cloudflare、"
                     "DNS 未开橙云代理、或隧道域名填错）。已降级用 %s 探测落点，"
                     "优选名单仍可参考，但请先确认隧道域名本身能正常访问。"
                     % (args.domain, TRACE_FALLBACK_HOST))
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(40, args.workers)) as pool:
            for ip, colo in zip(candidates,
                                pool.map(lambda x: trace_colo(x, TRACE_FALLBACK_HOST),
                                         candidates)):
                if colo:
                    colo_map[ip] = colo
    print("落点确认 %d/%d" % (len(colo_map), len(candidates)))
    if not colo_map:
        notes.append("落点探测全部失败，无法按地区分组。")
        return [], notes

    results = [{"ip": ip, "colo": colo, "latency_ms": lat[ip], "speed_mbps": None}
               for ip, colo in colo_map.items()]

    if not args.no_speed:
        # 每地区取延迟最低 keep*2 个测下载速度
        wanted = set(args.regions)
        by_region = {}
        for r in results:
            by_region.setdefault(colo_region(r["colo"]), []).append(r)
        speed_targets = []
        for key, rows in by_region.items():
            if key in wanted or key == "other":
                rows.sort(key=lambda r: r["latency_ms"])
                speed_targets.extend(rows[:args.keep * 2])
        print("对 %d 个候选做下载测速（每 IP 约 %.0f MB）…"
              % (len(speed_targets), args.speed_bytes / 1e6))
        speed_workers = 4 if getattr(args, "phone", False) else 8
        with concurrent.futures.ThreadPoolExecutor(max_workers=speed_workers) as pool:
            speeds = pool.map(lambda r: download_speed(r["ip"], args.speed_bytes),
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


def sort_key(row):
    """有测速的按速度降序优先，其次延迟升序。"""
    speed = row.get("speed_mbps")
    return (0, -speed, row["latency_ms"]) if speed else (1, 0, row["latency_ms"])


def build_report(results, regions, keep, isp, domain, notes=None, now=None,
                 compact=False):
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
    out.append("- 时间：%s" % now.strftime("%Y-%m-%d %H:%M:%S"))
    out.append("- 运营商标签：%s" % isp)
    out.append("- 隧道域名：%s" % domain)
    if not compact:
        out.append("- 说明：节点地址填优选 IP，SNI/Host 填隧道域名；"
                   "优选 IP 会失效，建议定期重测。")
    for n in notes:
        out.append("- 注意：%s" % n)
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
        out.append("| 排名 | IP | 机房 | 延迟 ms | 下载 Mbps |")
        out.append("|---|---|---|---|---|")
        for i, r in enumerate(rows[:keep], 1):
            speed = "%.1f" % r["speed_mbps"] if r.get("speed_mbps") else "-"
            out.append("| %d | %s | %s | %.0f | %s |"
                       % (i, r["ip"], r["colo"], r["latency_ms"], speed))
        out.append("")

    other = by_region.get("other", [])
    if other:
        out.append("## 其它落点（如实列出）")
        out.append("")
        out.append("| IP | 机房 | 延迟 ms | 下载 Mbps |")
        out.append("|---|---|---|---|")
        for r in other[:keep]:
            speed = "%.1f" % r["speed_mbps"] if r.get("speed_mbps") else "-"
            out.append("| %s | %s | %.0f | %s |"
                       % (r["ip"], r["colo"], r["latency_ms"], speed))
        out.append("")

    if compact:
        out.append("用法：节点行只换地址为优选 IP，SNI/Host 保持 %s。" % domain)
        out.append("")
        return "\n".join(out)
    out.append("## 怎么用这份名单")
    out.append("")
    out.append("把现有节点行的服务器地址换成上表的优选 IP，只改地址这一处，"
               "其余原样不动；SNI / Host 保持隧道域名 %s。" % domain)
    out.append("")
    out.append("- 改前地址：%s" % domain)
    out.append("- 改后地址：<优选 IP>（从上表挑）")
    out.append("- SNI / Host：改前改后都是 %s" % domain)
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
    p.add_argument("--domain", default="", help="隧道域名（CF 优选模式必填），如 tunnel.example.com")
    p.add_argument("--isp", default="其它", help="运营商标签：电信 / 联通 / 移动 / 其它（只写进报告）")
    p.add_argument("--regions", default="jp,kr,hk,tw,sg,nl,de,us",
                   help="要看的地区，逗号分隔：jp,kr,hk,tw,sg,nl,de,us（默认全开，日本置顶）")
    p.add_argument("--keep", type=int, default=3, help="每地区保留个数（默认 3）")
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
    p.add_argument("--output", default="", help="报告文件路径（默认 cf-best-report-<时间>.md）")
    args = p.parse_args(argv)

    defaults = PHONE_DEFAULTS if args.phone else DEFAULTS
    for key, value in defaults.items():
        if getattr(args, key) is None:
            setattr(args, key, value)

    args.isp = {"telecom": "电信", "unicom": "联通", "mobile": "移动", "other": "其它"}.get(
        args.isp, args.isp)
    args.regions = [r.strip().lower() for r in args.regions.split(",") if r.strip()]
    unknown = [r for r in args.regions if r not in REGION_NAME]
    if unknown:
        p.error("未知地区 %s，可选 jp,kr,hk,tw,sg,nl,de,us" % ",".join(unknown))
    return args


def main(argv=None):
    args = parse_args(argv)

    import os
    if any(os.environ.get(k) for k in ("https_proxy", "HTTPS_PROXY",
                                       "http_proxy", "HTTP_PROXY", "all_proxy")):
        print("提醒：检测到代理环境变量，测速前请关掉代理/VPN，"
              "否则测的是代理线路、结果不准。")

    if args.phone:
        print("手机模式：并发 %d、抽样约 %d，已降速防发热；"
              "请关掉 Surge 等代理再测。" % (args.workers, args.sample))

    if args.dmit:
        report = run_dmit(args)
    else:
        if not args.domain:
            print("错误：CF 优选模式需要 --domain 隧道域名"
                  "（或加 --dmit 测 DMIT 机房）", file=sys.stderr)
            return 2
        results, notes = run_cf_scan(args)
        report = build_report(results, args.regions, args.keep, args.isp,
                              args.domain, notes, compact=args.phone)

    print()
    print(report)
    out_path = args.output or "cf-best-report-%s.md" % datetime.datetime.now().strftime(
        "%Y%m%d-%H%M%S")
    try:
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(report)
        print("报告已存：%s" % out_path)
    except OSError as e:
        print("报告存文件失败：%s" % e, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
