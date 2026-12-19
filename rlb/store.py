import csv
import io
import os
import random
import re
import sqlite3
import uuid
import zipfile
from pathlib import Path

try:
    from PIL import Image as PILImage
except Exception:
    PILImage = None

try:
    import openpyxl
    from openpyxl.drawing.image import Image as XLImage
    from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, OneCellAnchor, TwoCellAnchor
    from openpyxl.drawing.xdr import XDRPositiveSize2D
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    from openpyxl.utils.units import pixels_to_EMU
except Exception:
    openpyxl = None
    XLImage = None

from .util import fmt_ts, now_ts, today_str

SCHEMA = """
CREATE TABLE IF NOT EXISTS works (
  platform TEXT NOT NULL,
  work_id TEXT NOT NULL,
  url TEXT,
  title TEXT,
  author TEXT,
  pub_ts INTEGER,
  first_seen TEXT,
  PRIMARY KEY (platform, work_id)
);
CREATE TABLE IF NOT EXISTS comments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  platform TEXT NOT NULL,
  work_id TEXT NOT NULL,
  work_url TEXT,
  work_title TEXT,
  author_name TEXT,
  author_id TEXT,
  pub_ts INTEGER,
  category TEXT,
  keyword TEXT,
  target_comment_id TEXT,
  target_comment_author TEXT,
  target_comment_text TEXT,
  comment_text TEXT,
  template_name TEXT,
  comment_id TEXT,
  comment_ts INTEGER,
  screenshot TEXT,
  recency_proof TEXT,
  status TEXT DEFAULT 'posted',
  day TEXT,
  created_at TEXT,
  UNIQUE (platform, work_id)
);
CREATE INDEX IF NOT EXISTS idx_comments_day ON comments(day, platform);
CREATE INDEX IF NOT EXISTS idx_comments_cat ON comments(category, template_name);
CREATE TABLE IF NOT EXISTS keyword_usage (
  platform TEXT NOT NULL,
  category TEXT NOT NULL,
  keyword TEXT NOT NULL,
  last_used INTEGER DEFAULT 0,
  runs INTEGER DEFAULT 0,
  PRIMARY KEY (platform, category, keyword)
);
CREATE TABLE IF NOT EXISTS checked_works (
  platform TEXT NOT NULL,
  work_id TEXT NOT NULL,
  reason TEXT,
  checked_at INTEGER,
  PRIMARY KEY (platform, work_id)
);
"""

COMMENT_FIELDS = [
    "platform",
    "work_id",
    "work_url",
    "work_title",
    "author_name",
    "author_id",
    "pub_ts",
    "category",
    "keyword",
    "target_comment_id",
    "target_comment_author",
    "target_comment_text",
    "comment_text",
    "template_name",
    "comment_id",
    "comment_ts",
    "screenshot",
    "recency_proof",
    "status",
    "day",
    "created_at",
]

MANIFEST_HEADER = [
    "报备唯一标识(姓名)",
    "作品链接",
    "评论截图",
    "评论日期",
]

PLATFORM_LABEL = {
    "bilibili": "B站",
    "zhihu": "知乎",
}

CATEGORY_LABEL = {
    "c1_wangtui": "网推渠道型",
    "c2_team": "团队痕迹型",
    "c3_cheat": "被坑经历型",
    "c4_tool": "工具求取型",
}


def _inject_wps_cell_images(base_xlsx, out_xlsx, cell_images):
    """Inject WPS / Tencent Docs style DISPIMG in-cell images into an openpyxl workbook."""
    pic_nodes = []
    rel_nodes = []
    coord_to_disp = {}

    for idx, coord, disp_id, _raw, orig_w, orig_h in cell_images:
        r_id = f"rId{idx}"
        cx = pixels_to_EMU(max(1, int(orig_w or 1440)))
        cy = pixels_to_EMU(max(1, int(orig_h or 2000)))
        coord_to_disp[coord] = disp_id
        pic_nodes.append(
            f'<etc:cellImage><xdr:pic>'
            f'<xdr:nvPicPr><xdr:cNvPr id="{idx}" name="{disp_id}"/><xdr:cNvPicPr/></xdr:nvPicPr>'
            f'<xdr:blipFill><a:blip r:embed="{r_id}"/><a:stretch><a:fillRect/></a:stretch></xdr:blipFill>'
            f'<xdr:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
            f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></xdr:spPr>'
            f'</xdr:pic></etc:cellImage>'
        )
        rel_nodes.append(
            f'<Relationship Id="{r_id}" '
            f'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
            f'Target="media/image{idx}.png"/>'
        )

    cellimages_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<etc:cellImages '
        'xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:etc="http://www.wps.cn/officeDocument/2017/etCustomData">'
        + "".join(pic_nodes)
        + "</etc:cellImages>"
    )
    cellimages_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(rel_nodes)
        + "</Relationships>"
    )

    def _patch_sheet_cell(match):
        attrs = match.group(1)
        coord = match.group(2)
        inner = match.group(3)
        disp_id = coord_to_disp.get(coord)
        if not disp_id:
            return match.group(0)
        if re.search(r'\bt="[^"]*"', attrs):
            attrs = re.sub(r'\bt="[^"]*"', 't="str"', attrs)
        else:
            attrs = attrs + ' t="str"'
        if re.search(r"<v\b[^>]*>.*?</v>|<v\s*/>", inner, flags=re.DOTALL):
            inner = re.sub(
                r"<v\b[^>]*>.*?</v>|<v\s*/>",
                f'<v>=DISPIMG("{disp_id}",1)</v>',
                inner,
                count=1,
                flags=re.DOTALL,
            )
        else:
            inner = inner + f'<v>=DISPIMG("{disp_id}",1)</v>'
        return f"<c {attrs}>{inner}</c>"

    with zipfile.ZipFile(str(base_xlsx), "r") as zin, zipfile.ZipFile(
        str(out_xlsx), "w", zipfile.ZIP_DEFLATED
    ) as zout:
        for item in zin.infolist():
            fn = item.filename
            if fn in ("xl/cellimages.xml", "xl/_rels/cellimages.xml.rels"):
                continue
            data = zin.read(fn)
            if fn == "[Content_Types].xml":
                s = data.decode("utf-8")
                if 'Extension="png"' not in s:
                    s = s.replace(
                        "</Types>",
                        '<Default Extension="png" ContentType="image/png"/></Types>',
                    )
                if "/xl/cellimages.xml" not in s:
                    s = s.replace(
                        "</Types>",
                        '<Override PartName="/xl/cellimages.xml" '
                        'ContentType="application/vnd.wps-officedocument.cellimage+xml"/></Types>',
                    )
                data = s.encode("utf-8")
            elif fn == "xl/_rels/workbook.xml.rels":
                s = data.decode("utf-8")
                if "cellimages.xml" not in s:
                    nums = [int(m) for m in re.findall(r'Id="rId(\d+)"', s)]
                    next_num = max(nums, default=0) + 1
                    s = s.replace(
                        "</Relationships>",
                        f'<Relationship Id="rId{next_num}" '
                        f'Type="http://www.wps.cn/officeDocument/2020/cellImage" '
                        f'Target="cellimages.xml"/></Relationships>',
                    )
                data = s.encode("utf-8")
            elif fn == "xl/worksheets/sheet1.xml":
                s = data.decode("utf-8")
                s = re.sub(
                    r'<c\s+([^>]*?\br="(C\d+)"[^>]*)>(.*?)</c>',
                    _patch_sheet_cell,
                    s,
                    flags=re.DOTALL,
                )
                data = s.encode("utf-8")
            zout.writestr(item, data)

        zout.writestr("xl/cellimages.xml", cellimages_xml.encode("utf-8"))
        zout.writestr("xl/_rels/cellimages.xml.rels", cellimages_rels_xml.encode("utf-8"))
        for idx, _coord, _disp_id, raw, _ow, _oh in cell_images:
            zout.writestr(f"xl/media/image{idx}.png", raw)


class Store:
    def __init__(
        self,
        db_path,
        manifest_dir=None,
        reporter_name="冰岛",
        reporter_names=None,
        image_mode="one_cell",
    ):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.manifest_dir = Path(manifest_dir) if manifest_dir else self.db_path.parent.parent / "output" / "manifests"
        self.reporter_name = str(reporter_name or "冰岛").strip() or "冰岛"
        self.image_mode = str(image_mode or "one_cell").strip() or "one_cell"
        self.reporter_names = {
            "bilibili": "冰岛",
            "zhihu": "谭斌",
        }
        if reporter_names is None and reporter_name and str(reporter_name).strip() != "冰岛":
            self.reporter_names["bilibili"] = self.reporter_name
            self.reporter_names["zhihu"] = self.reporter_name
        if isinstance(reporter_names, dict):
            for k, v in reporter_names.items():
                if v and str(v).strip():
                    self.reporter_names[str(k)] = str(v).strip()
        self.conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        self.conn.row_factory = sqlite3.Row
        try:
            self.conn.execute("PRAGMA journal_mode=WAL;")
        except Exception:
            pass
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    @classmethod
    def from_config(cls, cfg):
        fallback = cfg.get("reporter_name") or "冰岛"
        names = {
            "bilibili": (cfg.get("bilibili") or {}).get("reporter_name") or fallback,
            "zhihu": (cfg.get("zhihu") or {}).get("reporter_name") or "谭斌",
        }
        return cls(
            cfg["paths"]["db"],
            cfg["paths"]["manifest_dir"],
            reporter_name=fallback,
            reporter_names=names,
            image_mode=cfg.get("manifest_image_mode", "one_cell"),
        )

    def reporter_for(self, platform):
        return self.reporter_names.get(platform) or self.reporter_name

    def close(self):
        try:
            self.conn.close()
        except Exception:
            pass

    def work_exists(self, platform, work_id):
        row = self.conn.execute(
            "SELECT 1 FROM works WHERE platform=? AND work_id=? LIMIT 1", (platform, str(work_id))
        ).fetchone()
        if row:
            return True
        row = self.conn.execute(
            "SELECT 1 FROM comments WHERE platform=? AND work_id=? LIMIT 1", (platform, str(work_id))
        ).fetchone()
        return bool(row)

    def add_comment(self, rec):
        rec = dict(rec)
        rec.setdefault("status", "posted")
        rec.setdefault("day", today_str())
        rec.setdefault("created_at", fmt_ts(now_ts()))
        cols = ",".join(COMMENT_FIELDS)
        qs = ",".join("?" for _ in COMMENT_FIELDS)
        update_cols = ",".join(
            f"{f}=excluded.{f}" for f in COMMENT_FIELDS if f not in ("platform", "work_id")
        )
        vals = [rec.get(f) for f in COMMENT_FIELDS]
        cur = self.conn.execute(
            f"INSERT INTO comments ({cols}) VALUES ({qs}) "
            f"ON CONFLICT(platform, work_id) DO UPDATE SET {update_cols}",
            vals,
        )
        self.conn.execute(
            "INSERT OR REPLACE INTO works (platform, work_id, url, title, author, pub_ts, first_seen) "
            "VALUES (?,?,?,?,?,?,?)",
            (
                rec.get("platform"),
                str(rec.get("work_id")),
                rec.get("work_url"),
                rec.get("work_title"),
                rec.get("author_name"),
                rec.get("pub_ts"),
                rec.get("created_at"),
            ),
        )
        self.conn.commit()
        return cur.lastrowid

    def count_today(self, platform, day=None, include_pending=False):
        day = day or today_str()
        row = self.conn.execute(
            "SELECT COUNT(*) AS c FROM comments WHERE platform=? AND day=? "
            "AND (? OR status='posted')", (platform, day, int(include_pending))
        ).fetchone()
        return int(row["c"]) if row else 0

    def count_total(self, platform):
        row = self.conn.execute(
            "SELECT COUNT(*) AS c FROM comments WHERE platform=? AND status='posted'", (platform,)
        ).fetchone()
        return int(row["c"]) if row else 0

    def block_work(self, platform, work_id, url=""):
        """Mark a work as already used (pre-existing submissions / manual blocklist)."""
        if self.work_exists(platform, work_id):
            return False
        self.conn.execute(
            "INSERT OR REPLACE INTO works (platform, work_id, url, title, author, pub_ts, first_seen) "
            "VALUES (?,?,?,?,?,?,?)",
            (platform, str(work_id), url, "", "", 0, fmt_ts(now_ts())),
        )
        self.conn.commit()
        return True

    def pick_keywords(self, platform, category, keywords, n, rng=None):
        """Pick up to n keywords, least-recently-used first (random tie-break)."""
        seen, pool = set(), []
        for k in keywords or []:
            k = str(k or "").strip()
            if k and k not in seen:
                seen.add(k)
                pool.append(k)
        if not pool:
            return []
        rows = self.conn.execute(
            "SELECT keyword, last_used FROM keyword_usage WHERE platform=? AND category=?",
            (platform, category),
        ).fetchall()
        last = {r["keyword"]: int(r["last_used"] or 0) for r in rows}
        r = rng or random
        r.shuffle(pool)
        pool.sort(key=lambda k: last.get(k, 0))
        return pool[: max(1, int(n))]

    def touch_keyword(self, platform, category, keyword):
        # last_used 严格递增：同一秒内连续搜索多个关键词，或测试中快速连跑多轮，
        # 也能稳定地区分先后，避免 LRU 轮换退化成随机重复。
        row = self.conn.execute(
            "SELECT COALESCE(MAX(last_used), 0) AS m FROM keyword_usage WHERE platform=? AND category=?",
            (platform, category),
        ).fetchone()
        last_used = max(now_ts(), int(row["m"] or 0) + 1) if row else now_ts()
        self.conn.execute(
            "INSERT INTO keyword_usage (platform, category, keyword, last_used, runs) "
            "VALUES (?,?,?,?,1) "
            "ON CONFLICT(platform, category, keyword) DO UPDATE SET "
            "last_used=excluded.last_used, runs=runs+1",
            (platform, category, keyword, last_used),
        )
        self.conn.commit()

    def mark_checked(self, platform, work_id, reason=""):
        self.conn.execute(
            "INSERT OR REPLACE INTO checked_works (platform, work_id, reason, checked_at) "
            "VALUES (?,?,?,?)",
            (platform, str(work_id), reason, now_ts()),
        )
        self.conn.commit()

    def recently_checked(self, platform, work_id, days):
        if not days or int(days) <= 0:
            return False
        row = self.conn.execute(
            "SELECT 1 FROM checked_works WHERE platform=? AND work_id=? AND checked_at>=? LIMIT 1",
            (platform, str(work_id), now_ts() - int(days) * 86400),
        ).fetchone()
        return bool(row)

    def template_usage(self, category):
        rows = self.conn.execute(
            "SELECT template_name, COUNT(*) AS c FROM comments WHERE category=? GROUP BY template_name",
            (category,),
        ).fetchall()
        return {r["template_name"]: int(r["c"]) for r in rows if r["template_name"]}

    def pending_evidence(self, platform):
        rows = self.conn.execute(
            "SELECT * FROM comments WHERE platform=? AND status='pending_evidence' ORDER BY id",
            (platform,),
        ).fetchall()
        return [dict(row) for row in rows]

    def pending_zhihu(self):
        return self.pending_evidence("zhihu")

    def records_for_day(self, day, platform=None):
        if platform:
            rows = self.conn.execute(
                "SELECT * FROM comments WHERE day=? AND platform=? AND status='posted' ORDER BY id",
                (day, platform),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM comments WHERE day=? AND status='posted' ORDER BY id", (day,)
            ).fetchall()
        return [dict(r) for r in rows]

    def next_manifest_seq(self, day=None, platform=None, work_id=None):
        """Return 1-based per-platform manifest row index for an existing work, or next index."""
        day = day or today_str()
        rows = self.records_for_day(day, platform=platform)
        if work_id:
            wid = str(work_id)
            for idx, r in enumerate(rows, 1):
                if (not platform or r.get("platform") == platform) and str(r.get("work_id")) == wid:
                    return idx
        return len(rows) + 1

    def recent_records(self, limit=10):
        rows = self.conn.execute(
            "SELECT * FROM comments ORDER BY id DESC LIMIT ?", (int(limit),)
        ).fetchall()
        return [dict(r) for r in rows]

    def _build_manifest_rows(self, rows, day):
        items = []
        for r in rows:
            wurl = str(r.get("work_url") or "").strip()
            shot_path = str(r.get("screenshot") or "").strip()
            ts_str = fmt_ts(r.get("comment_ts"))
            comment_date = ts_str[:10] if ts_str else (str(r.get("day") or day or "").strip())
            items.append(
                (
                    [
                        self.reporter_for(r.get("platform")),
                        wurl,
                        "",  # C 列用于内嵌评论截图
                        comment_date,
                    ],
                    shot_path,
                )
            )
        return items

    def _manifest_stem(self, day, platform=None):
        if platform in PLATFORM_LABEL:
            return f"回填清单_{PLATFORM_LABEL[platform]}_{day}"
        return f"回填清单_{day}"

    def _export_manifest_csv(self, day, items, platform=None):
        stem = self._manifest_stem(day, platform)
        path = self.manifest_dir / f"{stem}.csv"
        out_rows = [MANIFEST_HEADER] + [vals for vals, _ in items]
        tmp_path = self.manifest_dir / f".{stem}.tmp.csv"
        with tmp_path.open("w", encoding="utf-8-sig", newline="") as f:
            csv.writer(f).writerows(out_rows)
        try:
            os.replace(tmp_path, path)
            return path
        except PermissionError:
            fallback = self.manifest_dir / f"{stem}_最新.csv"
            print(
                f"  [warn] {path.name} 正被 Excel 或其他程序占用，已改为写出到 {fallback.name}，请关闭占用后重试导出。"
            )
            try:
                os.replace(tmp_path, fallback)
                return fallback
            except Exception as e:
                print(f"  [warn] 写出备用回填清单失败: {e}")
                tmp_path.unlink(missing_ok=True)
                return path

    def export_manifest(self, day=None, platform=None):
        day = day or today_str()
        if platform is None:
            paths = self.export_manifests(day)
            if paths:
                return paths[-1]
        rows = self.records_for_day(day, platform=platform)
        self.manifest_dir.mkdir(parents=True, exist_ok=True)
        stem = self._manifest_stem(day, platform)
        xlsx_path = self.manifest_dir / f"{stem}.xlsx"
        items = self._build_manifest_rows(rows, day)

        if openpyxl is None:
            return self._export_manifest_csv(day, items, platform=platform)

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Sheet1"
        ws.freeze_panes = "A2"

        thin = Side(style="thin", color="CBD5E1")
        border = Border(left=thin, right=thin, top=thin, bottom=thin)
        header_fill = PatternFill("solid", fgColor="1E293B")
        header_font = Font(name="Microsoft YaHei UI", size=10, bold=True, color="FFFFFF")
        even_fill = PatternFill("solid", fgColor="FFFFFF")
        odd_fill = PatternFill("solid", fgColor="F8FAFC")
        body_font = Font(name="Microsoft YaHei UI", size=10, color="0F172A")
        link_font = Font(name="Microsoft YaHei UI", size=10, color="2563EB", underline="single")
        muted_font = Font(name="Microsoft YaHei UI", size=9, color="94A3B8")

        ws.append(MANIFEST_HEADER)
        ws.row_dimensions[1].height = 28
        for col_idx in range(1, len(MANIFEST_HEADER) + 1):
            c = ws.cell(row=1, column=col_idx)
            c.fill = header_fill
            c.font = header_font
            c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            c.border = border

        col_widths = {1: 22, 2: 52, 3: 32, 4: 16}
        for ci, w in col_widths.items():
            ws.column_dimensions[get_column_letter(ci)].width = w

        center_cols = {1, 3, 4}
        max_img_w, max_img_h = 210, 260
        cell_images = []

        for row_offset, (vals, shot_path) in enumerate(items, start=2):
            ws.append(vals)
            fill = even_fill if row_offset % 2 == 0 else odd_fill
            for col_idx in range(1, len(MANIFEST_HEADER) + 1):
                c = ws.cell(row=row_offset, column=col_idx)
                c.fill = fill
                c.font = body_font
                c.border = border
                c.alignment = Alignment(
                    horizontal="center" if col_idx in center_cols else "left",
                    vertical="center",
                    wrap_text=True,
                )

            # 第 2 列 (B): 作品链接设为可点击超链接
            url_val = vals[1]
            if url_val:
                uc = ws.cell(row=row_offset, column=2)
                uc.hyperlink = url_val
                uc.font = link_font

            # 第 4 列 (D): 评论日期保留文本 YYYY-MM-DD
            ws.cell(row=row_offset, column=4).number_format = "@"

            # 第 3 列 (C, col=2): 嵌入评论截图（默认 OneCellAnchor 浮动锚点，兼容任推邦 PhpSpreadsheet）
            embedded = False
            sp = Path(shot_path) if shot_path else None
            if sp and sp.is_file():
                try:
                    raw = sp.read_bytes()
                    orig_w, orig_h = 1440, 2000
                    if PILImage is not None:
                        with PILImage.open(io.BytesIO(raw)) as pim:
                            orig_w, orig_h = pim.size

                    if self.image_mode == "cell":
                        disp_id = f"ID_{uuid.uuid4().hex.upper()}"
                        coord = f"C{row_offset}"
                        ws[coord].value = f'=_xlfn.DISPIMG("{disp_id}",1)'
                        cell_images.append((len(cell_images) + 1, coord, disp_id, raw, orig_w, orig_h))
                        ws.row_dimensions[row_offset].height = 120
                        embedded = True
                    else:
                        scale = min(max_img_w / max(1, orig_w), max_img_h / max(1, orig_h), 1.0)
                        disp_w = max(40, int(round(orig_w * scale)))
                        disp_h = max(40, int(round(orig_h * scale)))

                        xl_img = XLImage(io.BytesIO(raw))
                        xl_img.width = disp_w
                        xl_img.height = disp_h
                        if self.image_mode == "two_cell":
                            xl_img.anchor = TwoCellAnchor(
                                _from=AnchorMarker(
                                    col=2,
                                    colOff=pixels_to_EMU(8),
                                    row=row_offset - 1,
                                    rowOff=pixels_to_EMU(8),
                                ),
                                to=AnchorMarker(
                                    col=2,
                                    colOff=pixels_to_EMU(disp_w + 8),
                                    row=row_offset - 1,
                                    rowOff=pixels_to_EMU(disp_h + 8),
                                ),
                                editAs="oneCell",
                            )
                        else:
                            xl_img.anchor = OneCellAnchor(
                                _from=AnchorMarker(
                                    col=2,
                                    colOff=pixels_to_EMU(8),
                                    row=row_offset - 1,
                                    rowOff=pixels_to_EMU(8),
                                ),
                                ext=XDRPositiveSize2D(pixels_to_EMU(disp_w), pixels_to_EMU(disp_h)),
                            )
                        ws.add_image(xl_img)
                        ws.row_dimensions[row_offset].height = max(205, int(round((disp_h + 16) * 0.75)))
                        embedded = True
                except Exception as e:
                    print(f"  [warn] 嵌入截图到 Excel 失败 ({sp.name}): {e}")

            if not embedded:
                sc = ws.cell(row=row_offset, column=3)
                sc.value = "（无截图）"
                sc.font = muted_font
                ws.row_dimensions[row_offset].height = 36

        tmp_path = self.manifest_dir / f".{stem}.tmp.xlsx"
        if cell_images:
            base_tmp = self.manifest_dir / f".{stem}.base.tmp.xlsx"
            wb.save(str(base_tmp))
            wb.close()
            try:
                _inject_wps_cell_images(base_tmp, tmp_path, cell_images)
            finally:
                try:
                    base_tmp.unlink(missing_ok=True)
                except Exception:
                    pass
        else:
            wb.save(str(tmp_path))
            wb.close()
        try:
            os.replace(tmp_path, xlsx_path)
            return xlsx_path
        except PermissionError:
            fallback = self.manifest_dir / f"{stem}_最新.xlsx"
            print(
                f"  [warn] {xlsx_path.name} 正被 Excel/WPS 或其他程序占用，已改为写出到 {fallback.name}，请关闭占用后重试导出。"
            )
            try:
                os.replace(tmp_path, fallback)
                return fallback
            except Exception as e:
                print(f"  [warn] 写出备用回填清单失败: {e}")
                try:
                    tmp_path.unlink(missing_ok=True)
                except Exception:
                    pass
                return xlsx_path

    def export_manifests(self, day=None, platforms=None):
        """Export per-platform manifest workbooks for platforms with records (or explicit single platform)."""
        day = day or today_str()
        candidates = list(platforms) if platforms else ["bilibili", "zhihu"]
        exported = []
        for plat in candidates:
            if self.records_for_day(day, platform=plat):
                exported.append(self.export_manifest(day, platform=plat))
        if (not exported and platforms and len(candidates) == 1
                and not any(r["day"] == day for r in self.pending_evidence(candidates[0]))):
            exported.append(self.export_manifest(day, platform=candidates[0]))
        return exported
