#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""cf-best.py 离线单元测试（假数据，不联网）。运行：python3 -m unittest discover tests -v"""
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import importlib.util
spec = importlib.util.spec_from_file_location(
    "cf_best", os.path.join(os.path.dirname(__file__), "..", "scripts", "cf-best.py"))
cf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cf)


class TestColoRegion(unittest.TestCase):
    def test_known(self):
        self.assertEqual(cf.colo_region("NRT"), "jp")
        self.assertEqual(cf.colo_region("kix"), "jp")
        self.assertEqual(cf.colo_region("ICN"), "kr")
        self.assertEqual(cf.colo_region("HKG"), "hk")
        self.assertEqual(cf.colo_region("TPE"), "tw")
        self.assertEqual(cf.colo_region("SIN"), "sg")
        self.assertEqual(cf.colo_region("AMS"), "nl")
        self.assertEqual(cf.colo_region("FRA"), "de")
        self.assertEqual(cf.colo_region("LAX"), "us")

    def test_unknown(self):
        self.assertEqual(cf.colo_region("BKK"), "other")
        self.assertEqual(cf.colo_region(""), "other")
        self.assertEqual(cf.colo_region(None), "other")


class TestSample(unittest.TestCase):
    def test_sample_count_and_unique(self):
        ips = cf.sample_ips(cf.BUILTIN_CF_RANGES, 600, random.Random(42))
        self.assertEqual(len(ips), len(set(ips)))
        self.assertGreaterEqual(len(ips), 590)


class TestReport(unittest.TestCase):
    def fake(self):
        return [
            {"ip": "104.16.1.1", "colo": "NRT", "latency_ms": 80, "speed_mbps": 50},
            {"ip": "104.16.1.2", "colo": "KIX", "latency_ms": 60, "speed_mbps": 90},
            {"ip": "104.16.1.3", "colo": "ICN", "latency_ms": 70, "speed_mbps": None},
            {"ip": "104.16.1.4", "colo": "BKK", "latency_ms": 90, "speed_mbps": 30},
            {"ip": "104.16.1.5", "colo": "SIN", "latency_ms": 85, "speed_mbps": 40},
            {"ip": "104.16.1.6", "colo": "TPE", "latency_ms": 55, "speed_mbps": 60},
        ]

    def test_japan_first_and_no_landing(self):
        md = cf.build_report(self.fake(),
                             ["jp", "kr", "hk", "tw", "sg", "nl", "de", "us"],
                             3, "电信", "tunnel.example.com")
        self.assertLess(md.index("## 日本"), md.index("## 韩国"))
        self.assertLess(md.index("## 香港"), md.index("## 台湾"))
        self.assertLess(md.index("## 台湾"), md.index("## 新加坡"))
        self.assertLess(md.index("## 新加坡"), md.index("## 荷兰"))
        self.assertIn("无落点", md)               # 香港/荷兰/德国/美国无数据
        self.assertIn("其它落点", md)             # BKK 如实列出
        self.assertIn("BKK", md)
        # 日本内按延迟从低到高：KIX 60ms 排在 NRT 80ms 前
        self.assertLess(md.index("104.16.1.2"), md.index("104.16.1.1"))
        self.assertIn("排名：按延迟 ms 从低到高", md)

    def test_manual_replace_instructions(self):
        md = cf.build_report(self.fake(), ["jp"], 3, "联通", "t.example.com")
        self.assertIn("怎么用这份名单", md)
        self.assertIn("改前地址：t.example.com", md)
        self.assertIn("改后地址：<优选 IP>", md)
        self.assertIn("SNI / Host：改前改后都是 t.example.com", md)

class TestDistributionAndFallback(unittest.TestCase):
    def fake(self):
        # 模拟 Wen 实测形态：只勾台湾、实际落点在日本/香港/其它
        return [
            {"ip": "104.16.2.1", "colo": "NRT", "latency_ms": 70, "speed_mbps": 80},
            {"ip": "104.16.2.2", "colo": "NRT", "latency_ms": 75, "speed_mbps": None},
            {"ip": "104.16.2.3", "colo": "KIX", "latency_ms": 65, "speed_mbps": 60},
            {"ip": "104.16.2.4", "colo": "HKG", "latency_ms": 45, "speed_mbps": 100},
            {"ip": "104.16.2.5", "colo": "BKK", "latency_ms": 90, "speed_mbps": None},
        ]

    def test_distribution_counts_unselected_regions(self):
        dist = cf.landing_distribution(self.fake())
        self.assertEqual([(k, n) for k, n, _c in dist],
                         [("jp", 3), ("hk", 1), ("other", 1)])
        self.assertEqual(dist[0][2], [("NRT", 2), ("KIX", 1)])
        md = cf.build_report(self.fake(), ["tw"], 3, "电信", "et.example.io")
        self.assertIn("落点分布（确认落点 5 个组合）", md)
        self.assertIn("| 日本 | 3 | NRT 2、KIX 1 |", md)
        self.assertIn("| 香港 | 1 | HKG 1 |", md)
        self.assertIn("| 其它 | 1 | BKK 1 |", md)

    def test_fallback_when_selected_region_empty(self):
        md = cf.build_report(self.fake(), ["tw"], 3, "电信", "et.example.io")
        self.assertIn("无落点", md)
        self.assertIn("备选（台湾无落点时先用这些）", md)
        # 备选按延迟从低到高：HKG 45ms 在 KIX 65ms 前，且标注实际地区
        self.assertLess(md.index("104.16.2.4"), md.index("104.16.2.3"))
        self.assertIn("| 104.16.2.4:443 | HKG | 香港 | 45 | 100.0 |", md)
        # keep=3 只给 3 个备选，延迟最高的 BKK 不进备选表
        fallback_section = md.split("备选（")[1].split("##")[0]
        self.assertNotIn("104.16.2.5", fallback_section)

    def test_no_fallback_when_all_selected_have_landing(self):
        md = cf.build_report(self.fake(), ["jp", "hk"], 3, "电信", "et.example.io")
        self.assertNotIn("备选（", md)

    def test_speed_targets_include_fallback(self):
        targets = cf.select_speed_targets(self.fake(), ["tw"], 3)
        ips = [r["ip"] for r in targets]
        self.assertTrue(ips)  # 不再是 0 个候选
        self.assertIn("104.16.2.4", ips)  # 全场延迟最低进测速
        self.assertEqual(len(ips), len(set(ips)))  # 去重

    def test_trace_fallback_note_wording(self):
        note = cf.trace_fallback_note("et.example.io")
        self.assertIn("不等于域名填错", note)
        self.assertIn("节点本身用该域名能连通，名单可正常使用", note)
        self.assertNotIn("未接入 Cloudflare", note)
        self.assertNotIn("隧道域名填错", note)


class TestPingParse(unittest.TestCase):
    def test_linux(self):
        avg, loss = cf.parse_ping_output(
            "10 packets transmitted, 10 received, 0% packet loss, time 1805ms\n"
            "rtt min/avg/max/mdev = 50.1/55.5/60.2/3.1 ms")
        self.assertEqual(avg, 55.5)
        self.assertEqual(loss, 0.0)

    def test_windows_en(self):
        avg, loss = cf.parse_ping_output(
            "Packets: Sent = 10, Received = 9, Lost = 1 (10% loss),\n"
            "Minimum = 50ms, Maximum = 70ms, Average = 58ms")
        self.assertEqual(avg, 58.0)
        self.assertEqual(loss, 10.0)

    def test_windows_zh(self):
        avg, loss = cf.parse_ping_output(
            "数据包: 已发送 = 10，已接收 = 10，丢失 = 0 (0% 丢失)，\n"
            "最短 = 50ms，最长 = 70ms，平均 = 58ms")
        self.assertEqual(avg, 58.0)
        self.assertEqual(loss, 0.0)


class TestPhoneMode(unittest.TestCase):
    def test_desktop_defaults(self):
        a = cf.parse_args(["--domain", "t.example.com"])
        self.assertFalse(a.phone)
        self.assertEqual((a.sample, a.trace_limit, a.workers,
                          a.speed_bytes, a.ping_count),
                         (600, 120, 100, 5_000_000, 10))

    def test_phone_defaults_lower(self):
        # 手机基础默认值抽样 240；默认六端口全测时再自动下调到 40 防发热
        a = cf.parse_args(["--domain", "t.example.com", "--phone",
                           "--ports", "443"])
        self.assertTrue(a.phone)
        self.assertEqual((a.sample, a.trace_limit, a.workers,
                          a.speed_bytes, a.ping_count),
                         (240, 60, 24, 2_000_000, 6))
        a = cf.parse_args(["--domain", "t.example.com", "--phone"])
        self.assertEqual(a.sample, 40)
        for key in cf.PHONE_DEFAULTS:
            self.assertLess(cf.PHONE_DEFAULTS[key], cf.DEFAULTS[key])

    def test_explicit_value_wins_over_phone(self):
        a = cf.parse_args(["--domain", "t.example.com", "--phone",
                           "--sample", "500", "--workers", "50"])
        self.assertEqual(a.sample, 500)
        self.assertEqual(a.workers, 50)
        self.assertEqual(a.trace_limit, 60)  # 未显式传的仍用手机默认值

    def test_compact_report(self):
        rows = [{"ip": "104.16.1.1", "colo": "NRT",
                 "latency_ms": 80, "speed_mbps": 50}]
        full = cf.build_report(rows, ["jp"], 3, "电信", "t.example.com")
        compact = cf.build_report(rows, ["jp"], 3, "电信", "t.example.com",
                                  compact=True)
        self.assertIn("104.16.1.1", compact)
        self.assertIn("SNI/Host 保持 t.example.com", compact)
        self.assertIn("104.16.1.1:443", compact)
        self.assertNotIn("怎么用这份名单", compact)
        self.assertLess(len(compact), len(full))


class TestPorts(unittest.TestCase):
    def test_parse_default_and_all(self):
        self.assertEqual(cf.parse_ports("443"), [443])
        self.assertEqual(cf.parse_ports(None), cf.CF_HTTPS_PORTS)
        self.assertEqual(cf.parse_ports("all"), cf.CF_HTTPS_PORTS)
        self.assertEqual(cf.CF_HTTPS_PORTS,
                         [443, 2053, 2083, 2087, 2096, 8443])

    def test_parse_custom_dedupe_canonical_order(self):
        self.assertEqual(cf.parse_ports("8443,443,8443"), [443, 8443])
        self.assertEqual(cf.parse_ports(" 2096 , 2053 "), [2053, 2096])
        self.assertEqual(cf.parse_ports([8443, "443"]), [443, 8443])

    def test_parse_invalid(self):
        for bad in ["", "80", "443,9999", "abc", "443,,x"]:
            with self.assertRaises(ValueError):
                cf.parse_ports(bad)
        with self.assertRaises(SystemExit):
            cf.parse_args(["--domain", "t.example.com", "--ports", "80"])

    def test_expand_combos(self):
        self.assertEqual(
            cf.expand_combos(["1.1.1.1", "2.2.2.2"], [443, 8443]),
            [("1.1.1.1", 443), ("1.1.1.1", 8443),
             ("2.2.2.2", 443), ("2.2.2.2", 8443)])

    def test_args_defaults_short_command(self):
        # 最短命令只填 --domain：电信 / 八地区全开 / keep 3 / 六端口全测
        a = cf.parse_args(["--domain", "t.example.com"])
        self.assertEqual(a.isp, "电信")
        self.assertEqual(a.regions, ["jp", "kr", "hk", "tw", "sg", "nl", "de", "us"])
        self.assertEqual(a.keep, 3)
        self.assertEqual(a.ports, cf.CF_HTTPS_PORTS)
        self.assertEqual(a.sample, 600)
        # 显式传参覆盖默认值
        a = cf.parse_args(["--domain", "t.example.com", "--isp", "unicom",
                           "--regions", "jp,hk", "--keep", "5", "--ports", "443"])
        self.assertEqual(a.isp, "联通")
        self.assertEqual(a.regions, ["jp", "hk"])
        self.assertEqual(a.keep, 5)
        self.assertEqual(a.ports, [443])

    def test_args_ports(self):
        a = cf.parse_args(["--domain", "t.example.com", "--ports", "443"])
        self.assertEqual(a.ports, [443])
        a = cf.parse_args(["--domain", "t.example.com", "--ports", "all"])
        self.assertEqual(a.ports, cf.CF_HTTPS_PORTS)
        self.assertEqual(a.sample, 600)  # 电脑版不下调抽样

    def test_phone_multi_port_lowers_sample(self):
        a = cf.parse_args(["--domain", "t.example.com", "--phone",
                           "--ports", "all"])
        self.assertEqual(a.sample, 40)  # 240/6，组合总数不变
        self.assertEqual(a.sample_adjusted_from, 240)
        a = cf.parse_args(["--domain", "t.example.com", "--phone",
                           "--ports", "443,8443"])
        self.assertEqual(a.sample, 120)
        # 显式 --sample 优先，不下调
        a = cf.parse_args(["--domain", "t.example.com", "--phone",
                           "--ports", "all", "--sample", "300"])
        self.assertEqual(a.sample, 300)
        self.assertIsNone(a.sample_adjusted_from)
        # 手机只测 443 不下调
        a = cf.parse_args(["--domain", "t.example.com", "--phone",
                           "--ports", "443"])
        self.assertEqual(a.sample, 240)
        self.assertIsNone(a.sample_adjusted_from)
        # 手机默认六端口全测：自动下调抽样防发热
        a = cf.parse_args(["--domain", "t.example.com", "--phone"])
        self.assertEqual(a.ports, cf.CF_HTTPS_PORTS)
        self.assertEqual(a.sample, 40)
        self.assertEqual(a.sample_adjusted_from, 240)

    def test_report_ranking_with_ports(self):
        rows = [
            {"ip": "104.16.3.1", "port": 443, "colo": "NRT",
             "latency_ms": 80, "speed_mbps": 50},
            {"ip": "104.16.3.1", "port": 8443, "colo": "NRT",
             "latency_ms": 70, "speed_mbps": 90},
            {"ip": "104.16.3.2", "port": 2053, "colo": "HKG",
             "latency_ms": 45, "speed_mbps": 100},
        ]
        md = cf.build_report(rows, ["jp", "tw"], 3, "电信", "t.example.com",
                             ports=[443, 2053, 8443])
        self.assertIn("测速端口：443,2053,8443", md)
        self.assertIn("| IP:端口 |", md)
        # 一行一个 IP:端口：同 IP 两端口各占一行，延迟低的 8443 在前，无备注列
        self.assertIn("104.16.3.1:8443", md)
        self.assertIn("104.16.3.1:443", md)
        self.assertLess(md.index("104.16.3.1:8443"), md.index("104.16.3.1:443"))
        self.assertNotIn("备注", md)
        self.assertNotIn("同 IP 其它端口", md)
        # 落点分布按组合计数：日本 2 个组合
        self.assertIn("落点分布（确认落点 3 个组合）", md)
        self.assertIn("| 日本 | 2 | NRT 2 |", md)
        # 备选带端口与实际地区
        self.assertIn("| 104.16.3.2:2053 | HKG | 香港 | 45 | 100.0 |", md)
        self.assertIn("改后端口：<测出的端口>", md)

    def test_speed_targets_dedupe_by_combo(self):
        rows = [
            {"ip": "104.16.4.1", "port": 443, "colo": "NRT",
             "latency_ms": 80, "speed_mbps": None},
            {"ip": "104.16.4.1", "port": 8443, "colo": "NRT",
             "latency_ms": 70, "speed_mbps": None},
        ]
        targets = cf.select_speed_targets(rows, ["jp"], 3)
        self.assertEqual(len(targets), 2)  # 同 IP 不同端口不去重


class TestRankRows(unittest.TestCase):
    def wen_japan(self):
        # Wen 实测形态：日本同一 IP 六个端口 + 另一个日本 IP + 新加坡
        rows = [
            {"ip": "172.64.53.190", "port": 2053, "colo": "NRT",
             "latency_ms": 55, "speed_mbps": 47.9},
            {"ip": "172.64.53.190", "port": 2083, "colo": "NRT",
             "latency_ms": 77, "speed_mbps": 46.2},
            {"ip": "172.64.53.190", "port": 8443, "colo": "NRT",
             "latency_ms": 42, "speed_mbps": 27.6},
            {"ip": "172.64.53.190", "port": 2096, "colo": "NRT",
             "latency_ms": 42, "speed_mbps": 27.0},
            {"ip": "172.64.53.190", "port": 2087, "colo": "NRT",
             "latency_ms": 78, "speed_mbps": 23.3},
            {"ip": "172.64.53.190", "port": 443, "colo": "NRT",
             "latency_ms": 45, "speed_mbps": 10.3},
            {"ip": "104.16.9.9", "port": 443, "colo": "NRT",
             "latency_ms": 60, "speed_mbps": 30.0},
            {"ip": "162.159.17.0", "port": 8443, "colo": "SIN",
             "latency_ms": 72, "speed_mbps": 27.8},
        ]
        return rows

    def test_region_ranking_one_row_per_combo(self):
        md = cf.build_report(self.wen_japan(), ["jp"], 5, "电信",
                             "et.example.io", ports=[443, 2053, 2083, 2087, 2096, 8443])
        jp = md.split("## 日本")[1].split("##")[0]
        # keep=5 指保留行数：一行一个 IP:端口，同 IP 不同端口各占一行
        # 延迟序：8443(42) 2096(42,速度略低) 443(45) 2053(55) 104.16.9.9(60)
        self.assertEqual(jp.count("172.64.53.190"), 4)
        order = ["172.64.53.190:8443", "172.64.53.190:2096",
                 "172.64.53.190:443", "172.64.53.190:2053", "104.16.9.9:443"]
        self.assertEqual([jp.index(x) for x in order],
                         sorted(jp.index(x) for x in order))
        self.assertNotIn("备注", jp)
        self.assertNotIn("同 IP 其它端口", jp)

    def test_rank_rows_latency_then_speed(self):
        rows = [
            {"ip": "1.1.1.1", "port": 443, "colo": "NRT",
             "latency_ms": 40, "speed_mbps": None},
            {"ip": "1.1.1.1", "port": 8443, "colo": "NRT",
             "latency_ms": 90, "speed_mbps": 20},
            {"ip": "1.1.1.1", "port": 2053, "colo": "NRT",
             "latency_ms": 50, "speed_mbps": 20},
            {"ip": "2.2.2.2", "port": 443, "colo": "NRT",
             "latency_ms": 50, "speed_mbps": 80},
        ]
        ranked = cf.rank_rows(rows)
        # 延迟低者前（无测速的 40ms 也排第一）；延迟相同速度高者前
        self.assertEqual([(r["ip"], r["port"]) for r in ranked],
                         [("1.1.1.1", 443), ("2.2.2.2", 443),
                          ("1.1.1.1", 2053), ("1.1.1.1", 8443)])
        self.assertEqual(len(cf.rank_rows(rows, keep=2)), 2)  # keep 指行数

    def test_fallback_one_row_per_combo(self):
        md = cf.build_report(self.wen_japan(), ["tw"], 3, "电信",
                             "et.example.io")
        fb = md.split("备选（")[1].split("##")[0]
        # keep=3 指 3 行：全场延迟最低三行是同 IP 的 8443/2096/443
        self.assertEqual(fb.count("172.64.53.190"), 3)
        order = ["172.64.53.190:8443", "172.64.53.190:2096",
                 "172.64.53.190:443"]
        self.assertEqual([fb.index(x) for x in order],
                         sorted(fb.index(x) for x in order))
        self.assertNotIn("备注", fb)
        self.assertNotIn("同 IP 其它端口", fb)

    def test_speed_targets_lowest_latency_combos(self):
        rows = [{"ip": "172.64.53.190", "port": p, "colo": "NRT",
                 "latency_ms": 40 + i, "speed_mbps": None}
                for i, p in enumerate([443, 2053, 2083, 2087, 2096, 8443])]
        rows += [{"ip": "104.16.9.%d" % i, "port": 443, "colo": "NRT",
                  "latency_ms": 60 + i, "speed_mbps": None}
                 for i in range(6)]
        targets = cf.select_speed_targets(rows, ["jp"], 3)
        ips = [r["ip"] for r in targets]
        # 候选名额 keep*2=6，按延迟取组合：同 IP 六端口延迟最低，全进候选
        self.assertEqual(len(ips), 6)
        self.assertEqual(ips.count("172.64.53.190"), 6)


class TestVersion(unittest.TestCase):
    def test_version_flag(self):
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            with self.assertRaises(SystemExit) as cm:
                cf.parse_args(["--version"])
        self.assertEqual(cm.exception.code, 0)
        self.assertEqual(out.getvalue().strip(),
                         "edgeIP-forge cf-best %s" % cf.__version__)

    def test_report_header_has_version(self):
        rows = [{"ip": "104.16.5.1", "port": 443, "colo": "NRT",
                 "latency_ms": 80, "speed_mbps": 50}]
        md = cf.build_report(rows, ["jp"], 3, "电信", "t.example.com",
                             ports=[443])
        self.assertIn("- 脚本版本：edgeIP-forge cf-best %s" % cf.__version__, md)


class TestReportOutputPath(unittest.TestCase):
    """报告默认存 cf-best-reports/（自动创建）；--output 尊重用户路径。"""

    def test_default_path_in_reports_dir(self):
        import datetime
        now = datetime.datetime(2026, 12, 24, 15, 5, 23)
        self.assertEqual(
            cf.default_report_path(now),
            "cf-best-reports/cf-best-report-20261224-150523.md")

    def test_prepare_creates_default_dir(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            old = os.getcwd()
            os.chdir(td)
            try:
                path = cf.prepare_output_path()
                self.assertTrue(path.startswith("cf-best-reports/"))
                self.assertTrue(os.path.isdir("cf-best-reports"))
                # 再跑一次目录已存在不报错
                self.assertTrue(
                    cf.prepare_output_path().startswith("cf-best-reports/"))
            finally:
                os.chdir(old)

    def test_explicit_output_respected_and_parent_created(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            target = os.path.join(td, "my", "nested", "report.md")
            self.assertEqual(cf.prepare_output_path(target), target)
            self.assertTrue(os.path.isdir(os.path.dirname(target)))
            # 显式指定当前目录文件名时不建 cf-best-reports
            old = os.getcwd()
            os.chdir(td)
            try:
                self.assertEqual(cf.prepare_output_path("here.md"), "here.md")
                self.assertFalse(os.path.exists("cf-best-reports"))
            finally:
                os.chdir(old)


class TestDocsCopiesInSync(unittest.TestCase):
    """docs/ 是 Pages 站点根，edge.weibreeze.com/cf-best.py 与 /relay.sh
    直接供 docs/ 下副本原文；副本必须与 scripts/ 原件逐字节一致，防漂移。"""

    def test_copies_match_scripts(self):
        root = os.path.join(os.path.dirname(__file__), "..")
        for name in ("cf-best.py", "relay.sh"):
            with open(os.path.join(root, "scripts", name), "rb") as f:
                original = f.read()
            with open(os.path.join(root, "docs", name), "rb") as f:
                copy = f.read()
            self.assertEqual(copy, original,
                             "docs/%s 与 scripts/%s 不一致，改脚本后记得同步副本"
                             % (name, name))


if __name__ == "__main__":
    unittest.main()
