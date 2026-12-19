"""Read only the visible Zhihu thread attached to the selected answer or article."""
import re
from urllib.parse import urlsplit

from .util import now_ts, parse_cn_time


THREAD_ITEMS = r"""
nodes => nodes.map(body => {
  const card = body.closest('[data-id]');
  if (!card || !body.getClientRects().length) return null;
  const own = sel => [...card.querySelectorAll(sel)].filter(n =>
    n.closest('[data-id]') === card && !n.closest('.CommentContent') && n.getClientRects().length);
  const member = own('a[href*="/people/"],a[href*="/org/"]');
  const a = member.find(n=>n.innerText.trim()) || member[0];
  const token = a?.href?.match(/\/(?:people|org)\/([^/?#]+)/)?.[1] || '';
  const date = own('span,time,.CommentItem-time').map(n => n.innerText.trim()).find(t =>
    /^(刚刚|今天|昨天|前天|\d+\s*(?:秒|分钟|小时|天)前|\d{1,4}[-/年月]\d{1,2})/.test(t) && t.length<32);
  const reply = own('button,[role=button],span').find(n => n.innerText.replace(/[\s\u200b]/g,'')==='回复');
  return {id:card.getAttribute('data-id'),text:body.innerText.trim(),author:a?.innerText?.trim() || '',
          author_token:token, date:date || '',root:card.parentElement?.closest('[data-id]')?.getAttribute('data-id') || '',
          can_reply:!!reply && !reply.closest('[disabled],[aria-disabled=true]')};
}).filter(Boolean)
"""


def access_problem(page, status=None):
    if status in (401, 403, 429):
        return {401: "登录失效", 403: "页面访问被拒绝", 429: "访问频率受限"}[status] + f" HTTP {status}"
    path = urlsplit(page.url).path
    if path.startswith(("/signin", "/login")):
        return "页面要求重新登录"
    if path.startswith(("/account/unhuman", "/captcha", "/verify")):
        return "页面要求验证账号"
    if page.locator('iframe[src*="captcha"]:visible, .Captcha:visible, .SignFlow:visible').count():
        return "页面出现登录或验证提示"
    return ""


def read_visible_comments(bot, page, info):
    """A missing panel means unknown, never an empty discussion."""
    status = []

    def on_response(response):
        if response.status in (401, 403, 429) and "/root_comment" in response.url:
            if f"/{info['object_id']}/" in urlsplit(response.url).path:
                status.append(response.status)

    page.on("response", on_response)
    try:
        if info.get("commentable") is False:
            print("  当前作品已关闭评论。")
            return None
        scope = bot._work_scope(page, info["url"])
        if scope.get_by_text(re.compile(r"^(?:评论已关闭|作者已关闭评论|评论功能已关闭|仅允许关注者评论)$")).first.is_visible():
            return None
        if info.get("reply_count") == 0 and scope.locator("button:visible").filter(
                has_text=re.compile(r"^[\s\u200b]*(?:添加评论|0\s*条评论)[\s\u200b]*$")).count() == 1:
            return []
        panel = bot._open_comments(page, info["url"])
        collected = {}
        pages = max(1, int(bot.flt.get("reply_scan_pages", 2)))
        for step in range(pages):
            if bot.stop_event and bot.stop_event.is_set():
                return None
            if step:
                latest = panel.get_by_text("最新", exact=True).first
                if step == 1 and latest.is_visible():
                    latest.click(timeout=2500)
                else:
                    panel.hover(timeout=2000)
                    page.mouse.wheel(0, 950)
            page.wait_for_timeout(950)
            if status:
                return None
            items = panel.locator(".CommentContent:visible").evaluate_all(THREAD_ITEMS)
            for item in items:
                item["ctime"] = parse_cn_time(item.pop("date"), now_ts()) or 0
                if item["id"] and item["text"]:
                    collected[item["id"]] = item
            if info.get("reply_count") and len(collected) >= info["reply_count"]:
                break
            if not collected and panel.get_by_text(re.compile(r"还没有评论|暂无评论|暂无内容")).first.is_visible():
                return [] if not info.get("reply_count") else None
        return list(collected.values()) or None
    except Exception as exc:
        print(f"  [warn] 评论区尚未确认 {info['url']}  {str(exc).splitlines()[0][:90]}")
        return None
    finally:
        page.remove_listener("response", on_response)
        problem = access_problem(page, status[0] if status else None)
        if problem:
            bot.publish_paused = True
            print(f"  [!] 知乎{problem}，已暂停本次任务。请在网页核对登录和评论权限。")

