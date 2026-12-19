"""Offline tests. All browser network access is intercepted before navigation."""
import unittest
from unittest.mock import Mock, patch

from rlb.config import load_config
from rlb.util import now_ts
from rlb.zhihu import ZhihuBot, ZHIHU_EDITOR_SEL


class PostingTests(unittest.TestCase):
    def setUp(self):
        self.store = Mock()
        self.store.template_usage.return_value = {}
        self.bot = bot = ZhihuBot(load_config(), self.store)
        self.cat = bot.categories()["c1_wangtui"]
        self.info = dict(kind="answer", object_id="12", work_id="answer_12",
                         url="https://www.zhihu.com/question/1/answer/12",
                         title="网盘拉新教程", content_text="", author_token="other",
                         author_name="作者", created_ts=now_ts())
        bot.get_content_info = Mock(return_value=self.info)
        bot.me_token = "myself"
        bot._get_comments = Mock(return_value=[])
        bot.check_author_topic = Mock(return_value=True)
        bot.dom_post_comment = Mock()
        bot._api_origin = Mock()

    def process(self):
        return self.bot._process_candidate("c1_wangtui", self.cat, self.info)

    def test_preview_cap_and_no_writes(self):
        bot = self.bot
        bot.dry_run = True
        bot.search = Mock(return_value=[self.info, {"work_id": "answer_13"}])
        self.store.count_today.return_value = 0
        self.store.pick_keywords.return_value = ["a", "b"]
        self.store.work_exists.return_value = self.store.recently_checked.return_value = False
        self.assertEqual(bot.run_category("c1_wangtui", 1), [])
        self.assertEqual(bot.preview_count, 1)
        bot.search.assert_called_once()
        bot._api_origin.assert_not_called()
        self.store.add_comment.assert_not_called()
        self.store.mark_checked.assert_not_called()

    def test_rejection_and_unknown_result_do_not_resubmit(self):
        for status in (0, 200, 400, 401, 403, 429, 503):
            with self.subTest(status=status), patch("rlb.zhihu.page_fetch", return_value={"status": status}) as fetch:
                self.bot.publish_paused = False
                self.store.reset_mock()
                self.assertIsNone(self.process())
                self.assertTrue(self.bot.publish_paused)
                fetch.assert_called_once()
                self.bot.dom_post_comment.assert_not_called()
                self.store.add_comment.assert_not_called()
                self.assertEqual(self.store.mark_checked.called, status in (0, 200, 503))

    def test_missing_receipt_is_not_success(self):
        self.bot.post_comment = Mock(return_value={"ok": True, "comment_id": ""})
        self.bot.verify_posted = Mock(return_value=None)
        self.assertIsNone(self.process())
        self.store.add_comment.assert_not_called()
        self.store.mark_checked.assert_called_once_with("zhihu", "answer_12", "pending_review")

    @patch("rlb.zhihu.interruptible_sleep", return_value=False)
    def test_identity_and_id_matching(self, sleep):
        same = dict(text="相同文字", author_token="other", id="123")
        self.bot.fetch_comments = Mock(return_value=[same])
        self.assertIsNone(self.bot.verify_posted("answer", "12", "相同文字"))
        same["author_token"] = "myself"
        self.assertIsNone(self.bot.verify_posted("answer", "12", "相同文字", "456"))
        self.assertIs(self.bot.verify_posted("answer", "12", "相同文字"), same)


class BrowserTest(unittest.TestCase):
    def test_json_and_scoped_editor(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            from pathlib import Path
            if not Path(pw.chromium.executable_path).exists():
                self.skipTest("Chromium missing")
            browser = pw.chromium.launch(channel="chromium", headless=True)
            ctx = browser.new_context(service_workers="block")
            requests = []

            def intercept(route):
                if route.request.method == "POST":
                    requests.append((route.request.headers, route.request.post_data_json))
                    route.fulfill(status=201, json={"comment_id": "987"})
                else:
                    route.fulfill(content_type="text/html", body="""<meta charset=utf-8>
                        <button onclick="window.wrong=true">发布</button>
                        <section><textarea placeholder="评论"></textarea>
                        <button onclick="window.done=true">发布评论</button></section>""")

            ctx.route("**/*", intercept)
            page = ctx.new_page()
            url = "https://www.zhihu.com/"
            page.goto(url)
            ctx.add_cookies([dict(name=k, value=v, url=url)
                             for k, v in [("z_c0", "fake"), ("_xsrf", "fresh")]])
            bot = ZhihuBot(load_config(), Mock())
            bot.ctx, bot.api_page = ctx, page
            result = bot.post_comment("answer", "12", "中文测试")
            self.assertEqual(result["comment_id"], "987")
            headers, payload = requests[0]
            self.assertTrue(headers["content-type"].startswith("application/json"))
            self.assertEqual(headers["x-csrftoken"], "fresh")
            self.assertEqual(payload, {"content": "中文测试", "comment_id": "0"})
            box = page.locator(f":is({ZHIHU_EDITOR_SEL}):visible")
            bot._type_into_editor(page, box, "测试文本")
            self.assertTrue(bot._click_publish_btn(box))
            self.assertTrue(page.evaluate("window.done && !window.wrong"))
            with self.assertRaisesRegex(RuntimeError, "草稿"):
                bot._type_into_editor(page, box, "替换")
            ctx.clear_cookies()
            self.assertEqual(bot.post_comment("answer", "12", "测试")["status"], 401)
            self.assertEqual(len(requests), 1)
            browser.close()
