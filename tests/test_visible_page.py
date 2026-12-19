from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock
from playwright.sync_api import sync_playwright
from rlb.config import load_config
from rlb.zhihu import ZhihuBot, JS_EXTRACT_DOM
from rlb.zhihu_page import read_visible_comments, access_problem
from rlb.selection import ZHIHU_CARDS, card_fields
from rlb.proof import comment_shot
from rlb.util import now_ts


class ScopedPageTest(TestCase):
    def test_visible_comment_author_timestamp_and_card(self):
        with sync_playwright() as pw:
            if not Path(pw.chromium.executable_path).exists():
                self.skipTest("Missing Chromium")
            browser = pw.chromium.launch(channel="chromium",headless=True)
            page = browser.new_page()
            page.route("**/*",lambda r:r.fulfill(content_type="text/html",body="""
            <meta charset="utf-8"><h1>网盘使用教程</h1>
            <div class="ContentItem"><h2>AI工具推荐</h2>
                <a href="/question/11/answer/22">阅读</a><span class="SearchItem-time">18 分钟前</span>
                <button class="ContentItem-action">&#8203;0 条评论</button></div>
            <div class="AnswerItem" name="12"><a href="/people/wrong">错误作者</a>
              <div class="ContentItem-time">发布于 2026-01-01 01:23</div></div>
            <div class="AnswerItem" name="22"><a href="/people/owner">目标作者</a>
              <div class="ContentItem-time">发布于 2026-12-01 11:32</div>
              <div class="RichContent-inner">正文</div>
              <div class="Comments-container">
               <div data-id="533" style="width:640px;padding:24px">
                 <a href="/people/person">观众</a><div class="CommentContent">怎么做网盘推广？</div>
                 <span>12 分钟前</span><button>回复</button>
               </div>
              </div>
            </div>"""))
            url="https://www.zhihu.com/question/11/answer/22"
            page.goto(url)
            bot=ZhihuBot(load_config(),Mock(),True)
            data=page.evaluate(JS_EXTRACT_DOM)
            self.assertEqual(data["author_token"],"owner")
            self.assertEqual(data["content"],"正文")
            self.assertFalse(access_problem(page))
            info={"object_id":"22","url":url,"reply_count":1}
            rows=read_visible_comments(bot,page,info)
            self.assertEqual(len(rows),1)
            self.assertEqual(rows[0]["author_token"],"person")
            self.assertTrue(rows[0]["can_reply"])
            self.assertLess(abs(now_ts()-rows[0]["ctime"]-720),10)
            self.assertEqual(rows[0]["text"],"怎么做网盘推广？")
            card=card_fields(page.evaluate(ZHIHU_CARDS)[0])
            self.assertTrue(card["empty_hint"])
            self.assertLess(abs(now_ts()-card["card_ts"]-1080),10)
            loc=page.locator(".CommentContent")
            self.assertTrue(comment_shot(page,loc,"zhihu","533",rows[0]["ctime"],recent=True))
            self.assertIsNone(comment_shot(page,loc,"zhihu","534",rows[0]["ctime"],recent=True))
            self.assertIsNone(comment_shot(page,loc,"zhihu","533",now_ts()-86400*6,recent=True))
            browser.close()


    def test_zhihu_comment_modal_matches_clicked_answer_and_screenshot(self):
        with sync_playwright() as pw:
            if not Path(pw.chromium.executable_path).exists():
                self.skipTest("Missing Chromium")
            browser=pw.chromium.launch(channel="chromium",headless=True)
            page=browser.new_page()
            page.route("**/*",lambda r:r.abort())
            bot=ZhihuBot(load_config(),Mock(),True)
            url="https://www.zhihu.com/question/479979802/answer/2113969457341191423"
            info=dict(url=url,object_id="2113969457341191423",reply_count=1)
            markup="""<meta charset=utf-8>
              <button onclick="window.wrong=true">添加评论</button>
              <div class="AnswerItem" name="123"><button onclick="window.wrong=true">2 条评论</button>
                <div class="Comments-container"><div data-id="777">
                <div class="CommentContent">其他回答</div></div></div></div>
              <div class="AnswerItem" name="2113969457341191423">
                <button onclick="this.innerText='收起评论';document.querySelector('.CommentListModal').hidden=false">
                  &#8203;1 条评论</button></div>
              <div class="CommentListModal" hidden><div class="Modal-content">
                <div data-id="888" style="width:600px;padding:24px">
                 <a href="/people/viewer">访客</a>
                 <div class="CommentContent">网盘拉新测试评论</div>
                 <span>12 分钟前</span><button>回复</button>
                </div>
                <div contenteditable="true"></div>
              </div></div>"""
            page.set_content(markup)
            rows=read_visible_comments(bot,page,info)
            self.assertEqual([i["id"] for i in rows],["888"])
            self.assertFalse(page.evaluate("!!window.wrong"))
            with self.assertRaisesRegex(RuntimeError,"已有其他评论弹窗"):
                bot._open_comments(page,url)
            page.set_content(markup)
            record=dict(comment_id="888",comment_text="网盘拉新测试评论",comment_ts=now_ts()-720)
            self.assertTrue(bot._capture_in_thread(page,info,record))
            self.assertFalse(page.evaluate("!!window.wrong"))
            browser.close()
