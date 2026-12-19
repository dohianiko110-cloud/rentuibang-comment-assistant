"""The four project rules, presentation and receipt lifecycle for both adapters."""
from dataclasses import dataclass
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

from .relevance import assess, channel_profile, choose_target, normalize, assess_work
from .runner import halted, ready_to_submit
from .textgen import build_comment, promotion_reply
from .util import extract_work_id, fmt_ts, now_ts, snippet, today_str

SKIP_LABEL = {
    "closed": "评论关闭", "info_failed": "作品无法读取", "off_topic": "作品主题不符", "excluded": "命中排除词",
    "own_comment": "本人已评", "self_author": "本人作品", "competitor": "已有同行",
    "author_topic_miss": "主页主题不符", "inactive": "活跃度不足", "no_comments": "无可回复评论",
    "no_target": "无合格回复对象", "unknown_pub_time": "发布时间异常",
    "unknown_identity": "无法确认作者", "no_recent_shot": "无法拍到近期评论",
    "comments_unavailable": "评论区不可核对", "mode": "类别限制", "team": "团队或批量信息不足",
}


@dataclass
class Plan:
    title: str
    target: dict | None
    text: str
    template: str
    category: str
    proof: dict | None
    proof_image: bytes | None = None


class Workflow:
    run_session = None

    def _skip(self, work_id, reason, message, cache=True):
        print(f"  skip: {message}")
        if self.run_session:
            if reason != "comments_unavailable":
                self.run_session.unreadable = 0
            self.run_session.reasons[SKIP_LABEL.get(reason, reason)] += 1
            if cache:
                self.run_session.seen.setdefault("*", set()).add(str(work_id))
        if cache and not self.dry_run:
            self.store.mark_checked(self.platform, str(work_id), reason)
        return None

    def _find_competitor_comment(self, comments):
        markers = self.flt.get("competitor_markers")
        if markers is None:
            markers = ["任推邦", "任推帮"]
        markers = [normalize(m) for m in markers if normalize(m)]
        for comment in comments or []:
            text = normalize(comment.get("text"))
            for marker in markers:
                if marker in text:
                    return marker, comment
        return None, None

    def author_titles(self, author):
        if not author:
            return []
        if not hasattr(self, "_author_titles"):
            self._author_titles = {}
        if author not in self._author_titles:
            self._author_titles[author] = self._read_author_titles(author)
        return self._author_titles[author]

    def check_author_topic(self, author, keywords):
        return channel_profile(self.author_titles(author), keywords)

    def prepare_candidate(self, key, cat, cand, info, load_comments, get_identity):
        """Check the work, the thread, the recipient and the evidence before writing."""
        wid = info["work_id"]
        title = info.get("title") or cand.get("title") or ""
        body = info.get("content_text") or info.get("desc") or ""
        pub = info.get("created_ts") or info.get("pubdate") or 0
        identity = "author_token" if self.platform == "zhihu" else "author_mid"
        owner = str(info.get(identity) or "")
        excluded = self.cfg[self.platform].get("exclude_keywords", [])
        hay = normalize(title + "\n" + body)
        hit = next((k for k in excluded if normalize(k) and normalize(k) in hay), None)
        if hit:
            return self._skip(wid, "excluded", f"标题/内容含排除词「{hit}」")
        topic = assess_work(self.platform, key, title, body, cat)
        need_profile = self.platform == "bilibili" and key == "c2_team" and topic.needs_body
        if topic.action == "skip" and not need_profile:
            self.topic_skips += 1
            return self._skip(wid, "off_topic", f"主题筛除「{title[:42]}」：{topic.reason}", False)
        if halted(self):
            return None
        me = str(get_identity() or "")
        if not me:
            self.publish_paused = True
            print("  [!] 无法确认当前登录账号，已暂停本次任务。请核对登录状态。")
            return None
        if not owner:
            return self._skip(wid, "unknown_identity", "未能确认作品作者，不参与评论", False)
        if me == owner:
            return self._skip(wid, "self_author", "自己账号的作品")

        now = now_ts()
        active_days = min(14, max(1, int(self.flt.get("active_days", 14))))
        recent_days = min(7, max(1, int(self.flt.get("recent_comment_days", 7))))
        if pub <= 0 or pub > now + 300:
            return self._skip(wid, "unknown_pub_time", "无法确认真实发布时间", False)
        if info.get("commentable") is False:
            return self._skip(wid, "closed", "当前作品未开放评论", False)
        if topic.action in ("question", "complaint") and info.get("reply_count") == 0:
            self.intent_skips += 1
            return self._skip(wid, "no_comments", f"「{title[:42]}」暂无可回复评论", False)
        comments = load_comments()
        if halted(self):
            return None
        if self.run_session:
            self.run_session.unreadable = self.run_session.unreadable + 1 if comments is None else 0
            if self.run_session.unreadable >= 3:
                self.run_session.stopped = "连续 3 个作品无法核对评论区，请检查页面后再运行"
        if comments is None:
            return self._skip(wid, "comments_unavailable", "没有可靠的评论区数据，跳过本作品", False)
        if me and any(str(c.get(identity) or "") == me for c in comments):
            return self._skip(wid, "own_comment", "评论区已有自己账号的评论")
        marker, _ = self._find_competitor_comment(comments)
        if marker:
            return self._skip(wid, "competitor", f"评论区已有同行评论（命中「{marker}」）")

        proof = None
        if pub < now - active_days * 86400:
            recent = [c for c in comments if now - recent_days * 86400 <= (c.get("ctime") or 0) <= now
                      and c.get("id") and c.get("text") and not c.get("deleted")]
            if not recent:
                return self._skip(wid, "inactive",
                                  f"发布于{fmt_ts(pub)}，超过{active_days}天且近{recent_days}天无新评论")
            proof = {"checked_at": fmt_ts(now), "count_recent_7d": len(recent),
                     "latest_recent_comment": max(recent, key=lambda c: c["ctime"])}

        if need_profile:
            topic = assess(key, title, body, cat, profile=self.author_titles(owner))
            if topic.action == "skip":
                self.topic_skips += 1
                return self._skip(wid, "team", f"正文及作者作品未通过团队核对：{topic.reason}", False)
        target = None
        if topic.action == "post":
            if cat.get("mode", "post") != "post":
                return self._skip(wid, "mode", "当前类别只允许回复", False)
            if self.platform == "bilibili" and key == "c1_wangtui":
                terms = cat.get("author_topic_keywords", [])
                cache_key = (owner, tuple(terms))
                if cache_key not in self._confirmed_authors:
                    if not self.check_author_topic(owner, terms):
                        return self._skip(wid, "author_topic_miss", "主页未确认网盘拉新或 AI 工具内容", False)
                    self._confirmed_authors.add(cache_key)
        else:
            target = choose_target(topic, comments, cat, identity, me, owner)
            if not target:
                self.intent_skips += 1
                reason = "未找到明确询问推广或变现的评论" if topic.action == "question" else "未找到明确的拉新结算投诉"
                return self._skip(wid, "no_target", f"「{title[:42]}」{reason}", False)
        if halted(self):
            return None
        if self.cfg.get("brand") != "任推邦":
            self.publish_paused = True
            print("  [!] 配置品牌应为任推邦，已停止本次任务。")
            return None
        if topic.action == "question":
            text, name = promotion_reply(topic.product, target["text"], self.cfg["brand"])
        else:
            text, name = build_comment(key, title, target["text"] if target else "", self.cfg["brand"],
                                       self.store.template_usage(key), self.rng, product=topic.product)
        if "任推邦" not in text:
            self.publish_paused = True
            print("  [!] 评论缺少任推邦品牌，已暂停。")
            return None

        image = None
        if proof:
            image = self.capture_recent(info, proof["latest_recent_comment"])
            if not image:
                return self._skip(wid, "no_recent_shot", "老作品未拍到其他评论及其近期时间，已跳过", False)
        if halted(self):
            return None
        print(f"  筛选依据：{topic.reason}，" + (f"已取得近{recent_days}天新评论截图" if proof else f"近{active_days}天内发布"))
        print(f"  作品链接：{info['url']}")
        print(f"  命中: {wid} | {title[:40]} | 发布 {fmt_ts(pub)}")
        print(f"  模板: {name} | 拟评论: {text}")
        if target:
            print(f"  回复对象: @{target.get('author') or '用户'} 「{snippet(target['text'], 36)}」")
        if self.dry_run:
            self.preview_count += 1
            print("  [干跑] 仅预览，没有提交评论")
            return None
        if not ready_to_submit(self, wid):
            return None
        return Plan(title, target, text, name, key, proof, image)

    def _proof_path(self, record):
        filename = f"{record['day']}_{self.platform}_{record['work_id']}.png"
        if not re.fullmatch(r"[\w.-]+\.png", filename):
            raise ValueError("无效的证据文件名")
        return Path(self.cfg["paths"]["evidence_dir"]) / "活跃度" / filename

    def save_receipt(self, info, plan, keyword, cid, timestamp):
        """Save the receipt before navigation, so pending items cannot be submitted twice."""
        self.publish_paused = True
        target = plan.target or {}
        day = fmt_ts(timestamp)[:10] if timestamp else today_str()
        record = {
            "platform": self.platform, "work_id": info["work_id"], "work_url": info["url"],
            "work_title": plan.title, "author_name": info.get("author_name", ""),
            "author_id": info.get("author_token") or info.get("author_mid"),
            "pub_ts": info.get("created_ts") or info.get("pubdate"),
            "category": plan.category, "keyword": keyword, "target_comment_id": target.get("id", ""),
            "target_comment_author": target.get("author", ""), "target_comment_text": target.get("text", ""),
            "comment_text": plan.text, "template_name": plan.template, "comment_id": str(cid),
            "comment_ts": timestamp, "screenshot": "",
            "recency_proof": json.dumps(plan.proof or {}, ensure_ascii=False),
            "status": "pending_evidence", "day": day, "created_at": fmt_ts(now_ts()),
        }
        self.store.add_comment(record)
        if plan.proof_image:
            path = self._proof_path(record)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(plan.proof_image)
        confirmed = self._complete_evidence(info, record)
        if confirmed:
            self.publish_paused = False
        return confirmed

    def _complete_evidence(self, info, record):
        try:
            proof = json.loads(record.get("recency_proof") or "{}")
            old = (record.get("pub_ts") and record.get("comment_ts") and
                   record["comment_ts"] - record["pub_ts"] > 14 * 86400)
            recent_shot = None
            if old or proof:
                if not proof.get("latest_recent_comment"):
                    raise ValueError("缺少近 7 天评论依据")
                path = self._proof_path(record)
                recent_shot = path.read_bytes() if path.is_file() else self.capture_recent(info, proof["latest_recent_comment"])
                if not recent_shot:
                    raise ValueError("未能取得近 7 天新评论原图")
            shot = self.capture_evidence(info, record, recent_shot)
        except Exception as exc:
            from .selection import certificate_problem
            if not certificate_problem(self, exc):
                print(f"  [warn] 取证失败: {str(exc)[:160]}")
            shot = None
        if not shot:
            self.publish_paused = True
            print(f"  [待核对] 已有评论 ID {record['comment_id']}，未取得有效截图，已暂停本次发布。"
                  f"请用「截图补验」，不要重发。{record['work_url']}")
            return None
        confirmed = dict(record, status="posted", screenshot=str(shot))
        self.store.add_comment(confirmed)
        try:
            self.store.export_manifest(confirmed["day"], platform=self.platform)
        except Exception as exc:
            print(f"  [warn] 导出回填清单失败: {exc}")
        print(f"  [成功] 已核对评论并入库: comment_id={confirmed['comment_id']} 截图={shot}")
        return confirmed

    def recheck_evidence(self, record):
        if record.get("platform") != self.platform or record.get("status") != "pending_evidence":
            raise ValueError("只允许补验本平台待核对记录")
        wid, url = record["work_id"], record["work_url"]
        hosts = ("www.zhihu.com", "zhuanlan.zhihu.com") if self.platform == "zhihu" else ("www.bilibili.com",)
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.hostname not in hosts or extract_work_id(self.platform, url) != wid:
            raise ValueError("作品链接和记录不匹配")
        return self._complete_evidence({"work_id": wid, "url": url}, record)

