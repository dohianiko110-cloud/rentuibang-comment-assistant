"""Validate visible time and identity on the same comment before taking a screenshot."""
import re
from .evidence import annotate_comment_box, JS_FIND_COMMENT_BOX
from .util import now_ts, parse_cn_time, fmt_ts


JS_COMMENT_META = r"""
(el, platform) => {
  const up = n => n.parentElement || n.getRootNode()?.host;
  const bili = platform === 'bilibili';
  const selector = bili ? 'bili-comment-reply-renderer,bili-comment-renderer,.sub-reply-item,.reply-item'
                        : '[data-id]';
  let item = el;
  while (item && !item.matches(selector)) item = up(item);
  if (!item || el.closest('[contenteditable=true], textarea')) return null;
  const visible = e => {
    const r = e.getBoundingClientRect();
    if (!r.width || !r.height || r.top < 0 || r.bottom > innerHeight || r.left < 0 || r.right > innerWidth)
      return false;
    const x = r.left+r.width/2, y = r.top+r.height/2;
    let hit = document.elementFromPoint(x,y);
    while (hit?.shadowRoot) {
      const child = hit.shadowRoot.elementFromPoint(x,y);
      if (!child || child === hit) break;
      hit = child;
    }
    // Bilibili delegates pointer events to the rich-text wrapper in its shadow tree.
    if (getComputedStyle(e).visibility !== 'visible' || !hit) return false;
    if (bili && hit.matches('#content, #pubdate, #time, bili-rich-text')) {
      for (let n=e; n && n!==item; n=up(n)) if (n===hit) return true;
    }
    while (hit && hit !== e) hit=up(hit);
    return hit === e;
  };
  if (!visible(el)) return null;
  const meta = {times: [], uid: '', cid: item.getAttribute(bili ? 'data-rpid' : 'data-id') || ''};
  const visit = node => {
    for (const n of node.children) {
      if (n.matches(selector) || n.matches('.CommentContent, bili-rich-text, .reply-content, textarea, [contenteditable=true]'))
        continue;
      if (bili && n.matches('a[href*="space.bilibili.com/"]') && !meta.uid) {
        meta.uid = n.href.match(/space\.bilibili\.com\/(\d+)/)?.[1] || '';
      }
      if ((bili ? n.matches('#pubdate, #time, .time, .pubdate, time') :
                    n.matches('span, time, .CommentItemV2-time, .CommentItem-time')) && visible(n)) {
        const text = (n.innerText || '').trim();
        if (text && text.length <= 36) meta.times.push(text);
      }
      if (n.shadowRoot) visit(n.shadowRoot);
      visit(n);
    }
  };
  visit(item.shadowRoot || item);
  return meta;
}
"""


def time_matches(label, expected, at=None):
    """Allow rounding in visible relative times. Absolute dates must be the same day."""
    now = at or now_ts()
    raw = re.sub(r"\s+", "", str(label or "").split("·")[0])
    if not raw or not expected:
        return False
    parsed = parse_cn_time(raw, now)
    if not parsed:
        return False
    if "刚刚" in raw or "秒前" in raw or "分钟前" in raw:
        return abs(expected - parsed) <= 90
    if "小时前" in raw:
        return abs(expected - parsed) <= 3660
    if "天前" in raw:
        return abs(expected - parsed) <= 86460
    if ":" in raw:
        # Keep the space between an absolute date and time when parsing.
        parsed = parse_cn_time(str(label), now)
        return bool(parsed and abs(expected - parsed) <= 90)
    return fmt_ts(parsed)[:10] == fmt_ts(expected)[:10]


def comment_shot(page, locator, platform, cid, timestamp, uid="", recent=False):
    locator.evaluate("el => el.scrollIntoView({block: 'center'})")
    page.wait_for_timeout(550)
    meta = locator.evaluate(JS_COMMENT_META, platform)
    if not meta or not cid:
        return None
    if platform == "bilibili":
        if not uid or str(meta["uid"]) != str(uid):
            return None
        if meta["cid"] and str(meta["cid"]) != str(cid):
            return None
    elif str(meta["cid"]) != str(cid):
        return None
    if not any(time_matches(label, timestamp) for label in meta["times"]):
        return None
    box = locator.evaluate(JS_FIND_COMMENT_BOX)
    raw = page.screenshot()
    color = (12, 139, 104) if recent else (239, 35, 60)
    marked = annotate_comment_box(raw, box, color=color)
    return marked if marked != raw else None

