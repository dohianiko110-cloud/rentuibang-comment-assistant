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
from .zhihu_page import access_problem, read_visible_comments
from .selection import ZHIHU_CARDS, card_fields
from .util import (
    extract_cn_time_str,
    human_delay,
    interruptible_sleep,
    norm_ts,
    now_ts,
    parse_cn_time,
    sleep_between_actions,
    strip_html,
    today_str,
)


def _normalize_zhihu_next_url(nxt):
    """Normalize Zhihu paging.next URL to https://www.zhihu.com/... for same-origin fetch."""
    if not nxt:
        return ""
    u = str(nxt).strip()
    if not u:
        return ""
    if u.startswith("//"):
        u = "https:" + u
    if u.startswith("/"):
        return "https://www.zhihu.com" + u
    parsed = urllib.parse.urlsplit(u)
    if not parsed.scheme:
        return "https://www.zhihu.com/" + u.lstrip("/")
    host = (parsed.netloc or "").lower()
    path = parsed.path or ""
    if host == "api.zhihu.com":
        if not path.startswith("/api/v4"):
            path = "/api/v4" + (path if path.startswith("/") else "/" + path)
        return urllib.parse.urlunsplit(("https", "www.zhihu.com", path, parsed.query, parsed.fragment))
    if host in ("www.zhihu.com", "zhihu.com"):
        return urllib.parse.urlunsplit(("https", "www.zhihu.com", path, parsed.query, parsed.fragment))
    return u

JS_EXTRACT_INITIAL = """
() => {
  try {
    const el = document.getElementById('js-initialData');
    if (!el) return null;
    const data = JSON.parse(el.textContent || '{}');
    const st = data.initialState || {};
    const ent = st.entities || {};
    const href = window.location.href;
    let m = href.match(/question\\/(\\d+)\\/answer\\/(\\d+)/);
    if (m) {
      const aid = m[2];
      const a = (ent.answers || {})[aid];
      if (a) {
        const author = a.author || {};
        const q = a.question || {};
        const qid = String(q.id || m[1]);
        const qent = (ent.questions || {})[qid] || q;
        return {
          kind: 'answer', id: aid, question_id: qid,
          title: qent.title || q.title || document.title.replace(/ - 知乎.*$/, ''),
          content: a.content || '',
          reply_count: a.commentCount ?? a.comment_count ?? null,
          commentable: a.canComment?.status ?? a.can_comment?.status ?? null,
          created: a.createdTime || a.created || 0,
          author_name: author.name || '',
          author_token: author.urlToken || author.url_token || ''
        };
      }
    }
    m = href.match(/zhuanlan\\.zhihu\\.com\\/p\\/(\\d+)/) || href.match(/zhihu\\.com\\/p\\/(\\d+)/);
    if (m) {
      const id = m[1];
      const art = (ent.articles || {})[id];
      if (art) {
        const author = art.author || {};
        return {
          kind: 'article', id: id, question_id: '',
          title: art.title || document.title.replace(/ - 知乎.*$/, ''),
          content: art.content || '',
          reply_count: art.commentCount ?? art.comment_count ?? null,
          commentable: art.canComment?.status ?? art.can_comment?.status ?? null,
          created: art.created || art.createdTime || 0,
          author_name: author.name || '',
          author_token: author.urlToken || author.url_token || ''
        };
      }
    }
  } catch (e) { return {error: String(e)}; }
  return null;
}
"""

JS_EXTRACT_DOM = """
() => {
  const href = window.location.href;
  const aid = href.match(/\\/answer\\/(\\d+)/)?.[1];
  const scope = aid ? document.querySelector('.AnswerItem[name="'+aid+'"],.AnswerItem[data-answer-id="'+aid+'"]')
                    : document.querySelector('article,.Post-Main,.Post-content');
  if (!scope) return null;
  const body = scope.querySelector('.ContentItem-time,.Post-Time,.Post-TimeStamp,time')?.innerText || '';
  const h1 = document.querySelector('h1');
  const title = h1 ? h1.innerText.trim() : document.title.replace(/ - 知乎.*$/, '');
  let created = 0;
  const tm = body.match(/(?:发布于|发表于)\\s*(\\d{4}-\\d{2}-\\d{2}[ T]\\d{1,2}:\\d{2})/);
  if (tm) {
    const d = new Date(tm[1].replace(' ', 'T') + ':00+08:00');
    created = Math.floor(d.getTime() / 1000) || 0;
  }
  const authorLink = scope.querySelector('.AuthorInfo a[href*="/people/"], a[href*="/people/"]');
  let author = authorLink ? (authorLink.innerText || '').trim() : '';
  let token = '';
  if (authorLink) {
    const mm = (authorLink.getAttribute('href') || '').match(/people\\/([^\\/?#]+)/);
    if (mm) token = mm[1];
  }
  return {kind: '', id: '', question_id: '', title: title, content: (scope.querySelector('.RichContent-inner, .Post-RichText')?.innerText || '').slice(0, 4000),
          created: created, author_name: author, author_token: token};
}
"""


ZHIHU_EDITOR_SEL = (
    ".public-DraftEditor-content, div[contenteditable='true'][role='textbox'], "
    "[contenteditable='true'][data-placeholder*='评论'], textarea[placeholder*='评论'], "
    "textarea[placeholder*='回复']"
)
ZHIHU_COMMENT_ITEM_SEL = "div[data-id]:has(.CommentContent), .CommentItemV2, .CommentItem"


class ZhihuBot(Workflow):
    platform = "zhihu"

    def __init__(self, cfg, store, dry_run=False):
        self.cfg = cfg
        self.store = store
        self.dry_run = bool(dry_run)
        self.z = cfg["zhihu"]
        self.limits = cfg["limits"]
        self.flt = cfg["filter"]
        self.delay = cfg["delay"]
        self.session = None
        self.ctx = None
        self.api_page = None
        self.csrf = ""
        self.me_token = ""
        self.rng = random.Random()
        self.stop_event = None
        self.preview_count = 0
        self._confirmed_authors = set()
        self.topic_skips = 0
        self.intent_skips = 0
        self.publish_paused = False
        self._empty_confirmed = False
        self._detail_page = None

    # ------------------------------------------------------------------ browser
    def __enter__(self):
        self.session = BrowserSession(self.z["profile_dir"], headless=self.z.get("headless", False))
        self.ctx = self.session.__enter__()
        return self

    def __exit__(self, exc_type, exc, tb):
        if self.session:
            self.session.__exit__(exc_type, exc, tb)
        return False

    def categories(self):
        return self.z.get("categories") or {}

    def _new_page(self):
        return self.ctx.new_page()

    def _cookies(self):
        out = {}
        for c in self.ctx.cookies("https://www.zhihu.com/"):
            out[c["name"]] = c["value"]
        return out

    def login_state(self):
        ck = self._cookies()
        if ck.get("z_c0"):
            self.csrf = urllib.parse.unquote(ck.get("_xsrf") or ck.get("XSRF-TOKEN") or "")
            return True
        return False

    def login_flow(self, timeout=300):
        page = self._new_page()
        try:
            page.goto("https://www.zhihu.com/signin", wait_until="domcontentloaded", timeout=45000)
            print("[zhihu] 请在弹出的浏览器窗口中完成登录（扫码/验证码/密码），登录成功后会自动继续…")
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

    def _api_origin(self):
        if self.api_page is None or self.api_page.is_closed():
            self.api_page = self._new_page()
            self.api_page.goto("https://www.zhihu.com/", wait_until="domcontentloaded", timeout=45000)
            self.api_page.wait_for_timeout(1500)
        return self.api_page

    def _get_me_token(self):
        if self.me_token:
            return self.me_token
        try:
            res = page_fetch(
                self._api_origin(),
                "https://www.zhihu.com/api/v4/me?include=url_token",
            )
            j = res.get("json") or {}
            self.me_token = j.get("url_token") or j.get("urlToken") or ""
            if res.get("status") in (401, 403, 429):
                self.publish_paused = True
                print(f"  [!] 知乎账号读取受限 HTTP {res['status']}，请检查登录及访问权限。")
        except Exception as exc:
            from .selection import certificate_problem
            certificate_problem(self, exc)
            self.me_token = ""
        return self.me_token

    # ------------------------------------------------------------------ search
    def search(self, keyword):
        page = self._new_page()
        try:
            url = "https://www.zhihu.com/search?type=content&q=" + urllib.parse.quote(keyword)
            if self.z.get("newest_first", True):
                url += "&sort=created_time"
            response = page.goto(url, wait_until="domcontentloaded", timeout=45000)
            problem = access_problem(page, response.status if response else None)
            if problem:
                self.publish_paused = True
                raise RuntimeError(f"知乎搜索{problem}，已暂停本次任务。请检查登录和访问权限。")
            try:
                page.wait_for_selector('.ContentItem h2, .SearchResult-Card h2', timeout=5000)
            except Exception:
                pass
            for _ in range(int(self.flt.get("search_scroll_rounds", 3))):
                if self.stop_event and self.stop_event.is_set():
                    break
                page.mouse.wheel(0, 2000)
                page.wait_for_timeout(1400)
            problem = access_problem(page)
            if problem:
                self.publish_paused = True
                raise RuntimeError(f"知乎搜索{problem}，已暂停本次任务。")
            anchors = page.evaluate(ZHIHU_CARDS)
        finally:
            page.close()

        out, seen = [], set()
        for a in anchors or []:
            href = a.get("href") or ""
            m1 = re.search(r"zhihu\.com/question/(\d+)/answer/(\d+)", href)
            m2 = re.search(r"zhuanlan\.zhihu\.com/p/(\d+)", href)
            if m1:
                qid, aid = m1.group(1), m1.group(2)
                work_id = f"answer_{aid}"
                url = f"https://www.zhihu.com/question/{qid}/answer/{aid}"
            elif m2:
                art = m2.group(1)
                work_id = f"article_{art}"
                url = f"https://zhuanlan.zhihu.com/p/{art}"
            else:
                continue
            if work_id in seen:
                continue
            seen.add(work_id)
            out.append({"work_id": work_id, "url": url, **card_fields(a),
                        "kind": "answer" if m1 else "article"})
        return out

    # ------------------------------------------------------------------ data
    def get_content_info(self, cand):
        url = cand["url"]
        page = self._detail_page or self._new_page()
        data = None
        try:
            response = page.goto(url, wait_until="domcontentloaded", timeout=45000)
            problem = access_problem(page, response.status if response else None)
            if problem:
                self.publish_paused = True
                print(f"  [!] 知乎作品{problem}，已暂停本次任务。")
                return None
            if urllib.parse.urlsplit(page.url).path.rstrip("/") != urllib.parse.urlsplit(url).path.rstrip("/"):
                return None
            page.wait_for_timeout(2600)
            problem = access_problem(page)
            if problem:
                self.publish_paused = True
                print(f"  [!] 知乎{problem}，已暂停本次任务。")
                return None
            data = page.evaluate(JS_EXTRACT_INITIAL)
            if not data or data.get("error") or not data.get("id"):
                dom = page.evaluate(JS_EXTRACT_DOM) or {}
                if data and not data.get("error"):
                    dom.update({k: v for k, v in data.items() if v})
                data = dom
        finally:
            if page is not self._detail_page:
                page.close()
        if not data:
            return None

        m1 = re.search(r"zhihu\.com/question/(\d+)/answer/(\d+)", url)
        m2 = re.search(r"zhuanlan\.zhihu\.com/p/(\d+)", url)
        kind = data.get("kind") or ("answer" if m1 else "article")
        oid = str(data.get("id") or (m1.group(2) if m1 else (m2.group(1) if m2 else "")))
        if not oid or (cand.get('work_id') and cand['work_id'] != f'{kind}_{oid}'):
            return None
        if kind == "answer" and m1:
            url = f"https://www.zhihu.com/question/{m1.group(1)}/answer/{m1.group(2)}"
        elif kind == "article" and m2:
            url = f"https://zhuanlan.zhihu.com/p/{m2.group(1)}"

        title = (data.get("title") or cand.get("title") or "").strip()
        title = re.sub(r" - 知乎$", "", title)
        created = norm_ts(data.get("created"))
        content_text = strip_html(data.get("content") or "")
        return {
            "kind": kind,
            "object_id": oid,
            "work_id": f"{kind}_{oid}",
            "url": url,
            "title": title,
            "content_text": content_text,
            "created_ts": created,
            "reply_count": data.get("reply_count") if isinstance(data.get("reply_count"), int) else None,
            "commentable": data.get("commentable"),
            "author_name": data.get("author_name") or "",
            "author_token": data.get("author_token") or "",
        }

    def _norm_comment(self, item):
        content = item.get("content")
        if isinstance(content, dict):
            content = content.get("content") or content.get("text") or ""
        author = item.get("author") if isinstance(item.get("author"), dict) else {}
        member = author.get("member") if isinstance(author.get("member"), dict) else author
        name = member.get("name") or author.get("name") or ""
        token = member.get("url_token") or member.get("urlToken") or ""
        ctime = norm_ts(
            item.get("created_time") or item.get("createdTime") or item.get("created")
        )
        return {
            "id": str(item.get("id") or item.get("comment_id") or ""),
            "text": strip_html(content or ""),
            "ctime": ctime,
            "author": name,
            "author_token": token,
            "deleted": bool(item.get("is_delete")),
            "can_reply": item.get("can_reply") is not False and not item.get("is_delete"),
        }

    def fetch_comments(self, kind, oid, pages=None):
        pages = int(pages or self.flt.get("reply_scan_pages", 2))
        kind_path = "answers" if kind == "answer" else "articles"
        api = self._api_origin()
        self._empty_confirmed = False
        out, seen = [], set()

        def add_item(it, root=""):
            c = self._norm_comment(it)
            c["root"] = root
            if c["id"] and c["id"] not in seen:
                seen.add(c["id"])
                out.append(c)

        for order_by in ("ts", "score"):
            next_url = (
                f"https://www.zhihu.com/api/v4/comment_v5/{kind_path}/{oid}/root_comment"
                f"?order_by={order_by}&limit=20&offset="
            )
            visited = set()
            for _ in range(pages):
                if not next_url or next_url in visited:
                    break
                visited.add(next_url)
                res = page_fetch(api, next_url)
                if res.get("status") in (401, 403, 429):
                    self.publish_paused = True
                    print(f"  [!] 知乎评论读取受限 HTTP {res['status']}，已暂停本次任务。")
                    return []
                j = res.get("json") or {}
                data = j.get("data") if isinstance(j, dict) else None
                if (res.get("status") == 200 and not out and data == [] and not j.get("error")
                        and (j.get("counts") or {}).get("total_counts") == 0):
                    self._empty_confirmed = True
                    return []
                if not isinstance(data, list) or not data:
                    break
                for item in data:
                    add_item(item)
                    for sub in item.get("child_comments") or []:
                        if isinstance(sub, dict):
                            add_item(sub, str(item.get("id") or ""))
                paging = j.get("paging") if isinstance(j.get("paging"), dict) else {}
                if paging.get("is_end"):
                    break
                nxt = _normalize_zhihu_next_url(paging.get("next"))
                if not nxt:
                    break
                next_url = nxt
            if out:
                break
        return out

    def _dom_fetch_comments(self, url):
        page = self._new_page()
        out = []
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(3000)
            scope = self._open_comments(page, url)
            page.wait_for_timeout(1200)
            items = scope.locator(ZHIHU_COMMENT_ITEM_SEL).evaluate_all(
                """items => items.map(el => ({
                    id: el.getAttribute('data-id') || '',
                    text: (el.innerText || '').trim()
                }))"""
            )
            now = now_ts()
            for it in items or []:
                try:
                    text = re.sub(r"\s+", " ", it.get("text") or "").strip()
                    t_str = extract_cn_time_str(text)
                    ct = parse_cn_time(t_str, now) if t_str else 0
                    out.append(
                        {
                            "id": str(it.get("id") or ""),
                            "text": text,
                            "ctime": int(ct or 0),
                            "author": "",
                            "author_token": "",
                        }
                    )
                except Exception:
                    continue
        except Exception as e:
            print(f"  [warn] DOM拉取评论失败: {e}")
        finally:
            page.close()
        return out

    # ------------------------------------------------------------------ posting
    def post_comment(self, kind, oid, text, parent_id=None):
        kind_path = "answers" if kind == "answer" else "articles"
        # comment_id identifies an existing comment being edited. A new reply
        # must not use the other person's ID as its own comment ID.
        payload = {"content": text, "comment_id": "0"}
        if parent_id:
            payload["reply_comment_id"] = str(parent_id)
        page = self._api_origin()
        if self.ctx is not None and not self.login_state():
            return {"ok": False, "status": 401, "error": "登录已失效，请重新登录知乎"}
        headers = {"x-csrftoken": self.csrf, "x-requested-with": "fetch"}
        res = page_fetch(
            page,
            f"https://www.zhihu.com/api/v4/comment_v5/{kind_path}/{oid}/comment",
            method="POST",
            json_body=payload,
            headers=headers,
        )
        status = int(res.get("status") or 0)
        j = res.get("json")
        j = j if isinstance(j, dict) else {}
        if 200 <= status < 300 and not j.get("error") and j.get("success") is not False:
            data = j.get("data")
            data = data if isinstance(data, dict) else j
            cid = data.get("id") or data.get("comment_id") or j.get("id") or j.get("comment_id")
            if not isinstance(cid, (int, str)) or isinstance(cid, bool) or str(cid).strip() in ("", "0"):
                cid = ""
            if cid or j.get("success") is True:
                return {"ok": True, "comment_id": str(cid or ""),
                        "ctime": norm_ts(data.get("created_time")) or now_ts()}
        hints = {
            0: "网络异常，提交结果未知",
            400: "请求被拒，请检查下方接口提示",
            401: "登录已失效，请重新登录知乎",
            403: "请在知乎网页检查账号验证和评论权限",
            429: "操作频繁，请稍后再试",
        }
        error = j.get("error")
        message = (error.get("message") if isinstance(error, dict) else error) or j.get("message")
        hint = hints.get(status, "未取得有效发布回执")
        return {"ok": False, "status": status, "error": f"HTTP {status} {hint} {str(message or '')[:160]}"}

    def _pause_for_review(self, info):
        self.publish_paused = True
        self.store.mark_checked("zhihu", info["work_id"], "pending_review")
        print(f"  [待核对] 提交结果不明，未计入成功。已暂停本次知乎发布，请核对 {info['url']}")

    def _work_scope(self, page, url):
        """A question page has independent comment threads for the question and each answer."""
        path = urllib.parse.urlsplit(url).path
        answer = re.fullmatch(r"/question/\d+/answer/(\d+)/?", path)
        if answer:
            aid = answer[1]
            scope = page.locator(f'.AnswerItem[name="{aid}"], .AnswerItem[data-answer-id="{aid}"]')
            scope.first.wait_for(state="visible", timeout=7000)
            if scope.count() != 1:
                raise RuntimeError("无法唯一确定目标回答")
            return scope
        if not re.fullmatch(r"/p/\d+/?", path):
            raise RuntimeError("无法确定知乎作品")
        if urllib.parse.urlsplit(page.url).path.rstrip("/") != path.rstrip("/"):
            raise RuntimeError("专栏页面未定位到目标文章")
        return page

    def _open_comments(self, page, url):
        """Keep inline threads scoped to the work and bind a new popup to the click."""
        scope = self._work_scope(page, url)
        inline = scope.locator(".Comments-container:visible, .CommentsV2:visible, .Comments:visible").first
        popup = page.locator(".CommentListModal:visible")
        if popup.count():
            raise RuntimeError("页面已有其他评论弹窗，无法确认归属")
        if inline.count():
            return inline
        trigger = scope.locator("button:visible").filter(
            has_text=re.compile(r"^[\s\u200b]*(?:添加评论|评论|[\d.,万]+\s*条?评论)[\s\u200b]*$"))
        trigger.first.wait_for(state="visible", timeout=5000)
        if trigger.count() != 1:
            raise RuntimeError("无法唯一确定作品的评论按钮")
        trigger.click(timeout=4000)
        inline.or_(popup).first.wait_for(state="visible", timeout=6000)
        if not popup.count():
            return inline
        # The new panel lives under body, outside .AnswerItem. Only accept it
        # when the selected work, not another answer on this page, is expanded.
        expanded = scope.locator("button:visible").filter(
            has_text=re.compile(r"^[\s\u200b]*收起评论[\s\u200b]*$"))
        expanded.first.wait_for(state="visible", timeout=2000)
        if popup.count() != 1 or expanded.count() != 1:
            raise RuntimeError("无法唯一确认当前弹窗对应的作品")
        return popup

    def _type_into_editor(self, page, box, text):
        box.scroll_into_view_if_needed(timeout=4000)
        box.click(timeout=5000)
        page.wait_for_timeout(400)

        def read_editor():
            return box.evaluate("el => el.value ?? el.innerText ?? ''").strip()

        if read_editor():
            raise RuntimeError("输入框已有草稿，已停止以避免覆盖")
        if box.evaluate("el => el.tagName") == "TEXTAREA":
            box.fill(text)
        else:
            page.keyboard.insert_text(text)
        page.wait_for_timeout(300)
        if read_editor() != text.strip():
            raise RuntimeError("输入框内容与拟评论不一致，已取消提交")

    def _click_publish_btn(self, box):
        # Only allow a submit control in the nearest container around this editor.
        scope = box.locator("xpath=..")
        for _ in range(6):
            if scope.evaluate("el => ['BODY', 'HTML'].includes(el.tagName)"):
                break
            buttons = scope.locator("button:visible, [role=button]:visible").filter(
                has_text=re.compile(r"^\s*(发布评论|发布|提交|发送|发表回复|发表评论)\s*$")
            )
            if buttons.count():
                if buttons.count() != 1 or (self.stop_event and self.stop_event.is_set()):
                    return False
                buttons.first.click(timeout=4000, trial=True)
                if self.stop_event and self.stop_event.is_set():
                    return False
                self._dom_submit_started = True
                buttons.first.click(timeout=4000)
                return True
            scope = scope.locator("xpath=..")
        return False

    def dom_post_comment(self, url, text, target_text=None):
        page = self._new_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(3200)
            container = self._open_comments(page, url)
            if target_text:
                item = container.locator(ZHIHU_COMMENT_ITEM_SEL).filter(has_text=target_text)
                item.first.wait_for(state="visible", timeout=3500)
                if item.count() != 1:
                    raise RuntimeError("无法唯一确定回复对象")
                item.locator("button:has-text('回复'), span:has-text('回复')").first.click(timeout=4000)
                container = item
            boxes = container.locator(f":is({ZHIHU_EDITOR_SEL}):visible")
            boxes.first.wait_for(state="visible", timeout=3000)
            if boxes.count() != 1:
                raise RuntimeError("无法唯一确定目标评论框")
            box = boxes.first
            self._type_into_editor(page, box, text)
            if not self._click_publish_btn(box):
                raise RuntimeError("未找到目标评论区的发布按钮")
            page.wait_for_timeout(2500)
            return True
        except Exception as e:
            print(f"  [zhihu DOM回退失败] {e}")
            return False
        finally:
            page.close()

    def verify_posted(self, kind, oid, text, expected_id=""):
        exp = str(expected_id or "").strip()
        for _ in range(3):
            if self.stop_event is not None and self.stop_event.is_set():
                return None
            reps = self.fetch_comments(kind, oid)
            if self.publish_paused:
                return None
            if exp:
                for c in reps:
                    if str(c.get("id") or "") == exp:
                        return c
            elif self.me_token:
                for c in reps:
                    if c.get("author_token") == self.me_token and c["text"].strip() == text.strip():
                        return c
            if interruptible_sleep(2, self.stop_event):
                return None
        return None

    # ------------------------------------------------------------------ evidence
    def _comment_in_thread(self, thread, record):
        cid = str(record.get("comment_id") or "")
        text = str(record.get("comment_text") or "").strip()
        if not cid.isdigit() or not text:
            return None
        # A nested reply must belong to its own ID, not just to its parent's subtree.
        nodes = thread.locator(f'[data-id="{cid}"] .CommentContent:visible')
        for loc in nodes.all():
            match = loc.evaluate(r"""(el, expected) => {
                const clean = s => s.replace(/[\s\u200b]+/g, '');
                return el.closest('[data-id]')?.getAttribute('data-id') === expected.id &&
                    !el.closest('[contenteditable=true], textarea') &&
                    clean(el.innerText).includes(clean(expected.text));
            }""", {"id": cid, "text": text})
            if match:
                return loc
        return None

    def _capture_in_thread(self, page, info, record, recent=False):
        thread = self._open_comments(page, info["url"])
        target = str(record.get("target_comment_id") or "")
        for attempt in range(9):
            if self.stop_event and self.stop_event.is_set():
                return None
            page.wait_for_timeout(800)
            loc = self._comment_in_thread(thread, record)
            if loc is not None:
                shot = comment_shot(page, loc, self.platform, record["comment_id"], record["comment_ts"],
                                    recent=recent)
                if shot:
                    return shot
            if attempt == 1:
                latest = thread.get_by_text("最新", exact=True).first
                if latest.is_visible():
                    latest.click(timeout=2000)
                    continue
            if target.isdigit():
                expand = thread.locator(f'[data-id="{target}"]').get_by_text(
                    re.compile(r"^(?:查看全部|展开|查看).{0,10}回复$")).first
                if expand.is_visible():
                    expand.click(timeout=2000)
                    continue
            thread.hover(timeout=2500)
            page.mouse.wheel(0, 750)
        return None

    def capture_recent(self, info, comment):
        page = self._new_page()
        try:
            page.goto(info["url"], wait_until="domcontentloaded", timeout=45000)
            record = {"comment_id": comment["id"], "comment_text": comment["text"],
                      "comment_ts": comment["ctime"], "target_comment_id": comment.get("root")}
            return self._capture_in_thread(page, info, record, recent=True)
        finally:
            page.close()

    def capture_evidence(self, info, record, recency_proof):
        if self.stop_event and self.stop_event.is_set():
            return None
        page = self._new_page()
        try:
            page.goto(info["url"], wait_until="domcontentloaded", timeout=45000)
            scope = self._work_scope(page, info["url"])
            timestamp = scope.locator(".ContentItem-time, .Post-Time, .Post-TimeStamp, time").first
            timestamp.wait_for(state="visible", timeout=6000)
            timestamp.evaluate("el => el.scrollIntoView({block: 'center'})")
            page.wait_for_timeout(700)
            top = page.screenshot()
            marked = self._capture_in_thread(page, info, record)
            if not marked:
                print("  [待核对] 目标评论区没有找到同时匹配 ID、全文和时间的评论")
                return None
            day = record.get("day") or today_str()
            seq = self.store.next_manifest_seq(day, "zhihu", info["work_id"])
            out = Path(self.cfg["paths"]["evidence_dir"]) / f"{day}_{seq:02d}_zhihu_{info['work_id']}.png"
            result = compose_evidence(out, [], [top, recency_proof, marked])
            return result if result and Path(result).is_file() else None
        finally:
            page.close()

    # ------------------------------------------------------------------ flow
    def _get_comments(self, info):
        if self._detail_page is not None:
            return read_visible_comments(self, self._detail_page, info)
        comments = self.fetch_comments(info["kind"], info["object_id"])
        if not comments and not self._empty_confirmed and not self.publish_paused:
            comments = self._dom_fetch_comments(info["url"]) or None
        return comments

    def _process_candidate(self, cat_key, cat, cand, keyword=None):
        self._detail_page = self._new_page() if self.ctx is not None else None
        try:
            info = self.get_content_info(cand)
            if not info:
                return self._skip(cand.get("work_id") or "", "info_failed", "无法解析作品信息", cache=False)
            plan = self.prepare_candidate(cat_key, cat, cand, info, lambda: self._get_comments(info),
                                          self._get_me_token)
        finally:
            if self._detail_page is not None:
                self._detail_page.close()
                self._detail_page = None
        if plan is None:
            return None
        target, text = plan.target, plan.text
        if target and not target.get("id"):
            resp = {"ok": False, "status": None, "error": "目标评论缺少 ID"}
        else:
            try:
                resp = self.post_comment(info["kind"], info["object_id"], text,
                                         parent_id=target["id"] if target else None)
            except Exception as exc:
                print(f"  [知乎] 提交异常 {exc}")
                self._pause_for_review(info)
                return None

        if not resp.get("ok"):
            print(f"  评论API失败: {resp.get('error')}")
            status = resp.get("status", 0)
            if status in (404, 405, None) and self.z.get("dom_fallback", True):
                self._dom_submit_started = False
                if not self.dom_post_comment(info["url"], text, target["text"] if target else None):
                    if self._dom_submit_started:
                        self._pause_for_review(info)
                    return None
            elif status is None:
                return None
            elif status == 0 or status >= 500 or status == 408 or 200 <= status < 400:
                self._pause_for_review(info)
                return None
            else:
                self.publish_paused = True
                print("  [知乎] 已暂停本次发布，请检查接口提示。")
                return None

        cid = resp.get("comment_id") or ""
        try:
            # A valid receipt is checked directly against the visible thread during evidence capture.
            verified = None if cid else self.verify_posted(info["kind"], info["object_id"], text)
        except Exception as exc:
            print(f"  [知乎] 评论列表核对失败 {exc}")
            verified = None
        comment_id = (verified or {}).get("id") or cid
        comment_ts = (verified or {}).get("ctime") or resp.get("ctime") or now_ts()
        if not verified and not comment_id:
            self._pause_for_review(info)
            return None
        if not verified:
            print(f"  [知乎] 已获取回执 {comment_id}，继续在网页核对评论。")

        return self.save_receipt(info, plan, keyword or cand.get("keyword") or cat.get("keyword"),
                                 comment_id, comment_ts)

    def run_category(self, cat_key, limit):
        return run_category(self, cat_key, limit, human_delay, sleep_between_actions)
