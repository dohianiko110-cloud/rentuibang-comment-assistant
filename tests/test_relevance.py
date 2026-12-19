from unittest import TestCase
from unittest.mock import Mock, patch
import contextlib
import io

from rlb.bilibili import BilibiliBot
from rlb.zhihu import ZhihuBot
from rlb.config import load_config
from rlb.relevance import assess, asks_about_promotion, choose_target, settlement_complaint, prioritize
from rlb.util import now_ts


class TopicTests(TestCase):
    def test_history(self):
        for category, title in [
            ("c2_team", "开源WebGPU像素游戏引擎，专门喂给AI代理"),
            ("c2_team", "Gemini官方技能：函数调用仍全错"),
            ("c2_team", "工作室招聘合伙人"),
            ("c2_team", "代理服务器怎么配置"),
            ("c3_cheat", "【血狼/肉鸽】天意双马头助力325藏品结算！"),
            ("c3_cheat", "虚拟卡怎么选，隐藏扣费与拒付避坑指南"),
            ("c1_wangtui", "表格一键导入导出资源"),
            ("c1_wangtui", "怎么把 PanBot 资源同步到发帖工具素材库？"),
            ("c1_wangtui", "追更发帖托管，无需值守"),
            ("c1_wangtui", "配置好 API，发帖自带 AI 文章，省时高效"),
            ("c4_tool", "电影解说：人工智能觉醒"),
        ]:
            with self.subTest(title=title):
                self.assertEqual(assess(category, title, "网盘拉新推广团队").action, "skip")

    def test_routes(self):
        examples = [
            ("c1_wangtui", "游戏类目网盘拉新玩法", "post"),
            ("c1_wangtui", "ＡＩ 工具 拉 新教程", "post"),
            ("c1_wangtui", "现在做网盘推广晚不晚？", "post"),
            ("c1_wangtui", "网盘资源分享教程", "question"),
            ("c1_wangtui", "千问办公使用教程", "question"),
            ("c2_team", "网盘拉新代理怎么做", "skip"),
            ("c2_team", "网盘拉新代理团队日均20单", "post"),
            ("c2_team", "网盘拉新怎么做", "skip"),
            ("c3_cheat", "网盘拉新防扣量工具", "complaint"),
            ("c4_tool", "AI绘画工具推荐", "question"),
            ("c4_tool", "夸克网盘使用教程", "question"),
            ("c1_wangtui", "不做拉新，网盘教程", "skip"),
        ]
        for category, title, result in examples:
            with self.subTest(title=title):
                self.assertEqual(assess(category, title).action, result)

    def test_explicit_intent(self):
        for text in ["这个工具如何推广？", "网盘怎么变现", "推广渠道在哪找", "可以做拉新吗",
                     "求推广入口", "这个工具能不能变现", "请问有返佣吗？", "这种软件可以赚钱吗？",
                     "有没有推广渠道", "推广佣金怎么算", "请问怎么用这个工具变现？", "怎样通过分享链接赚钱"]:
            with self.subTest(text=text):
                self.assertTrue(asks_about_promotion(text))
        for text in ["求链接", "求下载地址", "怎么用呀", "工具叫什么", "推广", "我已经推广了",
                     "请问怎么下载？我不做推广", "怎么关闭推广", "这是付费推广吗？",
                     "求安装，别发推广", "私信我教你怎么变现", "求链接，推广勿扰",
                     "怎么推广自己的店铺", "推广链接怎么打开", "怎么安装推广插件",
                     "这是什么推广广告", "能不能不要推广", "变现找我", "需求是推广"]:
            with self.subTest(text=text):
                self.assertFalse(asks_about_promotion(text))

    def test_only_identified_third_party(self):
        topic = assess("c4_tool", "AI工具教程")
        comments = [dict(text="怎么推广？", id=str(i), ctime=i, user=u)
                    for i, u in enumerate(["viewer", "owner", "me", ""])]
        comments.append(dict(text="求链接", id="6", ctime=6, user="new"))
        self.assertEqual(choose_target(topic, comments, {}, "user", "me", "owner"), comments[0])

    def test_specific_complaint(self):
        keys = ["坑", "不结算", "扣量", "被骗"]
        for text in ["游戏天坑", "不扣量", "会不会扣量？", "被骗感情", "没有跑路"]:
            self.assertFalse(settlement_complaint(text, keys))
        self.assertTrue(settlement_complaint("平台一直不结算", keys))

    def test_ranking(self):
        results = [{"title": t} for t in ["猫", "网盘教程", "网盘拉新教程", "AI工具推荐"]]
        self.assertEqual(prioritize(results, "c1_wangtui", {}),
                         [results[2], results[1], results[3], results[0]])


class RoutingTests(TestCase):
    def bot(self, cls, title, preview=False):
        store = Mock()
        store.template_usage.return_value = {}
        store.work_exists.return_value = store.recently_checked.return_value = False
        store.count_today.return_value = 0
        cfg = load_config()
        bot = cls(cfg, store, dry_run=preview)
        bot.uid = bot.me_token = "me"
        bot.check_author_topic = Mock(return_value=True)
        info = dict(title=title, work_id="abc", desc="", content_text="", author_name="作者",
                    author_mid="owner", author_token="owner", aid=123, kind="answer",
                    url="https://example.invalid", object_id="123", created_ts=now_ts(), pubdate=now_ts())
        bot.get_video_info = bot.get_content_info = Mock(return_value=info)
        bot._all_replies = bot._get_comments = Mock(return_value=[])
        bot.post_comment = Mock(return_value={"ok": True, "comment_id": "77", "rpid": "77"})
        bot.verify_posted = Mock(return_value={"id": "77", "ctime": now_ts()})
        bot.capture_evidence = Mock(return_value="verified.png")
        return bot

    def run_case(self, bot, key):
        with contextlib.redirect_stdout(io.StringIO()):
            return bot._process_candidate(key, bot.categories()[key], {"work_id": "abc", "title": "网盘拉新"})

    def test_irrelevant_does_not_load_comments(self):
        for cls in (BilibiliBot, ZhihuBot):
            bot = self.bot(cls, "表格一键导入导出资源")
            self.assertIsNone(self.run_case(bot, "c1_wangtui"))
            bot._get_comments.assert_not_called()
            bot.post_comment.assert_not_called()
            bot.store.mark_checked.assert_not_called()

    def test_tutorial_never_gets_top_level_post(self):
        for cls in (BilibiliBot, ZhihuBot):
            for key, title in [("c1_wangtui", "夸克网盘使用教程"), ("c4_tool", "AI工具实测")]:
                with self.subTest(platform=cls, key=key):
                    bot = self.bot(cls, title)
                    generic = dict(id="10", text="求链接", author="观众", author_mid="user",
                                   author_token="user", ctime=now_ts())
                    bot._get_comments.return_value = [generic]
                    self.assertIsNone(self.run_case(bot, key))
                    bot.post_comment.assert_not_called()
                    explicit = dict(generic, id="9", text="这个怎么变现？", ctime=now_ts()-10)
                    bot._get_comments.return_value = [generic, explicit]
                    record = self.run_case(bot, key)
                    self.assertEqual(record["target_comment_id"], "9")
                    self.assertIn("变现", record["comment_text"])
                    self.assertIn("网盘" if key == "c1_wangtui" else "AI 工具", record["comment_text"])
                    field = "parent" if cls is BilibiliBot else "parent_id"
                    self.assertEqual(bot.post_comment.call_args.kwargs[field], "9")
                    bot.check_author_topic.assert_not_called()

    def test_distribute_checks(self):
        for cls in (BilibiliBot, ZhihuBot):
            bot = self.bot(cls, "表格导入", preview=True)
            bot.flt["max_checks_per_category"] = 5
            bot.store.pick_keywords.return_value = ["a", "b", "c"]
            bot.search = Mock(side_effect=lambda kw: [{"work_id": kw+str(i)} for i in range(8)])
            bot._process_candidate = Mock(return_value=None)
            with patch("rlb."+bot.platform+".human_delay", return_value=False), contextlib.redirect_stdout(io.StringIO()):
                bot.run_category("c1_wangtui", 1)
            self.assertEqual([c.kwargs["keyword"] for c in bot._process_candidate.call_args_list],
                             ["a", "a", "b", "b", "c"])
    def test_preview_after_daily_limit_is_read_only(self):
        for cls in (BilibiliBot, ZhihuBot):
            bot = self.bot(cls, "网盘拉新教程", preview=True)
            bot.store.count_today.return_value = 10
            bot.store.pick_keywords.return_value = ["网盘拉新"]
            bot.search = Mock(return_value=[{"work_id": "abc"}])
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(bot.run_category("c1_wangtui", 1), [])
            self.assertEqual(bot.preview_count, 1)
            bot.post_comment.assert_not_called()
            bot.store.add_comment.assert_not_called()
            bot.store.touch_keyword.assert_not_called()
            bot.store.mark_checked.assert_not_called()
            bot.dry_run = False
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(bot.run_category("c1_wangtui", 1), [])
            bot.post_comment.assert_not_called()
            bot.search.assert_called_once()

    def test_ordinary_tutorial_preview_shows_only_question(self):
        for cls in (BilibiliBot, ZhihuBot):
            bot = self.bot(cls, "AI写作工具教程", preview=True)
            bot._get_comments.return_value = [
                dict(id="9", text="这个软件怎么推广？", author="访客", author_mid="u", author_token="u", ctime=2),
                dict(id="10", text="怎么下载？", author="其他", author_mid="v", author_token="v", ctime=3)
            ]
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                bot._process_candidate("c4_tool", bot.categories()["c4_tool"], {"work_id": "abc"})
            self.assertIn("访客", output.getvalue())
            self.assertNotIn("怎么下载", output.getvalue())
            self.assertIn("作品链接", output.getvalue())
            self.assertEqual(bot.preview_count, 1)
            bot.post_comment.assert_not_called()
            bot.store.add_comment.assert_not_called()
