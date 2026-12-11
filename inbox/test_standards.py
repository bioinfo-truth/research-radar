"""Verify the public standards navigation through the offline inbox."""

import re
import unittest
from html import unescape
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import ProxyHandler, build_opener

from .test_classification import offline_inbox


class StandardsTest(unittest.TestCase):
    def test_home_sidebar_leads_to_the_official_standard(self):
        browser = build_opener(ProxyHandler({}))
        with TemporaryDirectory() as directory, offline_inbox(Path(directory) / "inbox.sqlite3") as base:
            def get(path):
                with browser.open(base + path, timeout=5) as response:
                    self.assertEqual(response.status, 200)
                    return response.read().decode()

            home = get("/")
            sidebar = re.search(r'<nav class="panel" aria-label="收件箱板块">(.*?)</nav>', home, re.S)[1]
            self.assertIn('href="#overview-title">我的研究课题</a>', sidebar)
            index = get(re.search(r'href="([^"]+)">标准</a>', sidebar)[1])
            direction = get(re.search(r'href="([^"]+)">粪菌移植相关</a>', index)[1])
            path = re.search(r'href="([^"]+)">GB/T 41910-2022', direction)[1]
            detail = get(path)
            for expected in (
                "洗涤粪菌质量控制和粪菌样本分级", "GB/T 41910-2022", "现行",
                "国家市场监督管理总局、国家标准化管理委员会", "发布日期", "实施日期", "核对日期", "2026-12-11",
                "https://openstd.samr.gov.cn/bzgk/std/newGbInfo?hcno=FE0C66561094B162C613B00CC233FB94",
                "20213264-T-469（已发布为 GB/T 41910-2022）",
                "https://std.samr.gov.cn/gb/search/gbDetailed?mode=plan&id=YQeTonu%2FIAA%3D",
            ):
                self.assertIn(expected, unescape(detail))
            self.assertEqual(detail.count('<time datetime="2022-10-12">2022-10-12</time>'), 2)
            self.assertIn('href="/">返回收件箱</a>', detail)
            self.assertNotIn("<form", detail)
            with self.assertRaises(HTTPError) as error:
                get(path + "/other")
            with error.exception as response:
                self.assertEqual(response.code, 404)
