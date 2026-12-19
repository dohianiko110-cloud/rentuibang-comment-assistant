import io
from pathlib import Path

try:
    from PIL import Image, ImageDraw
except Exception:  # Pillow missing: caller falls back to raw screenshots
    Image = None
    ImageDraw = None


# Locate the innermost comment card container for a matched comment text node,
# traversing across both regular DOM parents and Shadow DOM hosts (Bilibili).
JS_FIND_COMMENT_BOX = """
(el) => {
  try {
    if (!el || !el.getBoundingClientRect) return null;
    const vw = window.innerWidth || document.documentElement.clientWidth || 1440;
    const vh = window.innerHeight || document.documentElement.clientHeight || 1000;
    const dpr = window.devicePixelRatio || 1;
    const selectors = [
      'bili-comment-reply-renderer',
      'bili-comment-renderer',
      'bili-comment-thread-renderer',
      '.sub-reply-item',
      '.reply-item',
      '.CommentItemV2',
      '.CommentItem',
      'div[data-id]',
      'li[class*="Comment"]',
      'div[class*="CommentItem"]'
    ];
    const stepUp = (node) => {
      if (!node) return null;
      if (node.parentElement) return node.parentElement;
      const root = node.getRootNode ? node.getRootNode() : null;
      return (root && root.host) ? root.host : null;
    };
    const okRect = (r, minW, minH, maxH) => (
      r && r.width >= minW && r.height >= minH && r.height <= maxH
    );

    let cur = el;
    let fallbackTall = null;
    let fallbackSmall = null;
    for (let i = 0; i < 24 && cur; i++) {
      if (cur.matches) {
        for (const sel of selectors) {
          try {
            if (cur.matches(sel)) {
              const r = cur.getBoundingClientRect();
              if (okRect(r, 120, 24, vh * 0.75)) {
                return {
                  x: r.left, y: r.top, width: r.width, height: r.height,
                  vw, vh, dpr, matched: sel
                };
              }
            }
          } catch (e) {}
        }
      }
      if (cur.getBoundingClientRect) {
        const r = cur.getBoundingClientRect();
        if (okRect(r, 250, 70, 420) && !fallbackTall) {
          fallbackTall = {
            x: r.left, y: r.top, width: r.width, height: r.height,
            vw, vh, dpr, matched: 'fallback_tall'
          };
        } else if (okRect(r, 250, 40, 420) && !fallbackSmall) {
          fallbackSmall = {
            x: r.left, y: r.top, width: r.width, height: r.height,
            vw, vh, dpr, matched: 'fallback_small'
          };
        }
      }
      cur = stepUp(cur);
    }
    if (fallbackTall) return fallbackTall;
    if (fallbackSmall) return fallbackSmall;
    const r = el.getBoundingClientRect();
    if (r && r.width > 0 && r.height > 0) {
      return {
        x: r.left, y: r.top, width: r.width, height: r.height,
        vw, vh, dpr, matched: 'self'
      };
    }
    return null;
  } catch (e) {
    return null;
  }
}
"""


def annotate_comment_box(
    image_bytes,
    box,
    color=(239, 35, 60),
    border_width=5,
    padding=10,
    radius=14,
):
    """Draw a high-contrast rounded red highlight box around the matched comment."""
    if Image is None or not image_bytes or not box:
        return image_bytes
    try:
        bw = float(box.get("width") or 0)
        bh = float(box.get("height") or 0)
        bx = float(box.get("x") or 0)
        by = float(box.get("y") or 0)
    except (TypeError, ValueError):
        return image_bytes
    if bw <= 0 or bh <= 0:
        return image_bytes

    try:
        im = Image.open(io.BytesIO(image_bytes)).convert("RGBA")
    except Exception:
        return image_bytes

    vw = float(box.get("vw") or 0)
    vh = float(box.get("vh") or 0)
    dpr = float(box.get("dpr") or 1.0)
    sx = (im.width / vw) if vw > 0 else dpr
    sy = (im.height / vh) if vh > 0 else dpr
    pad_x = padding * sx
    pad_y = padding * sy

    x0 = max(3, int(round(bx * sx - pad_x)))
    y0 = max(3, int(round(by * sy - pad_y)))
    x1 = min(im.width - 4, int(round((bx + bw) * sx + pad_x)))
    y1 = min(im.height - 4, int(round((by + bh) * sy + pad_y)))
    if x1 - x0 < 10 or y1 - y0 < 10:
        return image_bytes

    scale = max(0.5, (sx + sy) / 2.0)
    stroke = max(2, int(round(border_width * scale)))
    rad = max(4, int(round(radius * scale)))

    overlay = Image.new("RGBA", im.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    r, g, b = int(color[0]), int(color[1]), int(color[2])
    draw.rounded_rectangle([x0, y0, x1, y1], radius=rad, fill=(r, g, b, 22))
    draw.rounded_rectangle(
        [max(0, x0 - 2), max(0, y0 - 2), min(im.width - 1, x1 + 2), min(im.height - 1, y1 + 2)],
        radius=rad + 2,
        outline=(255, 255, 255, 220),
        width=max(2, stroke // 2),
    )
    draw.rounded_rectangle(
        [x0, y0, x1, y1],
        radius=rad,
        outline=(r, g, b, 248),
        width=stroke,
    )

    out_im = Image.alpha_composite(im, overlay).convert("RGB")
    buf = io.BytesIO()
    out_im.save(buf, "PNG")
    return buf.getvalue()


def compose_evidence(out_path, header_lines, image_bytes_list, footer_lines=None, width=1440):
    """Stack screenshots into one evidence PNG.

    顶部信息栏和底部文字栏均已移除；header_lines/footer_lines 参数仅为兼容旧调用保留。
    """
    del header_lines, footer_lines
    out_path = Path(out_path)
    if Image is None:
        raw_bytes = [b for b in image_bytes_list if b]
        if not raw_bytes:
            return None
        out_path.parent.mkdir(parents=True, exist_ok=True)
        raw_dir = out_path.parent / (out_path.stem + "_raw")
        raw_dir.mkdir(parents=True, exist_ok=True)
        for i, b in enumerate(raw_bytes):
            (raw_dir / f"part{i}.png").write_bytes(b)
        return out_path

    imgs = []
    for b in image_bytes_list:
        if not b:
            continue
        try:
            im = Image.open(io.BytesIO(b)).convert("RGB")
        except Exception:
            return None
        if im.width > width:
            im = im.resize((width, max(1, int(im.height * width / im.width))))
        imgs.append(im)

    if not imgs:
        return None

    out_path.parent.mkdir(parents=True, exist_ok=True)
    gap = 8
    total_h = sum(im.height for im in imgs) + gap * max(0, len(imgs) - 1)

    canvas = Image.new("RGB", (width, total_h), (255, 255, 255))

    y = 0
    for i, im in enumerate(imgs):
        canvas.paste(im, (0, y))
        y += im.height + (gap if i < len(imgs) - 1 else 0)

    canvas.save(out_path, "PNG")
    return out_path
