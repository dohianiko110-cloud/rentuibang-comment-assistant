import copy
import json
import sys
from pathlib import Path


def _base_dir():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


ROOT = _base_dir()


def _default_config_path():
    p = ROOT / "config.json"
    if p.exists():
        return p
    mp = getattr(sys, "_MEIPASS", None)
    if mp:
        q = Path(mp) / "config.json"
        if q.exists():
            return q
    return p

DEFAULT_CONFIG = {
    "brand": "任推邦",
    "reporter_name": "冰岛",
    "manifest_image_mode": "one_cell",
    "limits": {"per_day_per_platform": 10, "max_per_run": 5},
    "filter": {
        "active_days": 14,
        "recent_comment_days": 7,
        "reply_scan_pages": 2,
        "max_candidates_per_keyword": 12,
        "max_checks_per_category": 12,
        "search_scroll_rounds": 3,
        "keywords_per_run": 3,
        "search_pages": 2,
        "recheck_days": 3,
        "competitor_markers": ["任推邦", "任推帮"],
    },
    "delay": {"min_sec": 8, "max_sec": 20, "page_min_sec": 1.5, "page_max_sec": 3.5},
    "bilibili": {
        "reporter_name": "冰岛",
        "profile_dir": "profiles/bilibili",
        "headless": False,
        "dom_fallback": True,
        "exclude_keywords": ["任推邦"],
        "categories": {},
    },
    "zhihu": {
        "reporter_name": "谭斌",
        "profile_dir": "profiles/zhihu",
        "newest_first": True,
        "max_search_rounds": 4,
        "headless": False,
        "dom_fallback": True,
        "exclude_keywords": ["任推邦"],
        "categories": {},
    },
    "paths": {
        "db": "data/state.db",
        "evidence_dir": "output/evidence",
        "manifest_dir": "output/manifests",
        "log_dir": "output/logs",
    },
}


def _merge(dst, src):
    for k, v in src.items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            _merge(dst[k], v)
        else:
            dst[k] = copy.deepcopy(v)


def load_config(path=None):
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    p = Path(path) if path else _default_config_path()
    if p.exists():
        with p.open("r", encoding="utf-8") as f:
            _merge(cfg, json.load(f))
    for key in ("bilibili", "zhihu"):
        pd = Path(cfg[key]["profile_dir"])
        if not pd.is_absolute():
            cfg[key]["profile_dir"] = str(ROOT / pd)
    for k, v in list(cfg["paths"].items()):
        pv = Path(v)
        cfg["paths"][k] = pv if pv.is_absolute() else (ROOT / pv)
    return cfg


def category_keywords(cat):
    """Return the deduplicated keyword pool for one category.

    New configs use ``keywords`` (list); older single-keyword configs with only
    ``keyword`` keep working unchanged.
    """
    raw = (cat or {}).get("keywords")
    if isinstance(raw, str):
        raw = [raw]
    out, seen = [], set()
    for item in raw or []:
        kw = str(item or "").strip()
        if kw and kw not in seen:
            seen.add(kw)
            out.append(kw)
    if not out:
        legacy = str((cat or {}).get("keyword") or "").strip()
        if legacy:
            out.append(legacy)
    return out


def prepare_dirs(cfg):
    paths = cfg["paths"]
    for k in ("evidence_dir", "manifest_dir", "log_dir"):
        Path(paths[k]).mkdir(parents=True, exist_ok=True)
    Path(paths["db"]).parent.mkdir(parents=True, exist_ok=True)
