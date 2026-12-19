import datetime
import random
import re
import time
from html import unescape

TZ = datetime.timezone(datetime.timedelta(hours=8))


def now_dt():
    return datetime.datetime.now(TZ)


def now_ts():
    return int(now_dt().timestamp())


def fmt_ts(ts):
    if not ts:
        return ""
    return datetime.datetime.fromtimestamp(int(ts), TZ).strftime("%Y-%m-%d %H:%M:%S")


def today_str():
    return now_dt().strftime("%Y-%m-%d")


def interruptible_sleep(seconds, stop_event=None):
    """Sleep up to `seconds`, returning True early if `stop_event` is set."""
    sec = max(0.0, float(seconds))
    if stop_event is not None:
        return bool(stop_event.wait(sec))
    time.sleep(sec)
    return False


def human_delay(min_s=1.0, max_s=3.0, stop_event=None):
    return interruptible_sleep(random.uniform(float(min_s), float(max_s)), stop_event=stop_event)


def sleep_between_actions(delay_cfg, stop_event=None):
    return human_delay(
        delay_cfg.get("min_sec", 8),
        delay_cfg.get("max_sec", 20),
        stop_event=stop_event,
    )


def strip_html(text):
    if not text:
        return ""
    t = re.sub(r"<br\s*/?>", "\n", str(text), flags=re.I)
    t = re.sub(r"</p\s*>", "\n", t, flags=re.I)
    t = re.sub(r"<[^>]+>", "", t)
    t = unescape(t)
    t = re.sub(r"[ \t\r\f\v]+", " ", t)
    t = re.sub(r"\n{2,}", "\n", t)
    return t.strip()


def snippet(text, n=20):
    if not text:
        return ""
    t = re.sub(r"\s+", " ", strip_html(str(text))).strip()
    if len(t) > n:
        t = t[:n] + "…"
    return t


def norm_ts(value):
    """Normalize epoch seconds / millis / [sec, nano] to int seconds."""
    if value is None:
        return 0
    if isinstance(value, (list, tuple)):
        value = value[0] if value else 0
    try:
        v = int(float(value))
    except (TypeError, ValueError):
        return 0
    if v > 10**12:
        v //= 1000
    if v > 10**11:
        v //= 1000
    return v


CN_TIME_RE = re.compile(
    r"("
    r"\d{4}[-/年.]\d{1,2}[-/月.]\d{1,2}日?(?:\s*\d{1,2}:\d{2}(?::\d{2})?)?"
    r"|(?:今天|昨天|前天)\s*\d{1,2}:\d{2}"
    r"|\d{1,2}[-/月]\d{1,2}日?(?:\s*\d{1,2}:\d{2})?"
    r"|\d+\s*天前"
    r"|\d+\s*小时前"
    r"|\d+\s*分钟前"
    r"|\d+\s*秒前"
    r"|刚刚|昨天|前天"
    r")"
)


def extract_cn_time_str(text):
    """Return the first matched Chinese date/time substring, or ''."""
    if not text:
        return ""
    m = CN_TIME_RE.search(str(text))
    return m.group(1) if m else ""


def extract_work_id(platform, url):
    """Extract canonical work_id from a Bilibili or Zhihu URL."""
    u = str(url or "").strip()
    if not u:
        return ""
    if platform == "bilibili":
        m = re.search(r"(BV[0-9A-Za-z]{10})", u)
        return m.group(1) if m else ""
    m = re.search(r"zhihu\.com/question/\d+/answer/(\d+)", u)
    if m:
        return f"answer_{m.group(1)}"
    m = re.search(r"zhuanlan\.zhihu\.com/p/(\d+)", u) or re.search(r"zhihu\.com/p/(\d+)", u)
    if m:
        return f"article_{m.group(1)}"
    return ""


def parse_cn_time(text, ref_ts=None):
    """Parse common Chinese relative/absolute time strings into epoch seconds."""
    if not text:
        return None
    t = str(text).strip()
    ref = int(ref_ts or now_ts())
    ref_dt = datetime.datetime.fromtimestamp(ref, TZ)

    m = re.search(
        r"(\d{4})[-/年.](\d{1,2})[-/月.](\d{1,2})日?(?:\s*(\d{1,2}):(\d{2})(?::(\d{2}))?)?", t
    )
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        hh = int(m.group(4) or 0)
        mm = int(m.group(5) or 0)
        ss = int(m.group(6) or 0)
        try:
            return int(datetime.datetime(y, mo, d, hh, mm, ss, tzinfo=TZ).timestamp())
        except ValueError:
            return None

    m = re.search(r"(\d+)\s*秒前", t)
    if m:
        return ref - int(m.group(1))

    if "刚刚" in t:
        return ref - 10

    m = re.search(r"(\d+)\s*分钟前", t)
    if m:
        return ref - int(m.group(1)) * 60

    m = re.search(r"(\d+)\s*小时前", t)
    if m:
        return ref - int(m.group(1)) * 3600

    if "今天" in t:
        m = re.search(r"(\d{1,2}):(\d{2})", t)
        if m:
            try:
                base = ref_dt.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0)
                return int(base.timestamp())
            except ValueError:
                return None

    if "昨天" in t or "前天" in t:
        days = 1 if "昨天" in t else 2
        base = ref_dt.replace(hour=12, minute=0, second=0, microsecond=0) - datetime.timedelta(days=days)
        m = re.search(r"(\d{1,2}):(\d{2})", t)
        if m:
            try:
                base = base.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0)
            except ValueError:
                return None
        return int(base.timestamp())

    m = re.search(r"(\d+)\s*天前", t)
    if m:
        return ref - int(m.group(1)) * 86400

    m = re.search(r"(\d{1,2})[-/月](\d{1,2})日?(?:\s*(\d{1,2}):(\d{2}))?", t)
    if m:
        mo, d = int(m.group(1)), int(m.group(2))
        hh = int(m.group(3) or 0)
        mm = int(m.group(4) or 0)
        y = ref_dt.year
        try:
            dt = datetime.datetime(y, mo, d, hh, mm, 0, tzinfo=TZ)
            if dt > ref_dt + datetime.timedelta(days=1):
                dt = dt.replace(year=y - 1)
            return int(dt.timestamp())
        except ValueError:
            return None
    return None
