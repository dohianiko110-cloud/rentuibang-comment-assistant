import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from playwright.sync_api import sync_playwright

from rlb.zhihu import ZhihuBot
from rlb.config import load_config
from rlb.store import Store
from rlb.util import today_str, now_ts

URL = "https://www.zhihu.com/question/11/answer/22"


class EvidenceTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cfg = cfg = load_config()
        self.tmp = root = Path(temp.name)
        cfg["paths"].update(db=root/"data.db", evidence_dir=root/"evidence", manifest_dir=root/"manifests")
        self.store = Store.from_config(cfg)
        self.addCleanup(self.store.close)
        self.bot = ZhihuBot(cfg, self.store)
        self.record = dict(platform="zhihu", work_id="answer_22", work_url=URL, comment_id="567",
                           comment_text="完整的测试文字", comment_ts=now_ts(), day=today_str(), status="pending_evidence")

    def test_pending_not_exported_and_no_repost(self):
        self.store.add_comment(self.record)
        self.assertTrue(self.store.work_exists("zhihu","answer_22"))
        self.assertEqual(self.store.count_today("zhihu"),0)
        self.assertEqual(self.store.count_total("zhihu"),0)
        self.assertEqual(self.store.count_today("zhihu",include_pending=True),1)
        self.assertEqual(self.store.records_for_day(today_str()),[])
        self.assertEqual(self.store.export_manifests(platforms=["zhihu"]),[])
        self.bot.post_comment = Mock(side_effect=AssertionError("must not submit"))
        self.bot.dom_post_comment = Mock(side_effect=AssertionError("must not submit"))
        self.bot.capture_evidence = Mock(return_value=None)
        self.assertIsNone(self.bot.recheck_evidence(self.store.pending_zhihu()[0]))
        self.assertEqual(len(self.store.pending_zhihu()),1)
        self.bot.capture_evidence.return_value = "verified.png"
        with patch.object(self.store,"export_manifest") as export:
            self.bot.recheck_evidence(self.store.pending_zhihu()[0])
            export.assert_called_once_with(today_str(), platform="zhihu")
        self.assertEqual(self.store.pending_zhihu(),[])
        self.assertEqual(self.store.count_today("zhihu"),1)
        self.assertEqual(self.store.count_today("zhihu",include_pending=True),1)
        self.bot.post_comment.assert_not_called()
        self.bot.dom_post_comment.assert_not_called()

    def test_no_recheck_for_mismatched_url(self):
        with self.assertRaises(ValueError):
            self.bot.recheck_evidence(dict(self.record,work_id="answer_23"))

    def test_submission_without_screen_evidence(self):
        bot = self.bot
        bot.get_content_info = Mock(return_value=dict(work_id="answer_22", url=URL, title="拉新工作室怎么做",
            content_text="我们五人一起做拉新，每日提交100单。",kind="answer",object_id="22",author_token="owner",author_name="作者",created_ts=now_ts()))
        bot._get_me_token = Mock(return_value="me")
        bot._get_comments = Mock(return_value=[])
        bot.post_comment = Mock(return_value={"ok":True,"comment_id":"567"})
        bot.verify_posted = Mock(return_value={"id":"567","ctime":now_ts()})
        bot.capture_evidence = Mock(return_value=None)
        with patch.object(self.store,"export_manifest") as export:
            self.assertIsNone(bot._process_candidate("c2_team",bot.categories()["c2_team"],{}))
            export.assert_not_called()
        self.assertTrue(bot.publish_paused)
        self.assertEqual(self.store.pending_zhihu()[0]["comment_id"],"567")
        self.assertEqual(self.store.count_today("zhihu"),0)

    def test_correct_thread_only(self):
        with sync_playwright() as pw:
            if not Path(pw.chromium.executable_path).exists():
                self.skipTest("Missing Chromium")
            browser = pw.chromium.launch(channel="chromium",headless=True)
            page = browser.new_page()
            page.route("**/*",lambda r:r.abort())
            page.set_content("""
            <button onclick="window.wrong=true">添加评论</button>
            <div class="AnswerItem" name="99"><button onclick="window.wrong=true">1 条评论</button>
             <div class="Comments-container"><div data-id="567"><div class="CommentContent">完整的测试文字</div></div></div>
            </div>
            <div class="AnswerItem" name="22">
              <button onclick="this.nextElementSibling.hidden=false">&#8203; 1 条评论</button>
              <div class="Comments-container" hidden>还没有评论</div>
            </div>""")
            thread = self.bot._open_comments(page, URL)
            self.assertFalse(page.evaluate("!!window.wrong"))
            self.assertIsNone(self.bot._comment_in_thread(thread,self.record))
            thread.evaluate("""e=>e.innerHTML='<div data-id="568"><div class="CommentContent">完整的测试文字</div></div>'""")
            self.assertIsNone(self.bot._comment_in_thread(thread,self.record))
            thread.evaluate("""e=>e.innerHTML='<div data-id="567"><div class="CommentContent">不一样的文字</div></div>'""")
            self.assertIsNone(self.bot._comment_in_thread(thread,self.record))
            thread.evaluate("""e=>e.innerHTML='<div data-id="567"><div class="CommentContent">完整的测试文字</div></div>'""")
            self.assertIsNotNone(self.bot._comment_in_thread(thread,self.record))
            browser.close()
