"""Ready-made photo collage for photo-tools. Runs inside the sandbox.

Run as: sandbox_boot.py collage.py <job.json>
job.json: {"photos": [paths], "output": path, "layout": ..., "canvas": ...,
           "caption": str, "caption_position": "top"|"bottom",
           "background": color, "gap": px, "corner_radius": px}
"""

import json
import math
import sys
import unicodedata

from PIL import Image, ImageColor, ImageDraw, ImageFont, ImageOps

CANVASES = {
    # Phone status / story (WhatsApp, Instagram).
    "story": (1080, 1920),
    # Instagram portrait post.
    "portrait": (1080, 1350),
    "square": (1080, 1080),
    "landscape": (1920, 1080),
}


def load(path):
    img = Image.open(path)
    img = ImageOps.exif_transpose(img)
    if img.mode not in ("RGB", "RGBA"):
        img = img.convert("RGBA" if "A" in img.getbands() else "RGB")
    if img.mode == "RGBA":
        flat = Image.new("RGB", img.size, (255, 255, 255))
        flat.paste(img, mask=img.getchannel("A"))
        img = flat
    # Nothing here needs more than the canvas size.
    img.thumbnail((2000, 2000))
    return img


def cover(img, w, h):
    """Scale and centre-crop to exactly w x h."""
    return ImageOps.fit(img, (max(1, w), max(1, h)), Image.Resampling.LANCZOS, centering=(0.5, 0.45))


def compositions(n, lo=1, hi=4):
    """Every way to cut n photos, in order, into rows of lo..hi photos."""
    if n == 0:
        yield []
        return
    for k in range(lo, min(hi, n) + 1):
        for rest in compositions(n - k, lo, hi):
            yield [k] + rest


def mosaic_cells(aspects, x0, y0, w, h, gap):
    """Rows of photos kept close to their own shape, filling w x h.

    Tries every split into rows of 1-4 photos and keeps the one that needs
    the least cropping and has the most even row heights.
    """
    n = len(aspects)
    best = None
    for counts in compositions(n, 1, min(4, n)):
        idx = 0
        naturals = []
        for c in counts:
            naturals.append((w - gap * (c - 1)) / sum(aspects[idx : idx + c]))
            idx += c
        avail = h - gap * (len(counts) - 1)
        if avail <= 0:
            continue
        scale = avail / sum(naturals)
        logs = [math.log(x) for x in naturals]
        mean = sum(logs) / len(logs)
        spread = math.sqrt(sum((x - mean) ** 2 for x in logs) / len(logs))
        score = abs(math.log(scale)) + 0.6 * spread
        if best is None or score < best[0]:
            best = (score, counts, naturals, scale)
    _, counts, naturals, scale = best
    cells = []
    idx = 0
    y = y0
    for r, c in enumerate(counts):
        rh = round(naturals[r] * scale) if r < len(counts) - 1 else y0 + h - y
        row = aspects[idx : idx + c]
        idx += c
        x = x0
        total = sum(row)
        for j, a in enumerate(row):
            cw = round((w - gap * (c - 1)) * a / total) if j < c - 1 else x0 + w - x
            cells.append((x, y, cw, rh))
            x += cw + gap
        y += rh + gap
    return cells


def grid_cells(n, x0, y0, w, h, gap):
    """Equal cells; picks the column count whose cells are closest to square."""
    best = None
    for cols in range(1, n + 1):
        rows = math.ceil(n / cols)
        cw = (w - gap * (cols - 1)) / cols
        ch = (h - gap * (rows - 1)) / rows
        empty = rows * cols - n
        score = abs(math.log(cw / ch)) + 0.35 * empty
        if best is None or score < best[0]:
            best = (score, cols, rows)
    _, cols, rows = best
    cw = (w - gap * (cols - 1)) / cols
    ch = (h - gap * (rows - 1)) / rows
    cells = []
    for i in range(n):
        r, c = divmod(i, cols)
        in_row = cols if r < rows - 1 else n - cols * (rows - 1)
        # Centre a short last row.
        offset = (cols - in_row) * (cw + gap) / 2 if r == rows - 1 else 0
        x = x0 + offset + c * (cw + gap)
        y = y0 + r * (ch + gap)
        cells.append((round(x), round(y), round(cw), round(ch)))
    return cells


def hero_cells(aspects, x0, y0, w, h, gap):
    """First photo large on top, the rest as a mosaic below."""
    if len(aspects) == 1:
        return [(x0, y0, w, h)]
    top = round((h - gap) * 0.5)
    return [(x0, y0, w, top)] + mosaic_cells(aspects[1:], x0, y0 + top + gap, w, h - top - gap, gap)


def clean_caption(text):
    # The bundled font has no emoji; drop symbols it would draw as boxes.
    out = []
    for ch in text:
        cat = unicodedata.category(ch)
        if ord(ch) > 0xFFFF or cat in ("So", "Cs", "Co", "Cn") or 0xFE00 <= ord(ch) <= 0xFE0F or ch == "\u200d":
            continue
        out.append(ch)
    return " ".join("".join(out).split())


def font(size):
    # Pillow 10.1+ ships a scalable font (Aileron) inside the wheel.
    return ImageFont.load_default(size=size)


def fit_caption(draw, text, max_w, max_h):
    size = max_h
    while size > 18:
        f = font(size)
        left, top, right, bottom = draw.textbbox((0, 0), text, font=f)
        if right - left <= max_w and bottom - top <= max_h:
            return f
        size -= 2
    return font(18)


def rounded(img, radius):
    if radius <= 0:
        return img, None
    mask = Image.new("L", img.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, img.size[0] - 1, img.size[1] - 1), radius=radius, fill=255)
    return img, mask


def main():
    with open(sys.argv[1]) as fh:
        job = json.load(fh)
    W, H = CANVASES.get(job.get("canvas") or "story", CANVASES["story"])
    gap = max(0, min(int(job.get("gap", 12)), 80))
    radius = max(0, min(int(job.get("corner_radius", 0)), 120))
    try:
        bg = ImageColor.getrgb(job.get("background") or "white")
    except ValueError:
        bg = (255, 255, 255)
    photos = [load(p) for p in job["photos"]]
    caption = clean_caption(job.get("caption") or "")
    position = job.get("caption_position") or "bottom"
    layout = job.get("layout") or "mosaic"

    canvas = Image.new("RGB", (W, H), bg)
    draw = ImageDraw.Draw(canvas)
    margin = gap
    x0, y0, w, h = margin, margin, W - 2 * margin, H - 2 * margin
    band = 0
    if caption:
        band = round(H * 0.09)
        h -= band
        if position == "top":
            y0 += band

    aspects = [p.width / p.height for p in photos]
    if layout == "grid":
        cells = grid_cells(len(photos), x0, y0, w, h, gap)
    elif layout == "hero":
        cells = hero_cells(aspects, x0, y0, w, h, gap)
    else:
        cells = mosaic_cells(aspects, x0, y0, w, h, gap)

    for img, (x, y, cw, ch) in zip(photos, cells):
        tile, mask = rounded(cover(img, cw, ch), radius)
        canvas.paste(tile, (x, y), mask)

    if caption:
        lum = 0.299 * bg[0] + 0.587 * bg[1] + 0.114 * bg[2]
        color = (30, 30, 30) if lum > 140 else (245, 245, 245)
        by = margin if position == "top" else H - margin - band
        f = fit_caption(draw, caption, W - 4 * margin, round(band * 0.6))
        draw.text((W / 2, by + band / 2), caption, font=f, fill=color, anchor="mm")

    canvas.save(job["output"], "JPEG", quality=92, optimize=True, progressive=True)
    print("collage %dx%d, %d photos, layout %s" % (W, H, len(photos), layout))


if __name__ == "__main__":
    main()
