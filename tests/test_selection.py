"""Offline checks of search-card triage with no user profile or live requests."""
import contextlib
import io
from pathlib import Path
import threading
import unittest
from unittest.mock import Mock, patch

from rlb.bilibili import BilibiliBot
from rlb.zhihu import ZhihuBot
from rlb.config import load_config
from rlb.selection import BILI_CARDS, ZHIHU_CARDS, card_fields, card_priority
from rlb.util import now_ts


def card(wid, title="网盘拉新教程", date="昨天"):
    return dict(work_id=wid, **card_fields(dict(heading=title, date=date)))


class SearchTests(unittest.TestCase):
    def test_card_hint_integrity(self):
        def rank(data, key="c1_wangtui"):
            return card_priority(data, key, {}, ["任推邦"], now_ts()-14*86400)

        self.assertIsNone(rank(card("a", "游戏结算")))
        self.assertIsNone(rank(card("b", "任推邦网盘拉新教程")))
        self.assertIsNotNone(rank(card("c", "游戏…")))
        self.assertIsNotNone(rank(card_fields({"title": "查看详情"})))
        self.assertIsNotNone(rank(card("t", "拉新项目怎么做"), "c2_team"))
        self.assertLess(rank(card("r")), rank(card("o", date="35天前")))
        self.assertLess(rank(card("r")), rank(card("x", "网盘教程")))
        self.assertLess(rank(card("r")), rank(card("u", date="未知")))
        self.assertIsNotNone(rank(card("old", date="2020-01-01")))
        self.assertIsNone(card_fields({"date": "not-a-date"})["card_ts"])

    def bot(self, cls, results, dry=True, budget=12):
        store = Mock()
        store.count_today.return_value = 0
        store.pick_keywords.return_value = list(results)
        store.work_exists.return_value = store.recently_checked.return_value = False
        bot = cls(load_config(), store, dry_run=dry)
        bot.uid = "42"
        bot.stop_event = threading.Event()
        bot.flt["max_checks_per_category"] = budget
        bot.search = Mock(side_effect=lambda kw: results[kw])
        bot._process_candidate = Mock(return_value=None)
        return bot

    def run_bot(self, bot, limit=1):
        stream = io.StringIO()
        with patch("rlb."+bot.platform+".human_delay", return_value=False), contextlib.redirect_stdout(stream):
            bot.run_category("c1_wangtui", limit)
        return [args.args[2]["work_id"] for args in bot._process_candidate.call_args_list], stream.getvalue()

    def test_direct_posts_prioritize_recent_empty_threads(self):
        def rank(c,key="c2_team"):
            return card_priority(c,key,{},[],now_ts()-14*86400,"zhihu")
        empty=dict(card("direct","网盘拉新项目教程","2天前"),empty_hint=True)
        self.assertLess(rank(empty),rank(card("busy","网盘拉新教程","1小时前")))
        self.assertLess(rank(card("busy")),rank(dict(empty,card_ts=now_ts()-30*86400)))
        self.assertIsNone(rank(dict(empty,title="网盘使用教程")))
        self.assertIsNone(rank(dict(empty,title="AI工具教程"),"c4_tool"))

    def test_old_first_keyword_does_not_block_recent_candidates(self):
        for cls in (BilibiliBot, ZhihuBot):
            results = {"first": [card(str(n), date="90天前") for n in range(10)],
                       "second": [card("game", "游戏结算"), card("tutorial", "网盘使用教程"), card("new")]}
            bot = self.bot(cls, results)
            def hit(key, cat, candidate, keyword):
                if candidate["work_id"] == "new":
                    bot.preview_count += 1
            bot._process_candidate.side_effect = hit
            ids, log = self.run_bot(bot)
            self.assertEqual(ids, ["new"])
            self.assertIn("搜索页排除 1 个", log)
            self.assertIn("检查 1 个，命中 1 条", log)
            bot.store.touch_keyword.assert_not_called()

    def test_overflow_fills_unused_slots_without_duplicates(self):
        for cls in (BilibiliBot, ZhihuBot):
            bot = self.bot(cls, {"a": [card(str(i)) for i in range(7)],
                                 "b": [card("2"), card("2")], "c": []}, budget=5)
            ids, _ = self.run_bot(bot)
            self.assertEqual(ids, ["0", "1", "2", "3", "4"])
            self.assertEqual({c.kwargs["keyword"] for c in bot._process_candidate.call_args_list}, {"a"})

    def test_old_works_still_checked_and_cooldown_preserved(self):
        bot = self.bot(ZhihuBot, {"a": [card("old", date="60天前"), card("seen"), card("cool")]})
        bot.store.work_exists.side_effect = lambda p, w: w == "seen"
        bot.store.recently_checked.side_effect = lambda p, w, d: w == "cool"
        ids, _ = self.run_bot(bot)
        self.assertEqual(ids, ["old"])

    def test_stop_during_reserve(self):
        bot = self.bot(BilibiliBot, {"k": [card("old", date="60天前"), card("older", date="90天前")]})
        bot._process_candidate.side_effect = lambda *a, **kw: bot.stop_event.set()
        ids, _ = self.run_bot(bot)
        self.assertEqual(ids, ["old"])

    def test_zero_count_only_skips_reply_case(self):
        bot = self.bot(BilibiliBot, {})
        bot.get_video_info = Mock(return_value=dict(work_id="id", aid=1, author_mid="owner", title="网盘使用教程",
                                                   pubdate=now_ts(), reply_count=0, url="test"))
        bot._all_replies = Mock(return_value=[])
        bot.check_author_topic = Mock(return_value=True)
        cat = bot.categories()["c1_wangtui"]
        with contextlib.redirect_stdout(io.StringIO()):
            BilibiliBot._process_candidate(bot, "c1_wangtui", cat, {"work_id":"id"})
            bot._all_replies.assert_not_called()
            bot.store.template_usage.return_value = {}
            bot.get_video_info.return_value["title"] = "网盘拉新教程"
            for _ in range(2):
                BilibiliBot._process_candidate(bot, "c1_wangtui", cat, {"work_id":"id"})
        self.assertEqual(bot._all_replies.call_count, 2)
        bot.check_author_topic.assert_called_once()

    def test_browser_extracts_card_heading_and_date(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            if not Path(pw.chromium.executable_path).exists():
                self.skipTest("Missing Chromium")
            browser = pw.chromium.launch(channel="chromium", headless=True)
            page = browser.new_page()
            page.route("**/*", lambda r: r.abort())
            page.set_content("""
                <div class="bili-video-card"><a href="https://www.bilibili.com/video/BV1test00001">封面</a>
                <h3 title="网盘拉新实操">网盘…</h3><span class="bili-video-card__info--date">· 1小时前</span></div>
                <div class="ContentItem"><h2>AI工具使用教程</h2>
                <meta itemprop="datePublished" content="2026-11-02T07:00:00Z">
                <a href="https://www.zhihu.com/question/1/answer/2">阅读全文</a>
                <button class="CommentButton">添加评论</button></div>""")
            bili = card_fields(page.evaluate(BILI_CARDS)[0])
            zhihu = card_fields(page.evaluate(ZHIHU_CARDS)[0])
            self.assertEqual(bili["title"], "网盘拉新实操")
            self.assertTrue(bili["full_title"])
            self.assertLess(abs(bili["card_ts"]-now_ts()+3600), 10)
            self.assertEqual(zhihu["title"], "AI工具使用教程")
            self.assertTrue(zhihu["empty_hint"])
            self.assertGreater(zhihu["card_ts"], 0)
            browser.close()
