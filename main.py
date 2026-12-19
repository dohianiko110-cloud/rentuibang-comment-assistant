import argparse
import sys
from pathlib import Path

from rlb.config import load_config, prepare_dirs
from rlb.store import Store
from rlb.util import extract_work_id, today_str
from rlb.runner import run_to_limit


def make_bot(platform, cfg, store, dry_run=False):
    if platform == "bilibili":
        from rlb.bilibili import BilibiliBot

        return BilibiliBot(cfg, store, dry_run=dry_run)
    if platform == "zhihu":
        from rlb.zhihu import ZhihuBot

        return ZhihuBot(cfg, store, dry_run=dry_run)
    raise SystemExit(f"未知平台: {platform}")


def cmd_login(args):
    cfg = load_config(args.config)
    prepare_dirs(cfg)
    store = Store.from_config(cfg)
    bot = make_bot(args.platform, cfg, store, False)
    with bot:
        ok = bot.ensure_login(interactive=True)
    store.close()
    print(f"[{args.platform}] 登录状态: {'OK，Cookie 已保存在本地 profile' if ok else '未登录'}")


def cmd_run(args):
    cfg = load_config(args.config)
    prepare_dirs(cfg)
    store = Store.from_config(cfg)
    platforms = ["bilibili", "zhihu"] if args.platform == "all" else [args.platform]
    grand_total = 0
    for plat in platforms:
        bot = make_bot(plat, cfg, store, args.dry_run)
        with bot:
            if not bot.ensure_login(interactive=True):
                print(f"[{plat}] 未登录，跳过。请先运行: python main.py login --platform {plat}")
                continue
            cats = list(bot.categories().keys())
            if args.category:
                cats = [c for c in cats if c == args.category]
                if not cats:
                    print(f"[{plat}] 未知类别 {args.category}。可选: {', '.join(bot.categories().keys())}")
                    continue
            per_run = int(args.limit) if args.limit is not None else int(cfg["limits"].get("max_per_run", 5))
            posted = len(run_to_limit(bot, cats, per_run))
            grand_total += posted
            if args.dry_run:
                print(f"[{plat}] 干跑共命中 {bot.preview_count} 条，未发布。")
            else:
                print(f"[{plat}] 本次完成 {posted} 条")
    if not args.dry_run:
        paths = store.export_manifests(today_str(), platforms=platforms)
        for path in paths:
            print(f"当日回填清单已更新: {path}")
        print(
            "提醒: 当天的评论务必当天在任推邦项目页「提交回填」（填作品链接+上传 output/evidence 对应截图）；"
            "评论保留到 T+7 结算后，并继续留满一个自然月。"
        )
    print(f"总计新增: {grand_total} 条" + ("（dry-run 不产生记录）" if args.dry_run else ""))
    store.close()


def cmd_status(args):
    cfg = load_config(args.config)
    store = Store.from_config(cfg)
    per_day = cfg["limits"].get("per_day_per_platform", 10)
    day = today_str()
    print(f"日期: {day}    每日上限: 每平台 {per_day} 条")
    for plat in ("bilibili", "zhihu"):
        used = store.count_today(plat, day)
        total = store.count_total(plat)
        reserved = store.count_today(plat, day, include_pending=True)
        print(f"  {plat:<9} 今日确认 {used}/{per_day}   待核对 {reserved-used}   可新增 {max(0,per_day-reserved)}   历史累计 {total}")
    rows = store.recent_records(10)
    if rows:
        print("\n最近 10 条:")
        for r in reversed(rows):
            print(
                f"  [{r['day']}] {r['platform']} {r['category']} {r['work_id']} "
                f"{r['status']} comment_id={r['comment_id']} {r['work_url']}"
            )
    paths = store.export_manifests(day)
    if paths:
        for path in paths:
            print(f"\n当日回填清单: {path}")
    else:
        print("\n当日暂无记录（尚未生成回填清单）")
    store.close()


def cmd_manifest(args):
    cfg = load_config(args.config)
    prepare_dirs(cfg)
    store = Store.from_config(cfg)
    plats = ["bilibili", "zhihu"] if getattr(args, "platform", None) == "all" else (
        [args.platform] if getattr(args, "platform", None) else None
    )
    paths = store.export_manifests(args.date or today_str(), platforms=plats)
    for path in paths:
        print(path)
    store.close()


def cmd_block(args):
    cfg = load_config(args.config)
    prepare_dirs(cfg)
    store = Store.from_config(cfg)
    urls = []
    if args.url:
        urls.append(args.url)
    if args.file:
        text = Path(args.file).read_text(encoding="utf-8")
        urls += [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    added = 0
    for u in urls:
        wid = extract_work_id(args.platform, u)
        if not wid:
            print(f"无法识别作品链接: {u}")
            continue
        if store.block_work(args.platform, wid, u):
            added += 1
        else:
            print(f"已在跳过名单: {wid}")
    print(f"已加入跳过名单 {added} 条")
    store.close()


def build_parser():
    p = argparse.ArgumentParser(description="B站/知乎 网盘拉新评论推广自动化")
    p.add_argument("--config", default=None, help="config.json 路径（默认脚本同目录）")
    sub = p.add_subparsers(dest="cmd", required=True)

    lp = sub.add_parser("login", help="打开浏览器完成登录并保存 Cookie profile")
    lp.add_argument("--platform", required=True, choices=["bilibili", "zhihu"])
    lp.set_defaults(func=cmd_login)

    rp = sub.add_parser("run", help="搜索→筛选→评论→取证→入库→生成回填清单")
    rp.add_argument("--platform", required=True, choices=["bilibili", "zhihu", "all"])
    rp.add_argument("--category", default=None, help="指定场景类别，如 c1_wangtui（默认跑全部）")
    rp.add_argument("--limit", type=int, default=None, help="本次每个平台最多发布条数（叠加上限10/天/平台）")
    rp.add_argument("--dry-run", action="store_true", help="只筛选并打印拟评论，不发布、不入库")
    rp.set_defaults(func=cmd_run)

    sp = sub.add_parser("status", help="查看今日用量、最近记录与回填清单路径")
    sp.set_defaults(func=cmd_status)

    mp = sub.add_parser("manifest", help="导出指定日期的回填清单")
    mp.add_argument("--date", default=None, help="YYYY-MM-DD，默认今天")
    mp.add_argument("--platform", default=None, choices=["bilibili", "zhihu", "all"], help="可选指定导出平台")
    mp.set_defaults(func=cmd_manifest)

    bp = sub.add_parser("block", help="把已提交过/不想做的作品链接加入本地跳过名单")
    bp.add_argument("--platform", required=True, choices=["bilibili", "zhihu"])
    bp.add_argument("--url", default=None, help="单个作品链接")
    bp.add_argument("--file", default=None, help="每行一个链接的 txt 文件")
    bp.set_defaults(func=cmd_block)
    return p


def main(argv=None):
    if not sys.stdout.isatty():
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
