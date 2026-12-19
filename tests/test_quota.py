"""No online traffic. Run the real selector, receipt store and spreadsheet export."""
from pathlib import Path
import tempfile
import threading
from unittest import TestCase
from unittest.mock import Mock, patch
from zipfile import ZipFile
from PIL import Image
from openpyxl import load_workbook

from rlb.config import load_config
from rlb.runner import run_to_limit
from rlb.store import Store
from rlb.util import now_ts, today_str
from rlb.zhihu import ZhihuBot
from rlb.bilibili import BilibiliBot
from rlb.reporting import daily_counts, set_reported, today_rows
from rlb.relevance import assess, assess_work, asks_about_promotion, channel_profile, choose_target
from rlb.proof import time_matches


class RunTests(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        cfg = load_config()
        cfg["paths"].update(db=self.root/"state.db", evidence_dir=self.root, manifest_dir=self.root/"out")
        cfg["filter"].update(keywords_per_run=1, max_checks_per_category=3)
        cfg["delay"] = dict(min_sec=0, max_sec=0, page_min_sec=0, page_max_sec=0)
        self.store = Store.from_config(cfg)
        self.addCleanup(self.store.close)
        self.cfg = cfg
        self.bot = self.make(ZhihuBot)

    def make(self, cls):
        bot = cls(self.cfg, self.store)
        bot.uid = bot.me_token = "me"
        bot.stop_event = threading.Event()
        bot.check_author_topic = Mock(return_value=True)
        bot.post_comment = Mock(side_effect=lambda *a, **kw: {
            "ok": True, "comment_id": "1234", "rpid": "1234", "ctime": now_ts()})
        bot.dom_post_comment = Mock(side_effect=AssertionError("no fallback"))
        bot.verify_posted = Mock(return_value=None)
        bot._get_comments = bot._all_replies = Mock(return_value=[])
        bot.get_content_info = Mock(side_effect=lambda c: self.info(c["work_id"]))
        bot.get_video_info = Mock(side_effect=self.info)
        bot.capture_evidence = Mock(side_effect=self.shot)
        def search(word):
            i = bot.search.call_count * 10
            return [dict(work_id=str(i+k),title="网盘拉新教程") for k in range(5)]
        bot.search = Mock(side_effect=search)
        return bot

    def info(self, wid):
        return dict(title="网盘拉新教程", work_id=wid, object_id=wid, aid=99, desc="", content_text="",
                    pubdate=now_ts(), created_ts=now_ts(), author_name="作者", author_token="owner",
                    author_mid="owner", kind="answer",url=f"https://www.zhihu.com/question/1/answer/{wid}")

    def shot(self, info, record, proof):
        path = self.root/(record["work_id"]+".png")
        Image.new("RGB",(24,20),(int(record["work_id"]),12,40)).save(path)
        return path

    def seed(self, n, pending=0):
        for i in range(n+pending):
            wid=str(i+200)
            self.store.add_comment(dict(platform="zhihu", work_id=wid, work_url=self.info(wid)["url"],
                    day=today_str(),status="posted" if i<n else "pending_evidence",
                    comment_text="任推邦", comment_id=wid,comment_ts=now_ts(),
                    screenshot=str(self.shot(self.info(wid),{"work_id":wid},None))))

    def test_10_in_four_groups_and_real_manifest(self):
        records = run_to_limit(self.bot, list(self.bot.categories()),10)
        self.assertEqual(len(records),10)
        self.assertEqual(self.bot.post_comment.call_count,10)
        self.assertEqual(len({c.args[0] for c in self.bot.search.call_args_list}),4)
        self.assertTrue(all("任推邦" in r["comment_text"] for r in records))
        self.assertEqual(daily_counts(self.store,"zhihu",today_str(),10),(10,0,0))
        self.assertEqual(run_to_limit(self.bot,["c1_wangtui"],10),[])
        self.assertEqual(self.bot.search.call_count,4)
        book = next((self.root/"out").glob("*.xlsx"))
        with ZipFile(book) as z:
            self.assertEqual(len([n for n in z.namelist() if n.startswith("xl/media/")]),10)
        wb = load_workbook(book)
        self.assertEqual((wb.active.max_row, wb.active.max_column),(11,4))
        self.assertEqual(wb.active["B11"].hyperlink.target,records[-1]["work_url"])
        wb.close()
        rows = today_rows(self.store,today_str())
        self.assertTrue(all(r["flag"]=="待回填" for r in rows))
        set_reported(self.store,rows[0]["id"],True)
        self.assertTrue(today_rows(self.store,today_str())[0]["reported"])
        set_reported(self.store,rows[0]["id"],False)
        self.assertFalse(today_rows(self.store,today_str())[0]["reported"])

    def test_7_confirmed_1_pending_only_2_left(self):
        self.seed(7,1)
        self.assertEqual(len(run_to_limit(self.bot,["c1_wangtui"],10)),2)
        self.assertEqual(self.bot.post_comment.call_count,2)
        self.assertEqual(daily_counts(self.store,"zhihu",today_str(),10),(9,1,0))
        self.assertEqual(len(self.store.records_for_day(today_str())),9)
        with self.assertRaises(ValueError):
            set_reported(self.store,self.store.pending_zhihu()[0]["id"],True)

    def test_preview_7_then_3_no_writes_and_repeat_cards(self):
        self.seed(7)
        bot=self.bot
        bot.dry_run=True
        before=self.store.conn.total_changes
        bot.search.side_effect=lambda kw: [{"work_id":"101"},{"work_id":str(101+bot.search.call_count)}]
        self.assertEqual(run_to_limit(bot,["c1_wangtui"],3),[])
        self.assertEqual((bot.preview_count,bot.get_content_info.call_count),(3,3))
        self.assertEqual(self.store.conn.total_changes,before)
        bot.post_comment.assert_not_called()
        bot.capture_evidence.assert_not_called()

    def test_empty_and_pause(self):
        bot=self.bot
        bot.search.side_effect=lambda kw: []
        self.assertEqual(run_to_limit(bot, list(bot.categories()),10),[])
        self.assertEqual(bot.search.call_count,3)
        bot.search.reset_mock()
        bot.search.side_effect=lambda kw: [{"work_id":"99"}]
        bot.post_comment.side_effect=lambda *a,**kw: {"ok":False,"status":400,"error":"不允许修改评论"}
        self.assertEqual(run_to_limit(bot,list(bot.categories()),10),[])
        self.assertEqual(bot.search.call_count,1)
        bot.post_comment.assert_called_once()
        bot.dom_post_comment.assert_not_called()

    def test_stop_and_rollover_before_submit(self):
        self.bot.stop_event.set()
        run_to_limit(self.bot,["c1_wangtui"],3)
        self.bot.search.assert_not_called()
        self.bot.stop_event.clear()
        with patch("rlb.runner.today_str",side_effect=[today_str()]+["2099-01-01"]*20):
            self.assertEqual(run_to_limit(self.bot,["c1_wangtui"],3),[])
        self.bot.post_comment.assert_not_called()

    def test_both_pause_without_proof(self):
        for cls in (BilibiliBot, ZhihuBot):
            bot=self.make(cls)
            bot.capture_evidence.side_effect=None
            bot.capture_evidence.return_value=None
            self.assertEqual(run_to_limit(bot,["c1_wangtui"],5),[])
            bot.post_comment.assert_called_once()
            self.assertEqual(len(self.store.pending_evidence(bot.platform)),1)
            self.assertEqual(self.store.count_today(bot.platform),0)
            self.assertEqual(self.store.export_manifests(platforms=[bot.platform]),[])

    def test_old_work_requires_visible_proof_before_submission(self):
        bot=self.bot
        info=self.info("11")
        info["created_ts"]-=15*86400
        bot.get_content_info.side_effect=lambda c:info
        bot._get_comments.return_value=[dict(id="22",text="留言",ctime=now_ts()-3*86400,author_token="user")]
        bot.capture_recent=Mock(return_value=None)
        cat=bot.categories()["c1_wangtui"]
        self.assertIsNone(bot._process_candidate("c1_wangtui",cat,{"work_id":"11"}))
        bot.post_comment.assert_not_called()
        bot.capture_recent.return_value=self.shot(info,{"work_id":"13"},None).read_bytes()
        rec=bot._process_candidate("c1_wangtui",cat,{"work_id":"11"})
        self.assertEqual(rec["status"],"posted")
        self.assertEqual(bot.capture_evidence.call_args.args[2],bot.capture_recent.return_value)

    def test_older_than_7_days_and_unknown_are_not_activity(self):
        for stamp in [0, now_ts()-7*86400-1, now_ts()+86400]:
            info=self.info("33")
            info["created_ts"]-=30*86400
            self.bot.get_content_info.side_effect=lambda c:info
            self.bot._get_comments.return_value=[dict(id="4",text="旧评",ctime=stamp,author_token="other")]
            self.bot._process_candidate("c1_wangtui",self.bot.categories()["c1_wangtui"],info)
            self.bot.post_comment.assert_not_called()


    def test_zhihu_direct_post_keeps_search_category_and_keyword(self):
        bot = self.bot
        info = self.info("47")
        info["title"] = "拉新项目的推广渠道有哪些，做了有几天了感觉找不到人?"
        bot.get_content_info.side_effect = lambda cand: info
        bot.author_titles = Mock(side_effect=AssertionError("unnecessary team check"))
        r = bot._process_candidate("c2_team",bot.categories()["c2_team"],info,keyword="项目拉新怎么做")
        self.assertEqual((r["category"],r["keyword"]),("c2_team","项目拉新怎么做"))
        self.assertIsNone(bot.post_comment.call_args.kwargs["parent_id"])
        bot.check_author_topic.assert_not_called()
        self.assertIn("任推邦",r["comment_text"])
        self.assertNotIn("团队",r["comment_text"])
        self.assertNotIn("网盘",r["comment_text"])
        self.assertNotIn("AI",r["comment_text"])

    def test_zhihu_direct_both_categories_no_profile_no_target(self):
        for i,(key,title) in enumerate([
            ("c1_wangtui","网盘推广教程"),("c1_wangtui","AI工具拉新"),
            ("c2_team","不会还有人想做地推不知道拉新项目拉新渠道那里找吧？"),
            ("c2_team","网盘拉新怎么才能日入过千呀?"),("c2_team","app 拉新项目可以做吗?")]):
            bot=self.make(ZhihuBot)
            info=self.info(str(60+i))
            info.update(title=title,reply_count=0)
            bot.get_content_info.side_effect=lambda c:info
            bot.author_titles=bot.check_author_topic=Mock(side_effect=AssertionError("must not read profile"))
            row=bot._process_candidate(key,bot.categories()[key],info,keyword="查找项目")
            self.assertEqual(row["category"],key)
            self.assertEqual(row["target_comment_id"],"")
            self.assertNotIn("团队",row["comment_text"])
            self.assertIn("任推邦",row["comment_text"])
            bot.post_comment.assert_called_once_with("answer",info["object_id"],row["comment_text"],parent_id=None)
            bot.author_titles.assert_not_called()

    def test_missing_thread_count_is_consecutive_only(self):
        bot=self.bot
        bot.dry_run=True
        bot.flt["max_checks_per_category"]=6
        bot.search.side_effect=lambda word:[dict(work_id=str(100+i)) for i in range(6)]
        def info(c):
            item=self.info(c["work_id"])
            if c["work_id"]=="102":
                item.update(title="普通AI工具教程",reply_count=0)
            return item
        bot.get_content_info.side_effect=info
        bot._get_comments.side_effect=[None,None,None,None,[]]
        run_to_limit(bot,["c1_wangtui"],1)
        self.assertEqual(bot.preview_count,1)
        self.assertEqual(bot.get_content_info.call_count,6)
        bot.post_comment.assert_not_called()

    def test_certificate_failure_stops_without_cooling(self):
        bot=self.bot
        bot.get_content_info.side_effect=RuntimeError("net::ERR_CERT_AUTHORITY_INVALID")
        self.assertEqual(run_to_limit(bot,list(bot.categories()),10),[])
        self.assertTrue(bot.publish_paused)
        bot.search.assert_called_once()
        bot.post_comment.assert_not_called()
        self.assertEqual(self.store.conn.execute("select count(*) from checked_works").fetchone()[0],0)

    def test_individual_routing_does_not_turn_tutorial_into_direct_post(self):
        bot=self.bot
        info=self.info("72")
        info["title"]="AI绘画工具使用教程"
        bot.get_content_info.side_effect=lambda cand: info
        bot._get_comments.return_value=[dict(id="66",author_token="viewer",text="求获取链接")]
        self.assertIsNone(bot._process_candidate("c2_team",bot.categories()["c2_team"],info))
        bot.post_comment.assert_not_called()
        bot._get_comments.return_value[0]["text"]="这个工具如何推广变现？"
        r=bot._process_candidate("c2_team",bot.categories()["c2_team"],info)
        self.assertEqual(r["target_comment_id"],"66")
        self.assertEqual(bot.post_comment.call_args.kwargs["parent_id"],"66")


class RuleTests(TestCase):
    def test_team_and_complaints(self):
        self.assertEqual(assess("c2_team","拉新工作室").action,"skip")
        self.assertEqual(assess("c2_team","拉新工作室",profile=["推广项目日均30单"]).action,"post")
        self.assertEqual(assess("c2_team","网盘拉新","三人团队分工跑单").action,"post")
        self.assertEqual(assess("c3_cheat","网盘拉新教程").action,"skip")
        self.assertEqual(assess("c1_wangtui","网盘拉新不结算").action,"skip")
        topic=assess("c3_cheat","网盘拉新被扣量")
        comments=[dict(id=str(i),user=u,text="平台一直不结算",ctime=i) for i,u in enumerate(["guest","owner","me"])]
        self.assertEqual(choose_target(topic,comments,{},"user","me","owner"),comments[0])
        comments[0]["can_reply"]=False
        self.assertIsNone(choose_target(topic,comments,{},"user","me","owner"))

    def test_channel_profile_and_intent(self):
        self.assertFalse(channel_profile(["拉新项目","网盘备份"],["拉新","网盘"]))
        self.assertTrue(channel_profile(["AI工具教程"],["AI 工具"]))
        self.assertFalse(asks_about_promotion("推广方法里先分清哪些是拉新、哪些是激活，不然工具铺出去没人用等于白推。"))
        self.assertFalse(asks_about_promotion("求下载链接"))
        self.assertTrue(asks_about_promotion("这个工具的推广渠道怎么获取？"))
        self.assertTrue(time_matches("18 小时前",now_ts()-18*3600-120))
        self.assertFalse(time_matches("3天前",now_ts()-60))



    def test_direct_product_examples(self):
        for t in ("拉新项目的推广渠道有哪些，做了有几天了感觉找不到人?", "一天挣了1000+，AI拉新，真的能赚到钱（保姆级教程）",
                  "做网盘拉新还在手动转存？免费批量工具来了"):
            self.assertEqual(assess_work("zhihu","c2_team",t).action,"post")
            self.assertEqual(assess_work("bilibili","c2_team",t).action,"skip")
        for t in ("拉新赚钱，日入300", "淘宝无界关键词拉新", "游戏结算", "怎么做到社群拉新？","拉新不结算"):
            self.assertEqual(assess_work("zhihu","c2_team",t).action,"skip")
        self.assertEqual(assess_work("zhihu","c2_team","网盘拉新工作室日均100单").action,"post")
