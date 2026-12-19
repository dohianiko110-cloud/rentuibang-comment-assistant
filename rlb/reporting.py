"""Local tracking only. Generating a spreadsheet never marks a row submitted."""
from pathlib import Path
from .util import fmt_ts, now_ts, today_str


def marked_ids(store, day):
    exists = store.conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='reported'").fetchone()
    if not exists:
        return set()
    return {r[0] for r in store.conn.execute(
        "SELECT c.id FROM comments c JOIN reported r ON r.comment_id=c.id "
        "WHERE c.day=? AND c.status='posted'", (day,))}


def set_reported(store, record_id, done):
    row = store.conn.execute("SELECT * FROM comments WHERE id=? AND status='posted'", (record_id,)).fetchone()
    if not row or row["day"] != today_str():
        raise ValueError("只处理今天已核对的评论。")
    if done and ("任推邦" not in (row["comment_text"] or "") or not Path(row["screenshot"] or "").is_file()):
        raise ValueError("请先确认评论中的任推邦品牌和取证截图。")
    with store.conn:
        store.conn.execute("CREATE TABLE IF NOT EXISTS reported (comment_id INTEGER PRIMARY KEY, marked_at TEXT)")
        if done:
            store.conn.execute("INSERT OR IGNORE INTO reported VALUES (?,?)", (record_id, fmt_ts(now_ts())))
        else:
            store.conn.execute("DELETE FROM reported WHERE comment_id=?", (record_id,))


def daily_counts(store, platform, day, limit):
    done = store.count_today(platform, day)
    used = store.count_today(platform, day, include_pending=True)
    return done, used - done, max(0, limit - used)


def today_rows(store, day):
    done = marked_ids(store, day)
    rows = store.records_for_day(day)
    for row in rows:
        row["reported"] = row["id"] in done
        if "任推邦" not in (row["comment_text"] or ""):
            row["flag"] = "检查品牌"
        elif not Path(row["screenshot"] or "").is_file():
            row["flag"] = "截图缺失"
        else:
            row["flag"] = "已标记回填" if row["reported"] else "待回填"
    return rows

