import io
import os
import random
import re
import sys
import tempfile
import threading
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from unittest import mock

import openpyxl
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gui import build_category_choices, classify_log_line  # noqa: E402
from rlb.bilibili import BilibiliBot  # noqa: E402
from rlb.browser import page_fetch  # noqa: E402
from rlb.config import load_config  # noqa: E402
from rlb.evidence import annotate_comment_box, compose_evidence  # noqa: E402
from rlb.store import Store  # noqa: E402
from rlb.util import (  # noqa: E402
    extract_cn_time_str,
    extract_work_id,
    interruptible_sleep,
    now_ts,
    parse_cn_time,
    today_str,
)
from rlb.zhihu import ZhihuBot, _normalize_zhihu_next_url  # noqa: E402


class TestUtil(unittest.TestCase):
    def test_extract_and_parse_cn_time(self):
        ref = 1700000000  # 2023-11-15 06:13:20 +08:00
        samples = [
            ("张三 发布于 2026-12-16 14:30", "2026-12-16 14:30"),
            ("3分钟前 · 来自广东", "3分钟前"),
            ("2 小时前", "2 小时前"),
            ("5天前", "5天前"),
            ("昨天 09:15", "昨天 09:15"),
            ("刚刚", "刚刚"),
            ("今天 08:05", "今天 08:05"),
            ("45秒前", "45秒前"),
            ("11-10 12:30", "11-10 12:30"),
        ]
        for text, expected in samples:
            got = extract_cn_time_str(text)
            self.assertEqual(got, expected, msg=text)
            ts = parse_cn_time(got, ref_ts=ref)
            self.assertIsInstance(ts, int, msg=text)
            self.assertGreater(ts, 0, msg=text)

        self.assertEqual(parse_cn_time("45秒前", ref_ts=ref), ref - 45)
        self.assertEqual(parse_cn_time("刚刚", ref_ts=ref), ref - 10)
        self.assertEqual(extract_cn_time_str("没有时间"), "")

    def test_interruptible_sleep_wakes_immediately(self):
        ev = threading.Event()
        ev.set()
        self.assertTrue(interruptible_sleep(5.0, stop_event=ev))

    def test_extract_work_id(self):
        self.assertEqual(
            extract_work_id("bilibili", "https://www.bilibili.com/video/BV1xx411c7mD/?spm=1"),
            "BV1xx411c7mD",
        )
        self.assertEqual(
            extract_work_id("zhihu", "https://www.zhihu.com/question/123/answer/456789"),
            "answer_456789",
        )
        self.assertEqual(
            extract_work_id("zhihu", "https://zhuanlan.zhihu.com/p/998877"),
            "article_998877",
        )
        self.assertEqual(extract_work_id("zhihu", "https://example.com/bad"), "")


class TestEvidence(unittest.TestCase):
    def _blank_png(self, w=800, h=600, color=(245, 245, 245)):
        im = Image.new("RGB", (w, h), color)
        buf = io.BytesIO()
        im.save(buf, "PNG")
        return buf.getvalue()

    def test_annotate_comment_box_draws_red_border_and_clamps(self):
        raw = self._blank_png(800, 600)
        box = {"x": 100, "y": 150, "width": 300, "height": 80, "vw": 800, "vh": 600, "dpr": 1}
        out = annotate_comment_box(raw, box)
        im = Image.open(io.BytesIO(out)).convert("RGB")
        # Top border center should be reddish (padding=10 => y0=140, x=250)
        r, g, b = im.getpixel((250, 140))
        self.assertGreater(r, 180)
        self.assertLess(g, 100)
        self.assertLess(b, 100)
        # Far outside pixel remains untouched
        self.assertEqual(im.getpixel((10, 10)), (245, 245, 245))

        # Clamp out-of-bounds box safely
        oob = {"x": -20, "y": -10, "width": 900, "height": 700, "vw": 800, "vh": 600, "dpr": 1}
        out_oob = annotate_comment_box(raw, oob)
        self.assertEqual(Image.open(io.BytesIO(out_oob)).size, (800, 600))

        # None box passes through unchanged
        self.assertEqual(annotate_comment_box(raw, None), raw)

    def test_compose_evidence_empty_returns_none_and_stacks_valid(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "ev.png"
            self.assertIsNone(compose_evidence(out, [], []))
            self.assertFalse(out.exists())

            p1 = self._blank_png(1440, 200, (255, 255, 255))
            p2 = self._blank_png(1440, 300, (240, 240, 240))
            res = compose_evidence(out, [], [p1, p2], width=1440)
            self.assertEqual(res, out)
            self.assertTrue(out.exists())
            with Image.open(out) as im:
                self.assertEqual(im.size, (1440, 508))


class TestStore(unittest.TestCase):
    def _sample_rec(self, wid="BV1ab411c7mD", cid="1001", shot_path="test.png"):
        day = today_str()
        return {
            "platform": "bilibili",
            "work_id": wid,
            "work_url": f"https://www.bilibili.com/video/{wid}/",
            "work_title": "测试标题",
            "author_name": "测试作者",
            "author_id": "123",
            "pub_ts": 1700000000,
            "category": "c1_wangtui",
            "keyword": "网盘拉新教程",
            "target_comment_id": "",
            "target_comment_author": "",
            "target_comment_text": "",
            "comment_text": "测试评论内容",
            "template_name": "c1_a",
            "comment_id": cid,
            "comment_ts": 1700000100,
            "screenshot": str(shot_path),
            "recency_proof": "{}",
            "status": "posted",
            "day": day,
            "created_at": "2026-12-16 12:00:00",
        }

    def _verify_dispimg_extract(self, xlsx_path, expected_count):
        wb_f = openpyxl.load_workbook(xlsx_path, data_only=False)
        wb_v = openpyxl.load_workbook(xlsx_path, data_only=True)
        try:
            ws_f = wb_f["Sheet1"]
            ws_v = wb_v["Sheet1"]
            formulas = [ws_f.cell(row=r, column=3).value for r in range(2, ws_f.max_row + 1)]
            cached = [ws_v.cell(row=r, column=3).value for r in range(2, ws_v.max_row + 1)]
        finally:
            wb_f.close()
            wb_v.close()

        self.assertEqual(len(formulas), expected_count)
        for fval, cval in zip(formulas, cached):
            self.assertIn('_xlfn.DISPIMG("ID_', str(fval))
            self.assertIn('=DISPIMG("ID_', str(cval))

        with zipfile.ZipFile(xlsx_path, "r") as z:
            names = set(z.namelist())
            self.assertIn("xl/cellimages.xml", names)
            self.assertIn("xl/_rels/cellimages.xml.rels", names)
            ct_xml = z.read("[Content_Types].xml").decode("utf-8")
            self.assertIn("/xl/cellimages.xml", ct_xml)
            wb_rels = z.read("xl/_rels/workbook.xml.rels").decode("utf-8")
            self.assertIn("cellimages.xml", wb_rels)

            ns = {
                "xdr": "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing",
                "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
                "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
            }
            ci_root = ET.fromstring(z.read("xl/cellimages.xml"))
            rels_root = ET.fromstring(z.read("xl/_rels/cellimages.xml.rels"))
            rid_to_target = {rel.attrib["Id"]: rel.attrib["Target"] for rel in rels_root}
            id_to_bytes = {}
            for pic in ci_root.findall(".//xdr:pic", ns):
                cnv = pic.find(".//xdr:cNvPr", ns)
                blip = pic.find(".//a:blip", ns)
                rid = blip.attrib[f"{{{ns['r']}}}embed"]
                target = rid_to_target[rid]
                media_path = target if target.startswith("xl/") else f"xl/{target.lstrip('/')}"
                id_to_bytes[cnv.attrib["name"]] = z.read(media_path)

            extracted = []
            for fval in formulas:
                m = re.search(r'"(ID_[^"]+)"', str(fval))
                self.assertIsNotNone(m)
                extracted.append(id_to_bytes[m.group(1)])
            return extracted

    def test_add_comment_upsert_and_per_platform_sheet1_export(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = load_config()
            cfg["paths"]["db"] = Path(td) / "state.db"
            cfg["paths"]["manifest_dir"] = Path(td) / "manifests"
            shot1 = Path(td) / "shot1.png"
            shot2 = Path(td) / "shot2.png"
            shot3 = Path(td) / "shot3.png"
            Image.new("RGB", (600, 800), (240, 245, 250)).save(shot1, "PNG")
            Image.new("RGB", (600, 800), (250, 240, 245)).save(shot2, "PNG")
            Image.new("RGB", (600, 800), (240, 250, 245)).save(shot3, "PNG")

            store = Store.from_config(cfg)
            try:
                self.assertEqual(store.reporter_for("bilibili"), "冰岛")
                self.assertEqual(store.reporter_for("zhihu"), "谭斌")

                row1_id = store.add_comment(self._sample_rec("BV1ab411c7mD", "1001", shot1))
                self.assertIsInstance(row1_id, int)
                self.assertGreater(row1_id, 0)
                # Upsert same work_id should not raise IntegrityError
                store.add_comment(self._sample_rec("BV1ab411c7mD", "1001", shot1))
                store.add_comment(self._sample_rec("BV1cd411c7mE", "1002", shot2))
                zh_rec = self._sample_rec("answer_999", "2001", shot3)
                zh_rec["platform"] = "zhihu"
                zh_rec["work_url"] = "https://www.zhihu.com/question/1/answer/999"
                store.add_comment(zh_rec)
                self.assertTrue(store.block_work("bilibili", "BV1blocktest01"))
                self.assertFalse(store.block_work("bilibili", "BV1blocktest01"))
                self.assertEqual(store.count_total("bilibili"), 2)
                self.assertEqual(store.count_total("zhihu"), 1)

                day = today_str()
                paths = store.export_manifests(day)
                self.assertEqual(len(paths), 2)
                b_xlsx = Path(td) / "manifests" / f"回填清单_B站_{day}.xlsx"
                z_xlsx = Path(td) / "manifests" / f"回填清单_知乎_{day}.xlsx"
                self.assertEqual(paths, [b_xlsx, z_xlsx])
                self.assertTrue(b_xlsx.exists() and z_xlsx.exists())

                wb_b = openpyxl.load_workbook(b_xlsx)
                try:
                    self.assertIn("Sheet1", wb_b.sheetnames)
                    ws_b = wb_b["Sheet1"]
                    headers = [ws_b.cell(row=1, column=i).value for i in range(1, ws_b.max_column + 1)]
                    self.assertEqual(
                        headers,
                        ["报备唯一标识(姓名)", "作品链接", "评论截图", "评论日期"],
                    )
                    self.assertEqual(ws_b.max_row, 3)
                    self.assertEqual(ws_b.cell(row=2, column=1).value, "冰岛")
                    self.assertEqual(ws_b.cell(row=3, column=1).value, "冰岛")
                    self.assertEqual(ws_b.cell(row=2, column=4).value, "2023-11-15")
                    self.assertEqual(len(ws_b._images), 2)
                    self.assertEqual(ws_b._images[0]._data(), shot1.read_bytes())
                    self.assertEqual(ws_b._images[1]._data(), shot2.read_bytes())
                finally:
                    wb_b.close()

                with zipfile.ZipFile(b_xlsx, "r") as zb:
                    self.assertNotIn("xl/cellimages.xml", zb.namelist())
                    drw_b = zb.read("xl/drawings/drawing1.xml").decode("utf-8")
                    self.assertIn("oneCellAnchor", drw_b)
                    self.assertNotIn("twoCellAnchor", drw_b)

                wb_z = openpyxl.load_workbook(z_xlsx)
                try:
                    ws_z = wb_z["Sheet1"]
                    self.assertEqual(ws_z.max_row, 2)
                    self.assertEqual(ws_z.cell(row=2, column=1).value, "谭斌")
                    self.assertEqual(
                        ws_z.cell(row=2, column=2).value,
                        "https://www.zhihu.com/question/1/answer/999",
                    )
                    self.assertEqual(len(ws_z._images), 1)
                    self.assertEqual(ws_z._images[0]._data(), shot3.read_bytes())
                finally:
                    wb_z.close()

                with zipfile.ZipFile(z_xlsx, "r") as zz:
                    self.assertNotIn("xl/cellimages.xml", zz.namelist())
                    drw_z = zz.read("xl/drawings/drawing1.xml").decode("utf-8")
                    self.assertIn("oneCellAnchor", drw_z)
                    self.assertNotIn("twoCellAnchor", drw_z)

                # Test two_cell anchor mode uses twoCellAnchor in drawing1.xml
                store.image_mode = "two_cell"
                tc_path = store.export_manifest(day, platform="zhihu")
                with zipfile.ZipFile(tc_path, "r") as ztc:
                    drw = ztc.read("xl/drawings/drawing1.xml").decode("utf-8")
                    self.assertIn("twoCellAnchor", drw)
                    self.assertNotIn("oneCellAnchor", drw)

                # Test optional WPS/Tencent Docs DISPIMG cell mode
                store.image_mode = "cell"
                cell_b = store.export_manifest(day, platform="bilibili")
                b_imgs = self._verify_dispimg_extract(cell_b, 2)
                self.assertEqual(b_imgs[0], shot1.read_bytes())
                self.assertEqual(b_imgs[1], shot2.read_bytes())
                store.image_mode = "one_cell"

                # PermissionError on os.replace should fall back to 回填清单_B站_<day>_最新.xlsx
                with mock.patch("rlb.store.os.replace", side_effect=[PermissionError("locked"), None]):
                    fb = store.export_manifest(day, platform="bilibili")
                self.assertTrue(str(fb).endswith(f"回填清单_B站_{day}_最新.xlsx"))

                # next_manifest_seq should be independent per platform
                self.assertEqual(store.next_manifest_seq(day, "bilibili", "BV1ab411c7mD"), 1)
                self.assertEqual(store.next_manifest_seq(day, "bilibili", "BV1cd411c7mE"), 2)
                self.assertEqual(store.next_manifest_seq(day, "bilibili", "BV1new411c7mF"), 3)
                self.assertEqual(store.next_manifest_seq(day, "zhihu", "answer_999"), 1)
                self.assertEqual(store.next_manifest_seq(day, "zhihu", "answer_1000"), 2)
            finally:
                store.close()


class TestBots(unittest.TestCase):
    def test_bilibili_reply_sort_and_fallback(self):
        cfg = load_config()
        with tempfile.TemporaryDirectory() as td:
            store = Store(Path(td) / "s.db", Path(td) / "m")
            try:
                bot = BilibiliBot(cfg, store, dry_run=True)
                calls = []

                def fake_api(path, method="GET", form=None):
                    calls.append(path)
                    if "/x/v2/reply/main" in path:
                        return {
                            "json": {
                                "code": 0,
                                "data": {
                                    "replies": [
                                        {
                                            "rpid": 11,
                                            "ctime": 1700000100,
                                            "content": {"message": "hello"},
                                            "member": {"uname": "u1", "mid": 1},
                                        }
                                    ],
                                    "cursor": {"is_end": True, "next": 0},
                                },
                            }
                        }
                    return {"json": {"code": 0, "data": {"replies": []}}}

                bot._api = fake_api
                reps = bot._all_replies(999, pages=1)
                self.assertEqual(len(reps), 1)
                self.assertEqual(len(calls), 1)
                self.assertIn("mode=2", calls[0])

                # When main returns empty, fallback to classic with sort=0
                calls.clear()

                def fake_api_fallback(path, method="GET", form=None):
                    calls.append(path)
                    if "/x/v2/reply?" in path:
                        return {
                            "json": {
                                "code": 0,
                                "data": {
                                    "replies": [
                                        {
                                            "rpid": 22,
                                            "ctime": 1700000200,
                                            "content": {"message": "world"},
                                            "member": {"uname": "u2", "mid": 2},
                                        }
                                    ]
                                },
                            }
                        }
                    return {"json": {"code": 0, "data": {"replies": []}}}

                bot._api = fake_api_fallback
                reps2 = bot._all_replies(999, pages=1)
                self.assertEqual(len(reps2), 1)
                self.assertTrue(any("mode=2" in c for c in calls))
                self.assertTrue(any("sort=0" in c for c in calls))
            finally:
                store.close()

    def test_bilibili_capture_evidence_scrolls_to_top_not_h1_start(self):
        cfg = load_config()
        with tempfile.TemporaryDirectory() as td:
            cfg["paths"]["evidence_dir"] = td
            store = Store(Path(td) / "s.db", Path(td) / "m")
            try:
                bot = BilibiliBot(cfg, store, dry_run=True)
                eval_scripts = []
                blank = Image.new("RGB", (1440, 200), (255, 255, 255))
                buf = io.BytesIO()
                blank.save(buf, "PNG")
                png_bytes = buf.getvalue()

                class FakeLoc:
                    def __init__(self, visible=False):
                        self._visible = visible
                        self.first = self

                    def count(self):
                        return 1 if self._visible else 0

                    def is_visible(self):
                        return self._visible

                    def wait_for(self, **kwargs):
                        return None

                    def scroll_into_view_if_needed(self, **kwargs):
                        return None

                    def click(self, **kwargs):
                        return None

                    def evaluate(self, script, *args):
                        eval_scripts.append(script)
                        if "getBoundingClientRect" in script:
                            return {"x": 50, "y": 100, "width": 500, "height": 90, "vw": 1440, "vh": 1000, "dpr": 1}
                        return None

                class FakeMouse:
                    def wheel(self, dx, dy):
                        return None

                class FakePage:
                    def __init__(self):
                        self.mouse = FakeMouse()

                    def goto(self, *args, **kwargs):
                        self.url = args[0]
                        return None

                    def wait_for_timeout(self, ms):
                        return None

                    def evaluate(self, script, *args):
                        eval_scripts.append(script)
                        return None

                    def locator(self, sel):
                        return FakeLoc(visible=True)

                    def get_by_text(self, text, exact=False):
                        # Return visible when looking for our comment text so loop terminates quickly
                        return FakeLoc(visible=(text != "最新"))

                    def screenshot(self):
                        return png_bytes

                    def close(self):
                        return None

                bot._new_page = lambda: FakePage()
                info = {"work_id": "BV1nyUAzSEvJ", "url": "https://www.bilibili.com/video/BV1nyUAzSEvJ/"}
                bot._capture_comment = mock.Mock(return_value=png_bytes)
                record = {"comment_text": "测试评论内容足够长用来截断"}
                out = bot.capture_evidence(info, record, None)
                self.assertIsNotNone(out)
                self.assertTrue(Path(out).exists())
                self.assertEqual(Path(out).name, f"{today_str()}_01_bilibili_BV1nyUAzSEvJ.png")
                self.assertFalse(any("scrollIntoView({block: 'start'})" in s for s in eval_scripts))
                self.assertTrue(any("window.scrollTo" in s for s in eval_scripts))
            finally:
                store.close()

    def test_zhihu_next_url_and_cursor_pagination(self):
        self.assertEqual(
            _normalize_zhihu_next_url("/api/v4/comment_v5/answers/1/root_comment?offset=abc"),
            "https://www.zhihu.com/api/v4/comment_v5/answers/1/root_comment?offset=abc",
        )
        self.assertEqual(
            _normalize_zhihu_next_url("https://api.zhihu.com/comment_v5/answers/1/root_comment?offset=xyz"),
            "https://www.zhihu.com/api/v4/comment_v5/answers/1/root_comment?offset=xyz",
        )
        self.assertEqual(
            _normalize_zhihu_next_url("http://www.zhihu.com/api/v4/comment_v5/answers/1/root_comment?offset=k"),
            "https://www.zhihu.com/api/v4/comment_v5/answers/1/root_comment?offset=k",
        )

        cfg = load_config()
        with tempfile.TemporaryDirectory() as td:
            store = Store(Path(td) / "s.db", Path(td) / "m")
            try:
                bot = ZhihuBot(cfg, store, dry_run=True)
                bot._api_origin = lambda: object()
                fetched = []

                def fake_fetch(page, url, method="GET", form=None, headers=None):
                    fetched.append(url)
                    if "offset=cursor2" in url:
                        return {
                            "json": {
                                "data": [
                                    {
                                        "id": "200",
                                        "content": "page2",
                                        "created_time": 1700000200,
                                        "author": {"name": "b", "url_token": "b"},
                                    }
                                ],
                                "paging": {"is_end": True, "next": ""},
                            }
                        }
                    return {
                        "json": {
                            "data": [
                                {
                                    "id": "100",
                                    "content": "page1",
                                    "created_time": 1700000100,
                                    "author": {"name": "a", "url_token": "a"},
                                    "child_comments": [
                                        {
                                            "id": "101",
                                            "content": "child1",
                                            "created_time": 1700000150,
                                            "author": {"name": "c", "url_token": "c"},
                                        }
                                    ],
                                }
                            ],
                            "paging": {
                                "is_end": False,
                                "next": "https://api.zhihu.com/comment_v5/answers/1/root_comment?offset=cursor2",
                            },
                        }
                    }

                with mock.patch("rlb.zhihu.page_fetch", side_effect=fake_fetch):
                    comments = bot.fetch_comments("answer", "1", pages=2)
                self.assertEqual([c["id"] for c in comments], ["100", "101", "200"])
                self.assertEqual(len(fetched), 2)
                self.assertIn("https://www.zhihu.com/api/v4/comment_v5/answers/1/root_comment?offset=cursor2", fetched[1])
            finally:
                store.close()

    def test_zhihu_post_comment_uses_json_body_and_page_fetch(self):
        class FakePage:
            def __init__(self):
                self.calls = []

            def evaluate(self, script, payload):
                self.calls.append(payload)
                return {"status": 200, "json": {"data": {"id": "555", "created_time": 1700000300}}, "text": None}

        fp = FakePage()
        res_pf = page_fetch(fp, "https://www.zhihu.com/test", method="POST", json_body={"content": "hi"})
        self.assertEqual(res_pf["status"], 200)
        self.assertEqual(fp.calls[0]["json_body"], {"content": "hi"})
        self.assertIsNone(fp.calls[0]["form"])

        cfg = load_config()
        with tempfile.TemporaryDirectory() as td:
            store = Store(Path(td) / "s.db", Path(td) / "m")
            try:
                bot = ZhihuBot(cfg, store, dry_run=True)
                bot._api_origin = lambda: object()
                bot.csrf = "xsrf123"
                captured = []

                def fake_pf(page, url, method="GET", form=None, headers=None, json_body=None):
                    captured.append((url, method, form, json_body, headers))
                    return {"status": 200, "json": {"data": {"id": "777", "created_time": 1700000400}}, "text": None}

                with mock.patch("rlb.zhihu.page_fetch", side_effect=fake_pf):
                    r1 = bot.post_comment("article", "2111042253779161545", "测试评论")
                    r2 = bot.post_comment("answer", "99", "回复内容", parent_id="888")

                self.assertTrue(r1["ok"])
                self.assertEqual(r1["comment_id"], "777")
                self.assertIsNone(captured[0][2])
                self.assertEqual(captured[0][3], {"content": "测试评论", "comment_id": "0"})
                self.assertTrue(r2["ok"])
                self.assertEqual(captured[1][3], {"content": "回复内容", "comment_id": "0", "reply_comment_id": "888"})
            finally:
                store.close()


class TestDedupAndFreshness(unittest.TestCase):
    def _cfg(self, td):
        cfg = load_config()
        cfg["paths"]["db"] = Path(td) / "state.db"
        cfg["paths"]["evidence_dir"] = Path(td) / "evidence"
        cfg["paths"]["manifest_dir"] = Path(td) / "manifests"
        cfg["paths"]["log_dir"] = Path(td) / "logs"
        cfg["delay"] = {"min_sec": 0, "max_sec": 0, "page_min_sec": 0, "page_max_sec": 0}
        cfg["filter"]["keywords_per_run"] = 2
        cfg["filter"]["max_checks_per_category"] = 12
        cfg["filter"]["recheck_days"] = 3
        return cfg

    def test_keyword_pool_rotates_before_any_repeat(self):
        with tempfile.TemporaryDirectory() as td:
            store = Store.from_config(self._cfg(td))
            try:
                pool = ["k1", "k2", "k3", "k4", "k5", "k6"]
                rng = random.Random(7)
                first = store.pick_keywords("bilibili", "c1_wangtui", pool, 3, rng=rng)
                self.assertEqual(len(first), 3)
                for kw in first:
                    store.touch_keyword("bilibili", "c1_wangtui", kw)
                second = store.pick_keywords("bilibili", "c1_wangtui", pool, 3, rng=rng)
                self.assertEqual(len(second), 3)
                # 六词池、每轮三词：前两轮必须把整池走完，不能重复。
                self.assertEqual(set(first + second), set(pool))
                self.assertFalse(set(first) & set(second))
                for kw in second:
                    store.touch_keyword("bilibili", "c1_wangtui", kw)
                third = store.pick_keywords("bilibili", "c1_wangtui", pool, 3, rng=rng)
                self.assertEqual(set(third), set(first))
            finally:
                store.close()

    def test_recently_checked_respects_cooldown_window(self):
        with tempfile.TemporaryDirectory() as td:
            store = Store.from_config(self._cfg(td))
            try:
                store.mark_checked("bilibili", "BV1cool000001", "competitor")
                self.assertTrue(store.recently_checked("bilibili", "BV1cool000001", 3))
                self.assertFalse(store.recently_checked("bilibili", "BV1cool000001", 0))
                self.assertFalse(store.recently_checked("zhihu", "BV1cool000001", 3))
                old = now_ts() - 4 * 86400
                store.conn.execute(
                    "UPDATE checked_works SET checked_at=? WHERE work_id=?",
                    (old, "BV1cool000001"),
                )
                store.conn.commit()
                self.assertFalse(store.recently_checked("bilibili", "BV1cool000001", 3))
                # 再次标记会刷新时间与原因。
                store.mark_checked("bilibili", "BV1cool000001", "no_target")
                self.assertTrue(store.recently_checked("bilibili", "BV1cool000001", 3))
                row = store.conn.execute(
                    "SELECT reason FROM checked_works WHERE platform='bilibili' AND work_id=?",
                    ("BV1cool000001",),
                ).fetchone()
                self.assertEqual(row["reason"], "no_target")
            finally:
                store.close()

    def test_bilibili_run_category_rotates_keywords_across_runs(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = self._cfg(td)
            store = Store.from_config(cfg)
            try:
                bot = BilibiliBot(cfg, store, dry_run=False)
                bot.search = mock.Mock(return_value=[])
                with mock.patch("rlb.bilibili.human_delay", return_value=False):
                    bot.run_category("c4_tool", 2)
                    bot.run_category("c4_tool", 2)
                called = [c.args[0] for c in bot.search.call_args_list]
                pool = cfg["bilibili"]["categories"]["c4_tool"]["keywords"]
                self.assertEqual(len(called), 4)
                self.assertEqual(len(set(called)), 4)
                self.assertTrue(set(called).issubset(set(pool)))
                rows = store.conn.execute(
                    "SELECT keyword, runs FROM keyword_usage WHERE platform='bilibili' AND category='c4_tool'"
                ).fetchall()
                self.assertEqual({r["keyword"] for r in rows}, set(called))
                self.assertTrue(all(r["runs"] == 1 for r in rows))
            finally:
                store.close()

    def test_bilibili_skips_own_and_competitor_comments_then_cools_down(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = self._cfg(td)
            cfg["filter"]["keywords_per_run"] = 1
            store = Store.from_config(cfg)
            try:
                bot = BilibiliBot(cfg, store, dry_run=False)
                bot.uid = "42"
                now = now_ts()
                infos = {
                    "BV1own0000001": {
                        "work_id": "BV1own0000001", "aid": 1, "title": "网盘拉新教程分享",
                        "desc": "", "pubdate": now, "author_mid": "999", "author_name": "作者A",
                        "url": "https://www.bilibili.com/video/BV1own0000001/",
                    },
                    "BV1comp000001": {
                        "work_id": "BV1comp000001", "aid": 2, "title": "网盘拉新教程分享",
                        "desc": "", "pubdate": now, "author_mid": "998", "author_name": "作者B",
                        "url": "https://www.bilibili.com/video/BV1comp000001/",
                    },
                }
                replies = {
                    1: [{"id": "r1", "text": "普通评论", "ctime": now, "author": "我", "author_mid": "42", "root": ""}],
                    2: [{"id": "r2", "text": "想做任推帮的可以私我", "ctime": now, "author": "同行", "author_mid": "77", "root": ""}],
                }
                bot.get_video_info = mock.Mock(side_effect=lambda wid: infos[wid])
                bot._all_replies = mock.Mock(side_effect=lambda aid: replies[aid])
                bot.search = mock.Mock(
                    return_value=[
                        {"work_id": wid, "url": infos[wid]["url"], "title": infos[wid]["title"]}
                        for wid in infos
                    ]
                )
                with mock.patch("rlb.bilibili.human_delay", return_value=False):
                    first = bot.run_category("c1_wangtui", 2)
                    self.assertEqual(first, [])
                    self.assertEqual(bot.get_video_info.call_count, 2)
                    self.assertEqual(bot._all_replies.call_count, 2)
                    reasons = {
                        r["work_id"]: r["reason"]
                        for r in store.conn.execute("SELECT work_id, reason FROM checked_works")
                    }
                    self.assertEqual(
                        reasons,
                        {"BV1own0000001": "own_comment", "BV1comp000001": "competitor"},
                    )
                    # 第二轮：两个作品都在冷却期且未入库，应在取详情/评论前直接跳过。
                    second = bot.run_category("c1_wangtui", 2)
                    self.assertEqual(second, [])
                    self.assertEqual(bot.get_video_info.call_count, 2)
                    self.assertEqual(bot._all_replies.call_count, 2)
                self.assertEqual(bot.search.call_count, 2)
                self.assertNotEqual(bot.search.call_args_list[0].args[0], bot.search.call_args_list[1].args[0])
            finally:
                store.close()

    def test_bilibili_post_records_actual_rotated_keyword(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = self._cfg(td)
            cfg["filter"]["keywords_per_run"] = 1
            cfg["filter"]["active_days"] = 100000
            store = Store.from_config(cfg)
            try:
                bot = BilibiliBot(cfg, store, dry_run=False)
                bot.uid = "42"
                now = now_ts()
                info = {
                    "work_id": "BV1new0000001", "aid": 88, "title": "网盘拉新教程分享",
                    "desc": "分享实操经验", "pubdate": now, "author_mid": "999",
                    "author_name": "作者A", "url": "https://www.bilibili.com/video/BV1new0000001/",
                }
                bot.search = mock.Mock(
                    return_value=[{"work_id": info["work_id"], "url": info["url"], "title": info["title"]}]
                )
                bot.get_video_info = mock.Mock(return_value=info)
                bot._all_replies = mock.Mock(return_value=[])
                bot.check_author_topic = mock.Mock(return_value=True)
                bot.post_comment = mock.Mock(
                    return_value={"ok": True, "comment_id": "777", "ctime": now}
                )
                bot.verify_posted = mock.Mock(return_value={"id": "777", "ctime": now})
                bot.capture_evidence = mock.Mock(return_value="verified.png")
                with mock.patch("rlb.bilibili.human_delay", return_value=False), mock.patch.object(
                    store, "export_manifest"
                ):
                    recs = bot.run_category("c1_wangtui", 1)
                used_keyword = bot.search.call_args.args[0]
                self.assertEqual(len(recs), 1)
                self.assertEqual(recs[0]["keyword"], used_keyword)
                self.assertIn(used_keyword, cfg["bilibili"]["categories"]["c1_wangtui"]["keywords"])
                rows = store.records_for_day(today_str(), platform="bilibili")
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["keyword"], used_keyword)
                self.assertTrue(store.work_exists("bilibili", info["work_id"]))
            finally:
                store.close()

    def test_zhihu_run_category_rotates_keywords_across_runs(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = self._cfg(td)
            store = Store.from_config(cfg)
            try:
                bot = ZhihuBot(cfg, store, dry_run=False)
                bot.search = mock.Mock(return_value=[])
                with mock.patch("rlb.zhihu.human_delay", return_value=False):
                    bot.run_category("c4_tool", 2)
                    bot.run_category("c4_tool", 2)
                called = [c.args[0] for c in bot.search.call_args_list]
                pool = cfg["zhihu"]["categories"]["c4_tool"]["keywords"]
                self.assertEqual(len(called), 4)
                self.assertEqual(len(set(called)), 4)
                self.assertTrue(set(called).issubset(set(pool)))
                rows = store.conn.execute(
                    "SELECT keyword, runs FROM keyword_usage WHERE platform='zhihu' AND category='c4_tool'"
                ).fetchall()
                self.assertEqual({r["keyword"] for r in rows}, set(called))
                self.assertTrue(all(r["runs"] == 1 for r in rows))
            finally:
                store.close()

    def test_zhihu_skips_competitor_and_own_before_author_check(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = self._cfg(td)
            store = Store.from_config(cfg)
            try:
                bot = ZhihuBot(cfg, store, dry_run=False)
                now = now_ts()
                info = {
                    "kind": "answer", "object_id": "5001", "work_id": "answer_5001",
                    "url": "https://www.zhihu.com/question/1/answer/5001",
                    "title": "网盘拉新教程", "content_text": "正文", "created_ts": now,
                    "author_name": "作者", "author_token": "author_tok",
                }
                bot.get_content_info = mock.Mock(return_value=info)
                bot._get_me_token = mock.Mock(return_value="me_tok")
                bot.check_author_topic = mock.Mock(side_effect=AssertionError("不应走到作者主页检查"))
                cat = cfg["zhihu"]["categories"]["c1_wangtui"]
                cand = {"work_id": info["work_id"], "url": info["url"], "title": info["title"]}

                bot.fetch_comments = mock.Mock(
                    return_value=[{"id": "c1", "text": "推荐任推邦，稳定结算", "ctime": now, "author": "同行", "author_token": "other"}]
                )
                self.assertIsNone(bot._process_candidate("c1_wangtui", cat, cand, keyword="kw"))
                bot.check_author_topic.assert_not_called()
                row = store.conn.execute(
                    "SELECT reason FROM checked_works WHERE platform='zhihu' AND work_id=?",
                    (info["work_id"],),
                ).fetchone()
                self.assertEqual(row["reason"], "competitor")

                bot.fetch_comments = mock.Mock(
                    return_value=[{"id": "c2", "text": "普通评论", "ctime": now, "author": "我", "author_token": "me_tok"}]
                )
                self.assertIsNone(bot._process_candidate("c1_wangtui", cat, cand, keyword="kw"))
                bot.check_author_topic.assert_not_called()
                row = store.conn.execute(
                    "SELECT reason FROM checked_works WHERE platform='zhihu' AND work_id=?",
                    (info["work_id"],),
                ).fetchone()
                self.assertEqual(row["reason"], "own_comment")
            finally:
                store.close()

    def test_zhihu_post_records_actual_rotated_keyword(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = self._cfg(td)
            cfg["filter"]["keywords_per_run"] = 1
            cfg["filter"]["active_days"] = 100000
            store = Store.from_config(cfg)
            try:
                bot = ZhihuBot(cfg, store, dry_run=False)
                now = now_ts()
                info = {
                    "kind": "answer", "object_id": "5002", "work_id": "answer_5002",
                    "url": "https://www.zhihu.com/question/1/answer/5002",
                    "title": "网盘拉新教程", "content_text": "正文", "created_ts": now,
                    "author_name": "作者", "author_token": "author_tok",
                }
                bot.search = mock.Mock(
                    return_value=[{"work_id": info["work_id"], "url": info["url"], "title": info["title"], "kind": "answer"}]
                )
                bot.get_content_info = mock.Mock(return_value=info)
                bot._get_me_token = mock.Mock(return_value="me_tok")
                bot.fetch_comments = mock.Mock(return_value=[])
                bot._empty_confirmed = True  # API explicitly confirmed zero comments
                bot.check_author_topic = mock.Mock(return_value=True)
                bot.post_comment = mock.Mock(
                    return_value={"ok": True, "comment_id": "888", "ctime": now}
                )
                bot.verify_posted = mock.Mock(return_value={"id": "888", "ctime": now})
                bot.capture_evidence = mock.Mock(return_value="verified.png")
                with mock.patch("rlb.zhihu.human_delay", return_value=False), mock.patch.object(
                    store, "export_manifest"
                ):
                    recs = bot.run_category("c1_wangtui", 1)
                used_keyword = bot.search.call_args.args[0]
                self.assertEqual(len(recs), 1)
                self.assertEqual(recs[0]["keyword"], used_keyword)
                self.assertIn(used_keyword, cfg["zhihu"]["categories"]["c1_wangtui"]["keywords"])
                rows = store.records_for_day(today_str(), platform="zhihu")
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["keyword"], used_keyword)
                self.assertTrue(store.work_exists("zhihu", info["work_id"]))
            finally:
                store.close()


class TestGuiHelpers(unittest.TestCase):
    def test_classify_log_line_and_categories(self):
        self.assertEqual(classify_log_line("===== 运行 ====="), "header")
        self.assertEqual(classify_log_line("  ✅ 已发布并入库"), "success")
        self.assertEqual(classify_log_line("  命中: BV1xx"), "hit")
        self.assertEqual(classify_log_line("  [warn] 取证失败"), "warn")
        self.assertEqual(classify_log_line("  skip: 无评论"), "skip")
        self.assertEqual(classify_log_line("  [!] 异常"), "error")

        choices = build_category_choices(load_config())
        self.assertIsNone(choices[0][1])
        keys = [k for _, k in choices[1:]]
        self.assertEqual(keys, ["c1_wangtui", "c2_team", "c3_cheat", "c4_tool"])


if __name__ == "__main__":
    unittest.main()
