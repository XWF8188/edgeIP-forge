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
        # 日本内按速度降序：KIX 90Mbps 排在 NRT 50Mbps 前
        self.assertLess(md.index("104.16.1.2"), md.index("104.16.1.1"))

    def test_manual_replace_instructions(self):
        md = cf.build_report(self.fake(), ["jp"], 3, "联通", "t.example.com")
        self.assertIn("怎么用这份名单", md)
        self.assertIn("改前地址：t.example.com", md)
        self.assertIn("改后地址：<优选 IP>", md)
        self.assertIn("SNI / Host：改前改后都是 t.example.com", md)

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
        a = cf.parse_args(["--domain", "t.example.com", "--phone"])
        self.assertTrue(a.phone)
        self.assertEqual((a.sample, a.trace_limit, a.workers,
                          a.speed_bytes, a.ping_count),
                         (240, 60, 24, 2_000_000, 6))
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
        self.assertNotIn("怎么用这份名单", compact)
        self.assertLess(len(compact), len(full))


if __name__ == "__main__":
    unittest.main()
