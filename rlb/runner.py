"""A bounded run shared by the desktop and command-line entry points."""
from collections import Counter, deque
from dataclasses import dataclass, field
import traceback

from .config import category_keywords
from .selection import run_candidates
from .util import sleep_between_actions, today_str


@dataclass
class Session:
    day: str
    keywords: dict = field(default_factory=dict)
    seen: dict = field(default_factory=dict)
    reasons: Counter = field(default_factory=Counter)
    checked: int = 0
    searches: int = 0
    empty_searches: int = 0
    unreadable: int = 0
    after_post: bool = False
    stopped: str = ""


def quota(bot, day):
    ceiling = min(10, max(0, int(bot.limits.get("per_day_per_platform", 10))))
    used = bot.store.count_today(bot.platform, day, include_pending=True)
    return used, max(0, ceiling - used)


def halted(bot):
    session = getattr(bot, "run_session", None)
    if session and not session.stopped:
        if bot.stop_event and bot.stop_event.is_set():
            session.stopped = "已手动停止"
        elif bot.publish_paused:
            session.stopped = "已暂停，请查看上方提示"
        elif today_str() != session.day:
            session.stopped = "已跨日，停止本次任务，请按新日期重新开始"
    return bool((session and session.stopped) or bot.publish_paused or
                (bot.stop_event and bot.stop_event.is_set()))


def ready_to_submit(bot, work_id):
    if bot.dry_run or halted(bot):
        return False
    session = getattr(bot, "run_session", None)
    if session:
        if quota(bot, session.day)[1] <= 0:
            session.stopped = "今日额度已用完"
            return False
        if bot.store.work_exists(bot.platform, work_id):
            print("  skip: 作品已入库或加入跳过名单")
            return False
    return True


def run_category(bot, key, limit, page_delay, action_delay):
    """Process one group of keywords. A direct caller can still run just one group."""
    if halted(bot):
        return []
    session = getattr(bot, "run_session", None)
    used, remaining = quota(bot, session.day if session else today_str())
    limit = max(0, int(limit))
    if not bot.dry_run:
        limit = min(limit, remaining)
    label = f"[{bot.platform}/{key}]"
    if not limit:
        print(f"{label} 本次可用额度为 0，跳过")
        return []
    cat = bot.categories()[key]
    pool = category_keywords(cat)
    if session:
        used_words = session.keywords.setdefault(key, set())
        pool = [word for word in pool if word not in used_words]
    if not pool:
        print(f"{label} 没有可用的新关键词，跳过")
        return []
    n = max(1, int(bot.flt.get("keywords_per_run", 3) or 3))
    words = bot.store.pick_keywords(bot.platform, key, pool, n, rng=bot.rng)
    if session:
        used_words.update(words)
    print(f"{label} 本轮关键词 {len(words)}/{len(pool)} 个：" + " ｜ ".join(words)
          + f"（今日已用 {used}，本次上限 {limit}）")
    return run_candidates(bot, key, cat, words, limit, page_delay, action_delay)


def run_to_limit(bot, categories, limit):
    """Use the operator's categories only. Never retry a submission or a paused run."""
    if getattr(bot, "run_session", None) is not None:
        raise RuntimeError("当前任务尚未结束")
    requested = max(0, int(limit))
    run = bot.run_session = Session(today_str())
    preview_start = bot.preview_count
    records = []
    platform = bot.platform

    def count():
        return bot.preview_count - preview_start if bot.dry_run else len(records)

    try:
        used, left = quota(bot, run.day)
        target = requested if bot.dry_run else min(requested, left)
        rounds = max(1, min(4, int(bot.cfg[platform].get("max_search_rounds", 1))))
        keys = list(dict.fromkeys(categories))
        print(f"[{platform}] 今日已占用 {used} 条，可用 {left} 条，"
              f"本次{'预览' if bot.dry_run else '最多新增'} {target} 条。")
        queue = deque(keys)
        attempts, empty = Counter(), Counter()
        while queue and not halted(bot) and count() < target:
            key = queue.popleft()
            remain = target - count()
            if not bot.dry_run:
                remain = min(remain, quota(bot, run.day)[1])
                if not remain:
                    run.stopped = "今日额度已用完"
                    break
            if run.after_post:
                if sleep_between_actions(bot.delay, bot.stop_event):
                    run.stopped = "已手动停止"
                    break
                run.after_post = False
            before = count()
            attempts[key] += 1
            print(f"[{platform}/{key}] 第 {attempts[key]}/{rounds} 轮，距离本次目标还差 {remain} 条。")
            try:
                records.extend(bot.run_category(key, remain))
            except Exception:
                print(f"[{platform}/{key}] 执行异常，已停止本次任务。")
                traceback.print_exc()
                run.stopped = "执行异常"
                break
            # Continue a productive category first. Give others a turn after an empty group.
            gained = count() - before
            empty[key] = 0 if gained else empty[key] + 1
            if attempts[key] < rounds and any(
                    kw not in run.keywords.get(key, ()) for kw in category_keywords(bot.categories()[key])):
                if gained:
                    queue.appendleft(key)
                elif empty[key] < 2 or len(keys) == 1:
                    queue.append(key)
        if not queue and count() < target and not halted(bot):
            run.stopped = "已完成本次搜索，合格作品不足"
        halted(bot)
        why = run.stopped or ("今日额度已用完" if not target and not bot.dry_run and not left
                              else "已达到本次目标" if count() >= target else "已达搜索轮数上限，合格作品不足")
        print(f"[{platform}] {why}。共搜索 {run.searches} 个词，检查 {run.checked} 个作品，"
              f"{'预览命中' if bot.dry_run else '取证完成'} {count()}/{target} 条。")
        if run.reasons:
            print("  主要跳过原因：" + "，".join(f"{k} {v} 个" for k, v in run.reasons.most_common(6)))
        if not bot.dry_run:
            used, left = quota(bot, run.day)
            confirmed = bot.store.count_today(platform, run.day)
            print(f"[{platform}] {run.day} 已确认 {confirmed} 条，待核对 {used - confirmed} 条，"
                  f"还可新增 {left} 条。请当天完成回填。")
        return records
    finally:
        bot.run_session = None
