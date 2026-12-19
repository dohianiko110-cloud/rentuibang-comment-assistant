"""Search-card triage shared by both platforms. Detail checks remain authoritative."""
from collections import Counter
from datetime import datetime
import re

from .relevance import assess_work, normalize, prioritize
from .util import now_ts, parse_cn_time, today_str


BILI_CARDS = """() => Array.from(document.querySelectorAll('a[href*="/video/BV"]')).map(a => {
    const card = a.closest('.bili-video-card, .video-item, .video-list-item');
    const h = card?.querySelector('h3, .bili-video-card__info--tit, .title');
    const date = card?.querySelector('.bili-video-card__info--date, .pubdate, time');
    const heading = h?.getAttribute('title') || h?.innerText || '';
    return {href: a.href, heading, title: a.getAttribute('title') || a.innerText || '',
            date: date?.getAttribute('datetime') || date?.innerText || ''};
})"""

ZHIHU_CARDS = """() => Array.from(document.querySelectorAll('a[href*="/answer/"], a[href*="/p/"]')).map(a => {
    const card = a.closest('.ContentItem, .SearchResult-Card, .List-item');
    const h = card?.querySelector('h2, .ContentItem-title');
    const date = card?.querySelector('meta[itemprop="datePublished"], time, .SearchItem-time, .ContentItem-time');
    const reply = card?.querySelector('button[class*="Comment"], button[aria-label*="评论"]')
        || Array.from(card?.querySelectorAll('button.ContentItem-action') || []).find(b => b.innerText.includes('评论'));
    return {href: a.href, heading: h?.innerText || '', title: a.innerText || '',
            date: date?.getAttribute('content') || date?.getAttribute('datetime') || date?.innerText || '',
            reply: reply?.innerText || reply?.getAttribute('aria-label') || ''};
})"""


def card_fields(anchor):
    heading = (anchor.get("heading") or "").strip()
    title = re.sub(r"\s+", " ", heading or anchor.get("title") or anchor.get("text") or "").strip()
    raw = str(anchor.get("date") or "").strip()
    timestamp = None
    if raw:
        try:
            if "T" in raw:
                timestamp = int(datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp())
            else:
                timestamp = parse_cn_time(raw)
        except (ValueError, OverflowError, OSError):
            pass
    reply = normalize(anchor.get("reply"))
    return {"title": title, "full_title": bool(heading and "…" not in heading and "..." not in heading),
            "card_ts": timestamp, "empty_hint": reply in ("添加评论", "0条评论", "0评论")}


def card_priority(cand, category, cat, excluded, cutoff, platform=""):
    """None means the complete heading alone rules out this category."""
    title = cand.get("title") or ""
    trusted = bool(title and cand.get("full_title"))
    topic = assess_work(platform, category, title, cat=cat)
    if trusted:
        if any(k and k in title for k in excluded):
            return None
        # Team evidence can be supplied by the introduction after opening the work.
        if platform == "zhihu" and topic.action in ("question", "complaint") and cand.get("empty_hint"):
            return None
        if topic.action == "skip" and not topic.needs_body:
            return None
    ts = cand.get("card_ts") or 0
    if ts > now_ts() + 86400:
        ts = 0
    needs_reply = topic.action in ("complaint", "question") or category in ("c3_cheat", "c4_tool")
    old = bool(ts and ts < cutoff)
    low = old or (needs_reply and cand.get("empty_hint", False))
    if topic.action == "question" and (category == "c1_wangtui" or (platform == "zhihu" and category == "c2_team")):
        low = True
    # Never reject a card on age alone. Older works may have active discussions.
    # Prioritize recent works with an empty discussion for direct comments.
    # The detail page still verifies the count, permissions and existing posts.
    empty_direct = (platform == "zhihu" and topic.action == "post" and
                    bool(ts) and not old and cand.get("empty_hint", False))
    return (int(low), int(topic.action == "skip"), int(not bool(ts)) if not low else int(old),
            int(needs_reply), int(not empty_direct), -ts)


def certificate_problem(bot, exc):
    match = re.search(r"ERR_CERT_[A-Z_]+|CERTIFICATE_VERIFY_FAILED", str(exc))
    if not match:
        return False
    reason = f"网络证书校验失败（{match[0]}），请检查系统时间、代理或网络连接"
    bot.publish_paused = True
    session = getattr(bot, "run_session", None)
    if session:
        session.stopped = reason
    print(f"  [!] {reason}。已暂停本次任务，未将作品判为过期。")
    return True


def run_candidates(bot, key, cat, keywords, limit, page_delay, action_delay):
    platform = bot.platform
    label = f"[{platform}/{key}]"
    store = bot.store
    cfg = bot.flt
    budget = max(1, int(cfg.get("max_checks_per_category", 12) or 12))
    cap = max(1, int(cfg.get("max_candidates_per_keyword", 12) or 12))
    if platform == "bilibili":
        cap *= max(1, int(cfg.get("search_pages", 2) or 1))
    cooldown = max(0, int(cfg.get("recheck_days", 3) or 0))
    excluded = bot.cfg[platform].get("exclude_keywords", [])
    cutoff = now_ts() - min(14, max(1, int(cfg.get("active_days", 14)))) * 86400
    preview_start = bot.preview_count
    bot.topic_skips = bot.intent_skips = 0
    stats = Counter()
    searches = set()
    interrupted = False
    seen, reserved, created = set(), [], []
    session = getattr(bot, "run_session", None)
    session_seen = session.seen if session else None
    if session_seen is not None:
        seen.update(session_seen.setdefault(key, set()))
        seen.update(session_seen.setdefault("*", set()))
    per_word = {kw: Counter() for kw in keywords}

    def matches():
        return bot.preview_count - preview_start if bot.dry_run else len(created)

    def stopped():
        if session and not session.stopped:
            if today_str() != session.day:
                session.stopped = "已跨日，停止本次任务"
        return interrupted or bool(session and session.stopped) or bool(bot.stop_event and bot.stop_event.is_set())

    def finished():
        return (stopped() or getattr(bot, "publish_paused", False) or
                matches() >= limit or stats["checked"] >= budget)

    def inspect(item):
        nonlocal interrupted
        _, word, candidate = item
        stats["checked"] += 1
        per_word[word]["checked"] += 1
        if session_seen is not None:
            session.checked += 1
            session_seen[key].add(str(candidate["work_id"]))
        before = matches()
        try:
            rec = bot._process_candidate(key, cat, candidate, keyword=word)
        except Exception as exc:
            if not certificate_problem(bot, exc):
                print(f"  [!] 处理 {candidate['work_id']} 异常: {str(exc).splitlines()[0][:180]}")
            rec = None
        if rec:
            created.append(rec)
            if session:
                session.after_post = True
        if session_seen is not None and matches() > before:
            session_seen["*"].add(str(candidate["work_id"]))
        per_word[word]["matches"] += matches() - before
        if finished():
            return
        if rec and action_delay(bot.delay, bot.stop_event):
            interrupted = True
            return
        if session:
            session.after_post = False
        if page_delay(bot.delay.get("page_min_sec", 1.5), bot.delay.get("page_max_sec", 3.5), bot.stop_event):
            interrupted = True

    for i, kw in enumerate(keywords):
        if finished():
            break
        if session:
            session.searches += 1
        try:
            cards = bot.search(kw)
        except Exception as exc:
            if not certificate_problem(bot, exc):
                print(f"{label} 关键词「{kw}」搜索异常: {str(exc).splitlines()[0][:180]}")
            cards = None
        if stopped() or bot.publish_paused:
            break
        if session:
            session.empty_searches = 0 if cards else session.empty_searches + 1
            if session.empty_searches >= 3:
                session.stopped = "连续 3 次搜索未读取到作品，请核对搜索页、登录状态或网络"
                print(f"  [warn] {session.stopped}")
                break
        if cards is None:
            continue
        if not bot.dry_run and (cards or not session):
            store.touch_keyword(platform, key, kw)
        searches.add(kw)
        usable = []
        filtered = 0
        local_ids = set()
        for cand in prioritize(cards, key, cat):
            wid = str(cand.get("work_id") or "")
            if not wid or wid in seen or wid in local_ids:
                continue
            rank = card_priority(cand, key, cat, excluded, cutoff, platform)
            if rank is None:
                filtered += 1
                continue
            if store.work_exists(platform, wid):
                seen.add(wid)
                stats["known"] += 1
                continue
            if store.recently_checked(platform, wid, cooldown):
                seen.add(wid)
                stats["cool"] += 1
                continue
            local_ids.add(wid)
            usable.append((rank, kw, cand))
        usable.sort(key=lambda row: row[0])
        pool = usable[:cap]
        seen.update(str(row[2]["work_id"]) for row in pool)
        stats["filtered"] += filtered
        print(f"{label} 「{kw}」搜索结果 {len(cards)} 个，标题排除 {filtered} 个，候选 {len(pool)} 个")
        left = len(keywords) - i
        quota = (budget - stats["checked"] + left - 1) // left
        # Try current, relevant works immediately. Save old cards and overflow for later.
        for item in pool:
            if finished():
                break
            if quota and item[0][0] == 0:
                inspect(item)
                quota -= 1
            else:
                reserved.append(item)

    for item in sorted(reserved, key=lambda row: row[0]):
        if finished():
            break
        inspect(item)
    if bot.stop_event and bot.stop_event.is_set():
        print(f"{label} 收到停止信号，终止后续候选")
    result = f"干跑命中 {matches()} 条，未发布" if bot.dry_run else f"本轮完成 {len(created)} 条"
    print(f"{label} {result}（实际检查 {stats['checked']} 个，历史已做跳过 {stats['known']} 个，冷却期跳过 {stats['cool']} 个）")
    print(f"  筛选统计：搜索页排除 {stats['filtered']} 个，详情主题不符 {bot.topic_skips} 个，未匹配有效提问或投诉 {bot.intent_skips} 个")
    outcome = "命中" if bot.dry_run else "完成"
    for kw, counts in per_word.items():
        if kw in searches:
            print(f"  关键词「{kw}」检查 {counts['checked']} 个，{outcome} {counts['matches']} 条")
    if matches():
        print(f"  平均检查 {stats['checked'] / matches():.1f} 个作品{outcome} 1 条")
    return created
