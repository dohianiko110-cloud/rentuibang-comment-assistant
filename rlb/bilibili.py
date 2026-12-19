import random
import re
import time
import urllib.parse
from pathlib import Path

from .browser import BrowserSession, page_fetch
from .runner import run_category
from .evidence import compose_evidence
from .proof import comment_shot
from .workflow import Workflow
from .selection import BILI_CARDS, card_fields
from .util import (
    human_delay,
    interruptible_sleep,
    now_ts,
    sleep_between_actions,
    today_str,
)

BV_RE = re.compile(r"(BV[0-9A-Za-z]{10})")


class BilibiliBot(Workflow):
    platform = "bilibili"

    def __init__(self, cfg, store, dry_run=False):
        self.cfg = cfg
        self.store = store
        self.dry_run = bool(dry_run)
        self.b = cfg["bilibili"]
        self.limits = cfg["limits"]
        self.flt = cfg["filter"]
        self.delay = cfg["delay"]
        self.session = None
        self.ctx = None
        self.api_page = None
        self.uid = None
        self.csrf = None
        self.rng = random.Random()
        self.stop_event = None
        self.preview_count = 0
        self.publish_paused = False
        self._reply_ok = False
        self._confirmed_authors = set()
        self.topic_skips = 0
        self.intent_skips = 0

    # ------------------------------------------------------------------ browser
    def __enter__(self):
        self.session = BrowserSession(self.b["profile_dir"], headless=self.b.get("headless", False))
        self.ctx = self.session.__enter__()
        return self

    def __exit__(self, exc_type, exc, tb):
        if self.session:
            self.session.__exit__(exc_type, exc, tb)
        return False

    def categories(self):
        return self.b.get("categories") or {}

    def _new_page(self):
        return self.ctx.new_page()

    def _cookies(self):
        out = {}
        for c in self.ctx.cookies():
            out[c["name"]] = c["value"]
        return out

    def login_state(self):
        ck = self._cookies()
        uid = ck.get("DedeUserID")
        csrf = ck.get("bili_jct")
        if uid and csrf and ck.get("SESSDATA"):
            self.uid = str(uid)
            self.csrf = csrf
            return True
        return False

    def login_flow(self, timeout=300):
        page = self._new_page()
        try:
            page.goto("https://www.bilibili.com/", wait_until="domcontentloaded", timeout=45000)
            print("[bilibili] 请在弹出的浏览器窗口中完成登录（扫码或密码），登录成功后会自动继续…")
            t0 = time.time()
            while time.time() - t0 < timeout:
                if self.stop_event is not None and self.stop_event.is_set():
                    return False
                if self.login_state():
                    page.wait_for_timeout(1500)
                    return True
                page.wait_for_timeout(2000)
            return False
        finally:
            page.close()

    def ensure_login(self, interactive=True):
        if self.login_state():
            return True
        if interactive:
            return self.login_flow()
        return False

    # ------------------------------------------------------------------ api
    def _api(self, path, method="GET", form=None):
        url = path if path.startswith("http") else "https://api.bilibili.com" + path
        if self.api_page is None or self.api_page.is_closed():
            self.api_page = self._new_page()
            self.api_page.goto("https://www.bilibili.com/", wait_until="domcontentloaded", timeout=45000)
            self.api_page.wait_for_timeout(1200)
        return page_fetch(self.api_page, url, method=method, form=form)

    # ------------------------------------------------------------------ search
    def search(self, keyword):
        pages = max(1, int(self.flt.get("search_pages", 2) or 1))
        rounds = max(0, int(self.flt.get("search_scroll_rounds", 3) or 0))
        out, seen = [], set()
        page = self._new_page()
        try:
            for page_no in range(1, pages + 1):
                if self.stop_event is not None and self.stop_event.is_set():
                    break
                url = (
                    "https://search.bilibili.com/video?keyword="
                    + urllib.parse.quote(keyword)
                    + f"&order=pubdate&page={page_no}"
                )
                page.goto(url, wait_until="domcontentloaded", timeout=45000)
                try:
                    page.wait_for_selector('.bili-video-card h3, .video-item .title', timeout=4000)
                except Exception:
                    pass  # Continue with the anchor fallback when the page layout changes.
                for _ in range(rounds):
                    if self.stop_event and self.stop_event.is_set():
                        break
                    if page.locator(".bili-video-card h3, .video-item .title").count() >= 20:
                        break
                    page.mouse.wheel(0, 1800)
                    page.wait_for_timeout(1100)
                anchors = page.evaluate(BILI_CARDS)
                added = 0
                for a in anchors or []:
                    m = BV_RE.search(a.get("href") or "")
                    if not m:
                        continue
                    bvid = m.group(1)
                    if bvid in seen:
                        continue
                    seen.add(bvid)
                    out.append(
                        {
                            "work_id": bvid,
                            "url": f"https://www.bilibili.com/video/{bvid}/",
                            **card_fields(a),
                        }
                    )
                    added += 1
                if added == 0:
                    break
        finally:
            page.close()
        return out

    # ------------------------------------------------------------------ data
    def get_video_info(self, bvid):
        res = self._api(f"/x/web-interface/view?bvid={bvid}")
        j = res.get("json") or {}
        if j.get("code") != 0:
            return None
        d = j.get("data") or {}
        owner = d.get("owner") or {}
        return {
            "work_id": d.get("bvid") or bvid,
            "aid": d.get("aid"),
            "title": d.get("title") or "",
            "desc": d.get("desc") or "",
            "pubdate": int(d.get("pubdate") or 0),
            "reply_count": (d.get("stat") or {}).get("reply"),
            "author_mid": str(owner.get("mid") or ""),
            "author_name": owner.get("name") or "",
            "url": f"https://www.bilibili.com/video/{bvid}/",
        }

    def _norm_reply(self, r, root=""):
        member = r.get("member") or {}
        content = r.get("content") or {}
        return {
            "id": str(r.get("rpid") or r.get("rpid_str") or ""),
            "text": content.get("message") or "",
            "ctime": int(r.get("ctime") or 0),
            "author": member.get("uname") or "",
            "author_mid": str(member.get("mid") or ""),
            "root": root,
        }

    def _merge_replies(self, out, seen, lst):
        for r in lst or []:
            n = self._norm_reply(r)
            if n["id"] and n["id"] not in seen:
                seen.add(n["id"])
                out.append(n)
            for sub in r.get("replies") or []:
                s = self._norm_reply(sub, root=n["id"])
                if s["id"] and s["id"] not in seen:
                    seen.add(s["id"])
                    out.append(s)

    def fetch_replies(self, aid, pages=None, endpoint="classic", sort_by="time"):
        pages = int(pages or self.flt.get("reply_scan_pages", 2))
        replies, seen = [], set()
        sort_classic = 0 if sort_by == "time" else 2
        mode_main = 2 if sort_by == "time" else 3
        try:
            if endpoint == "classic":
                for pn in range(1, pages + 1):
                    res = self._api(
                        f"/x/v2/reply?type=1&oid={aid}&sort={sort_classic}&ps=20&pn={pn}"
                    )
                    j = res.get("json") or {}
                    if res.get("status") in (401, 403, 429) or j.get("code") in (-101, -352, -412):
                        self.publish_paused = True
                        print("  [!] B站评论区访问受限，已暂停本次任务，请检查登录状态或访问权限。")
                        break
                    if j.get("code") != 0:
                        break
                    self._reply_ok = True
                    data = j.get("data") or {}
                    lst = (data.get("replies") or []) + (data.get("top_replies") or [])
                    if not lst:
                        break
                    self._merge_replies(replies, seen, lst)
            else:
                next_id = 0
                for _ in range(pages):
                    res = self._api(
                        f"/x/v2/reply/main?type=1&oid={aid}&mode={mode_main}&next={next_id}&ps=20"
                    )
                    j = res.get("json") or {}
                    if res.get("status") in (401, 403, 429) or j.get("code") in (-101, -352, -412):
                        self.publish_paused = True
                        print("  [!] B站评论区访问受限，已暂停本次任务，请检查登录状态或访问权限。")
                        break
                    if j.get("code") != 0:
                        break
                    self._reply_ok = True
                    data = j.get("data") or {}
                    lst = (data.get("replies") or []) + (data.get("top_replies") or [])
                    if not lst:
                        break
                    self._merge_replies(replies, seen, lst)
                    cursor = data.get("cursor") or {}
                    if cursor.get("is_end"):
                        break
                    next_id = cursor.get("next") or 0
                    if not next_id:
                        break
        except Exception as e:
            print(f"  [warn] 拉取评论失败 aid={aid}: {e}")
        return replies

    def _all_replies(self, aid, pages=None):
        self._reply_ok = False
        replies = self.fetch_replies(aid, pages=pages, endpoint="main", sort_by="time")
        if not replies and not self.publish_paused:
            replies = self.fetch_replies(aid, pages=pages, endpoint="classic", sort_by="time")
        if not replies and not self.publish_paused:
            replies = self.fetch_replies(aid, pages=pages, endpoint="main", sort_by="hot")
        return replies if replies or self._reply_ok else None

    def _read_author_titles(self, mid):
        page = self._new_page()
        try:
            response = page.goto(f"https://space.bilibili.com/{mid}/video",
                                 wait_until="domcontentloaded", timeout=40000)
            if response and response.status in (401, 403, 429):
                self.publish_paused = True
                print(f"  [!] B站主页读取受限 HTTP {response.status}，已暂停本次任务。")
                return []
            page.wait_for_timeout(2500)
            for _ in range(2):
                page.mouse.wheel(0, 1500)
                page.wait_for_timeout(900)
            return page.evaluate("""() => {
                const root = document.querySelector('main, #app, .s-space') || document;
                const nodes = root.querySelectorAll('.bili-video-card__title, a[href*="/video/BV"], .small-item .title, .list-item .title');
                return Array.from(nodes).map(el => (el.getAttribute('title') || el.innerText || '').trim())
                    .filter(Boolean);
            }""")
        except Exception:
            return []
        finally:
            page.close()

    # ------------------------------------------------------------------ posting
    def post_comment(self, aid, text, root=0, parent=0):
        form = {
            "type": "1",
            "oid": str(aid),
            "message": text,
            "csrf": self.csrf or "",
            "plat": "1",
        }
        if root:
            form["root"] = str(root)
            form["parent"] = str(parent or root)
        res = self._api("/x/v2/reply/add", method="POST", form=form)
        j = res.get("json") or {}
        if j.get("code") == 0:
            d = j.get("data") or {}
            return {
                "ok": True,
                "rpid": str(d.get("rpid") or d.get("rpid_str") or ""),
                "ctime": int(now_ts()),
            }
        return {
            "ok": False,
            "status": res.get("status", 0),
            "error": f"code={j.get('code')} msg={j.get('message') or j.get('msg') or res.get('text')}",
        }

    def dom_post_comment(self, bvid, text):
        page = self._new_page()
        try:
            page.goto(
                f"https://www.bilibili.com/video/{bvid}/",
                wait_until="domcontentloaded",
                timeout=45000,
            )
            page.wait_for_timeout(3200)
            page.evaluate("window.scrollTo(0, document.body.scrollHeight * 0.55)")
            page.wait_for_timeout(1500)
            box = page.locator("bili-comment-box textarea, textarea[placeholder*='评论']").first
            box.click(timeout=8000)
            box.fill(text)
            page.wait_for_timeout(500)
            btn = page.locator("bili-comment-box button:has-text('发布'), button:has-text('发布')").first
            btn.click(timeout=6000)
            page.wait_for_timeout(2500)
            return True
        except Exception as e:
            print(f"  [bilibili DOM回退失败] {e}")
            return False
        finally:
            page.close()

    def verify_posted(self, aid, text, expected_rpid=""):
        exp = str(expected_rpid or "").strip()
        for _ in range(3):
            if self.stop_event is not None and self.stop_event.is_set():
                return None
            reps = self._all_replies(aid, pages=1) or []
            for r in reps:
                if exp and str(r.get("id") or "") != exp:
                    continue
                if not self.uid or str(r.get("author_mid") or "") != str(self.uid):
                    continue
                if r["text"].strip() == text.strip() or (r.get("root") and r["text"].strip().endswith(text.strip())):
                    return r
            if interruptible_sleep(2, self.stop_event):
                return None
        return None

    # ------------------------------------------------------------------ evidence
    def _open_video(self, page, info):
        page.goto(info["url"], wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(2500)
        if urllib.parse.urlsplit(page.url).path.rstrip("/") != "/video/" + info["work_id"]:
            raise ValueError("B站当前页面与目标视频不一致")

    def _capture_comment(self, page, comment, recent=False):
        thread = page.locator("bili-comments, .reply-list").first
        thread.scroll_into_view_if_needed(timeout=5000)
        page.wait_for_timeout(1200)
        newest = thread.get_by_text("最新", exact=True).first
        if newest.is_visible():
            newest.click(timeout=3000)
            page.wait_for_timeout(1300)
        text = re.sub(r"\s+", " ", comment.get("text") or "").strip()
        if not text or not comment.get("id") or not comment.get("author_mid"):
            return None
        expanded = False
        for _ in range(12):
            if self.stop_event and self.stop_event.is_set():
                return None
            for loc in thread.get_by_text(text, exact=False).all():
                if not loc.is_visible():
                    continue
                shot = comment_shot(page, loc, self.platform, comment["id"], comment["ctime"],
                                    uid=comment["author_mid"], recent=recent)
                if shot:
                    return shot
            if comment.get("parent_text") and not expanded:
                parent = thread.get_by_text(comment["parent_text"], exact=False)
                if parent.count() == 1 and parent.is_visible():
                    parent.evaluate("el => el.scrollIntoView({block: 'center'})")
                    expanded = parent.evaluate("""(el) => {
                        let node = el;
                        while (node && !node.matches('bili-comment-thread-renderer,.reply-item'))
                            node = node.parentElement || node.getRootNode()?.host;
                        const clickExpand = root => {
                            if (!root) return false;
                            for (const n of root.querySelectorAll('*')) {
                                if (n.shadowRoot && clickExpand(n.shadowRoot)) return true;
                                if (n.matches('button, a, span') && n.getBoundingClientRect().width &&
                                    /^(?:展开|查看|共|更多).{0,12}(?:条回复|回复|更多)$/.test(n.innerText.trim())) {
                                    n.click(); return true;
                                }
                            }
                            return false;
                        };
                        return clickExpand(node?.shadowRoot || node);
                    }""")
                    if expanded:
                        page.wait_for_timeout(1200)
                        continue
            page.mouse.wheel(0, 950)
            page.wait_for_timeout(1050)
        return None

    def capture_recent(self, info, comment):
        page = self._new_page()
        try:
            self._open_video(page, info)
            return self._capture_comment(page, comment, recent=True)
        finally:
            page.close()

    def capture_evidence(self, info, record, recency_proof):
        if self.stop_event and self.stop_event.is_set():
            return None
        page = self._new_page()
        try:
            self._open_video(page, info)
            page.locator("#viewbox_report, .video-info-container, h1").first.wait_for(state="visible", timeout=4000)
            page.evaluate("window.scrollTo({top: 0, left: 0, behavior: 'instant'})")
            page.wait_for_timeout(700)
            page.evaluate("window.scrollTo(0, 0)")
            page.wait_for_timeout(300)
            top = page.screenshot()
            comment = {"text": record["comment_text"], "id": record.get("comment_id"),
                       "ctime": record.get("comment_ts"), "author_mid": self.uid,
                       "parent_text": record.get("target_comment_text")}
            marked = self._capture_comment(page, comment)
            if not marked:
                print("  [待核对] 未在目标视频找到本人评论全文及对应时间。")
                return None
        finally:
            page.close()
        day = record.get("day") or today_str()
        seq = self.store.next_manifest_seq(day, "bilibili", info["work_id"])
        out = Path(self.cfg["paths"]["evidence_dir"]) / f"{day}_{seq:02d}_bilibili_{info['work_id']}.png"
        result = compose_evidence(out, [], [top, recency_proof, marked])
        return result if result and Path(result).is_file() else None

    # ------------------------------------------------------------------ flow
    def _process_candidate(self, cat_key, cat, cand, keyword=None):
        work_id = str(cand.get("work_id") or "")
        info = self.get_video_info(work_id)
        if not info:
            return self._skip(work_id, "info_failed", "取作品信息失败", cache=False)
        plan = self.prepare_candidate(cat_key, cat, cand, info, lambda: self._all_replies(info["aid"]),
                                      lambda: self.uid)
        if plan is None:
            return None
        target, text = plan.target, plan.text
        try:
            if target is None:
                resp = self.post_comment(info["aid"], text)
            else:
                root = target.get("root") or target["id"]
                resp = self.post_comment(info["aid"], text, root=root, parent=target["id"])
        except Exception:
            self.publish_paused = True
            self.store.mark_checked(self.platform, info["work_id"], "pending_review")
            print(f"  [待核对] B站提交结果不明，已暂停本次发布。请核对 {info['url']}")
            return None

        verified = None
        if not resp.get("ok"):
            print(f"  评论API失败: {resp.get('error')}")
            if resp.get("status") in (404, 405) and self.b.get("dom_fallback", True) and target is None:
                if not self.dom_post_comment(info["work_id"], text):
                    return None
                verified = self.verify_posted(info["aid"], text)
                resp = {
                    "ok": True,
                    "rpid": verified["id"] if verified else "",
                    "ctime": verified["ctime"] if verified else now_ts(),
                }
            else:
                self.publish_paused = True
                if not resp.get("status") or resp.get("status", 0) >= 500:
                    self.store.mark_checked(self.platform, info["work_id"], "pending_review")
                print("  [!] B站已暂停本次发布，请核对接口提示。")
                return None

        if verified is None and not resp.get("rpid"):
            verified = self.verify_posted(info["aid"], text)
        comment_id = (verified["id"] if verified else "") or resp.get("rpid") or ""
        comment_ts = (verified["ctime"] if verified and verified.get("ctime") else resp.get("ctime")) or now_ts()
        if not comment_id:
            self.store.mark_checked(self.platform, info["work_id"], "pending_review")
            print(f"  [待核对] 未取得评论 ID，未计入成功，已暂停本次发布。请核对 {info['url']}")
            return None

        return self.save_receipt(info, plan, keyword or cand.get("keyword") or cat.get("keyword"),
                                 comment_id, comment_ts)

    def run_category(self, cat_key, limit):
        return run_category(self, cat_key, limit, human_delay, sleep_between_actions)
