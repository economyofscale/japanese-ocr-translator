"""Adds the translation to the original file: a panel on the left, right, top or bottom.

PDF pages stay vector PDF (text stays selectable) and the translation is added as real text.
Images keep their format, resolution, DPI and color profile.
"""

import io
import os
import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

import styles as st
from translate import ALL_GENRES, GENRES, LANGUAGES, kept

PANEL_BG = (251, 252, 250)
TEXT = (20, 37, 31)
MUTED = (81, 99, 91)
BADGE = (13, 92, 74)
EDGE = (188, 202, 194)

FONT_FILES = {
    (False, False): ["arial.ttf", "segoeui.ttf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf", "Arial.ttf"],
    (True, False): ["arialbd.ttf", "segoeuib.ttf", "DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf", "Arial Bold.ttf"],
    (False, True): ["ariali.ttf", "segoeuii.ttf", "DejaVuSans-Oblique.ttf", "LiberationSans-Italic.ttf",
                    "Arial Italic.ttf"],
    (True, True): ["arialbi.ttf", "segoeuiz.ttf", "DejaVuSans-BoldOblique.ttf", "LiberationSans-BoldItalic.ttf",
                   "Arial Bold Italic.ttf"],
}
FONT_DIRS = [Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts", Path("/usr/share/fonts/truetype/dejavu"),
             Path("/usr/share/fonts/truetype/liberation"), Path("/Library/Fonts"),
             Path("/System/Library/Fonts/Supplemental")]
_paths, _pil = {}, {}


def font_path(bold, italic):
    key = (bold, italic)
    if key not in _paths:
        _paths[key] = next((str(d / n) for n in FONT_FILES[key] for d in FONT_DIRS if (d / n).is_file()), None)
        if _paths[key] is None and key != (False, False):
            _paths[key] = font_path(bold, False) if italic else font_path(False, False)
    return _paths[key]


def pil_font(size, bold=False, italic=False):
    key = (int(size), bold, italic)
    if key not in _pil:
        path = font_path(bold, italic)
        _pil[key] = ImageFont.truetype(path, int(size)) if path else ImageFont.load_default(int(size))
    return _pil[key]


def _rgb(hex_color):
    return tuple(int(hex_color[i:i + 2], 16) for i in (1, 3, 5)) if hex_color else None


def run_colors(run):
    """Text and chip colors for a run on the light panel; a chip is added when the text would be hard to read."""
    color = _rgb(run.get("color")) or TEXT
    bg = _rgb(run.get("bg"))
    if bg is None and st.contrast(color, PANEL_BG) < 2.2:
        bg = (31, 41, 55)
    if bg is not None and st.contrast(color, bg) < 2.2:
        color = (255, 255, 255) if st.contrast((255, 255, 255), bg) > st.contrast(TEXT, bg) else TEXT
    return color, bg


# ---------------------------------------------------------------- layout


def _words(runs, measure, size, avail):
    """Splits styled runs into paragraphs of words. A word may consist of parts in several styles
    (e.g. a red word followed by a black full stop). Returns [[{"parts": [[text, run, width]], "w", "space"}]]."""
    paragraphs, words, glue = [], [], False
    for run in runs:
        for token in re.split(r"(\n|[ \t]+)", run["text"]):
            if not token:
                continue
            if token == "\n":
                paragraphs.append(words)
                words, glue = [], False
            elif token.isspace():
                glue = False
            else:
                width = measure(token, run, size)
                if glue and words:
                    words[-1]["parts"].append([token, run, width])
                    words[-1]["w"] += width
                else:
                    words.append({"parts": [[token, run, width]], "w": width, "space": measure(" ", run, size)})
                glue = True
    paragraphs.append(words)
    # A word wider than the whole line is cut into pieces that fit.
    for para in paragraphs:
        i = 0
        while i < len(para):
            word = para[i]
            if word["w"] > avail and len(word["parts"]) == 1:
                text, run, width = word["parts"][0]
                cut = max(1, int(len(text) * avail / width) - 1)
                head, tail = text[:cut] + "-", text[cut:]
                para[i:i + 1] = [
                    {"parts": [[head, run, measure(head, run, size)]], "w": measure(head, run, size), "space": 0},
                    {"parts": [[tail, run, measure(tail, run, size)]], "w": measure(tail, run, size), "space": word["space"]},
                ]
            i += 1
    return [p for p in paragraphs if p]


def _break_lines(words, avail):
    """Line breaks with the least ragged result over the whole paragraph (as in book typesetting),
    instead of filling each line greedily. A single word alone on the last line is avoided."""
    n = len(words)
    best = [0.0] + [float("inf")] * n
    prev = [0] * (n + 1)
    for j in range(1, n + 1):
        width = -words[j - 1]["space"]
        for i in range(j - 1, -1, -1):
            width += words[i]["w"] + words[i]["space"]
            if width > avail and i < j - 1:
                break
            slack = max(0.0, avail - width) / avail
            if j == n:  # last line: may be short, but not one lonely word after a long paragraph
                cost = 0.0
                if j - i == 1 and n >= 4:
                    cost = 2.0
                elif width < avail * 0.12 and n >= 4:
                    cost = 0.5
            else:
                cost = slack ** 2 * 10 + (3.0 if j - i == 1 and n > 2 else 0.0)
            if best[i] + cost < best[j]:
                best[j], prev[j] = best[i] + cost, i
    lines, j = [], n
    while j > 0:
        lines.append((prev[j], j))
        j = prev[j]
    return lines[::-1]


def layout(segments, size, width, numbered, measure, align="justify"):
    """Sets the styled translation into lines. Returns lines [{"y", "no", "pieces": [[x, text, run, chip_w]]}],
    height, line height and the indent for the numbers."""
    line_h, gap = size * 1.36, size * 0.75
    indent = size * 2.1 if numbered else 0
    avail = max(size * 4, width - indent)
    lines, y = [], 0.0
    for seg in kept(segments):
        first = True
        for para in _words(seg["runs"], measure, size, avail):
            breaks = _break_lines(para, avail)
            for k, (i, j) in enumerate(breaks):
                row = para[i:j]
                natural = sum(w["w"] for w in row) + sum(w["space"] for w in row[:-1])
                extra = 0.0
                last = k == len(breaks) - 1
                if align == "justify" and not last and len(row) > 1:
                    extra = (avail - natural) / (len(row) - 1)
                    if extra > 2.5 * max(w["space"] for w in row):  # too loose: keep this line ragged
                        extra = 0.0
                pieces, x = [], 0.0
                for n, word in enumerate(row):
                    px = x
                    for text, run, w in word["parts"]:
                        pieces.append([px, text, run, w])
                        px += w
                    x += word["w"] + (word["space"] + extra if n < len(row) - 1 else 0)
                # A colored chip runs on to the next word when that word has the same style.
                for a_piece, b_piece in zip(pieces, pieces[1:]):
                    if a_piece[2] is b_piece[2]:
                        a_piece[3] = b_piece[0] - a_piece[0]
                lines.append({"y": y, "no": seg["no"] if (first and numbered) else None, "pieces": pieces,
                              "spread": extra})
                first = False
                y += line_h
        y += gap
    return lines, y, line_h, indent


def plan(w, h, segments, settings, measure, min_size):
    """Sizes the canvas and the panel for a page of w × h (pixels or points)."""
    position = settings.get("position", "right")
    numbered = settings.get("numbered", True)
    align = settings.get("align", "justify")
    side = position in {"left", "right"}
    short = min(w, h)
    margin = max(min_size, short * 0.03)
    panel_w = w * 0.85 if side else w
    text_w = panel_w - 2 * margin
    header = max(min_size, short / 70)
    header_h = header * 2.4
    size = max(min_size, short / 58)
    if side:  # shrink the text until it fits next to the page, down to a readable minimum
        while size > min_size:
            _, text_h, _, _ = layout(segments, size, text_w, numbered, measure, align)
            if text_h + header_h + 2 * margin <= h:
                break
            size = max(min_size, size - max(0.5, size * 0.05))
    lines, text_h, line_h, indent = layout(segments, size, text_w, numbered, measure, align)
    content_h = header_h + text_h + 2 * margin
    if side:
        canvas = (w + panel_w, max(h, content_h))
        page_xy = (panel_w, 0) if position == "left" else (0, 0)
        panel = (0 if position == "left" else w, 0, panel_w, canvas[1])
    else:
        canvas = (w, h + content_h)
        page_xy = (0, content_h) if position == "top" else (0, 0)
        panel = (0, 0 if position == "top" else h, w, content_h)
    genre = ALL_GENRES.get(settings.get("genre"), GENRES["general"])[0]
    title = f"Translation · {LANGUAGES.get(settings.get('lang'), 'English')} · {genre}"
    return {"canvas": canvas, "page_xy": page_xy, "panel": panel, "margin": margin, "header": header,
            "header_h": header_h, "size": size, "lines": lines, "line_h": line_h, "indent": indent,
            "title": title, "position": position, "numbered": numbered, "short": short}


def _badges(segments, scale):
    for seg in kept(segments):
        x1, y1 = seg["box"][:2]
        yield seg["no"], x1 * scale, y1 * scale


# ---------------------------------------------------------------- images


def _pil_measure(text, run, size):
    return pil_font(size, run.get("bold", False), run.get("italic", False)).getlength(text)


def _pil_badge(draw, x, y, number, size):
    r = size / 2
    draw.ellipse([x, y, x + size, y + size], fill=BADGE)
    draw.text((x + r, y + r), str(number), font=pil_font(max(8, size * 0.55), True), fill="white", anchor="mm")


def compose_image(page_img, segments, settings, scale=1.0):
    """page_img: PIL RGB image. Boxes in segments are multiplied by scale to match it."""
    w, h = page_img.size
    p = plan(w, h, segments, settings, _pil_measure, min_size=11)
    canvas = Image.new("RGB", tuple(int(round(v)) for v in p["canvas"]), "white")
    canvas.paste(page_img, tuple(int(v) for v in p["page_xy"]))
    draw = ImageDraw.Draw(canvas)
    px, py, pw, ph = p["panel"]
    draw.rectangle([px, py, px + pw, py + ph], fill=PANEL_BG)
    edge = {"right": [px, py, px, py + ph], "left": [px + pw - 1, py, px + pw - 1, py + ph],
            "bottom": [px, py, px + pw, py], "top": [px, py + ph - 1, px + pw, py + ph - 1]}[p["position"]]
    draw.line(edge, fill=EDGE, width=2)
    m = p["margin"]
    draw.text((px + m, py + m), p["title"], font=pil_font(p["header"], True), fill=MUTED)

    top, size, line_h = py + m + p["header_h"], p["size"], p["line_h"]
    badge = size * 1.5
    for line in p["lines"]:
        y = top + line["y"]
        if line["no"] is not None:
            _pil_badge(draw, px + m, y + (line_h - badge) / 2, line["no"], badge)
        for x, text, run, chip_w in line["pieces"]:
            fnt = pil_font(size, run.get("bold", False), run.get("italic", False))
            color, bg = run_colors(run)
            x0 = px + m + p["indent"] + x
            if bg:
                draw.rectangle([x0 - 2, y, x0 + chip_w + 2, y + line_h - 1], fill=bg)
            draw.text((x0, y + (line_h - size) / 2 - size * 0.08), text, font=fnt, fill=color)

    if p["numbered"]:
        mark = max(14, p["short"] / 45)
        ox, oy = p["page_xy"]
        for no, x, y in _badges(segments, scale):
            _pil_badge(draw, ox + max(0, x - mark / 2), oy + max(0, y - mark / 2), no, mark)
    return canvas


def _scale_for(page_size, output):
    """Factor from OCR coordinates to the original image, or None when they do not line up (dewarped)."""
    w, h = page_size
    sx, sy = w / output["width"], h / output["height"]
    return sx if abs(sx - sy) / max(sx, sy) < 0.02 else None


def save_image(src, kind_ext, jobs, settings, out_path):
    """Writes the original image (all frames of a TIFF) with the translation added to the translated frames.
    jobs: {frame index: [outputs]} where an output has "translation", "width", "height" and "png"."""
    with Image.open(src) as im:
        info = dict(im.info)
        frames = []
        for i in range(getattr(im, "n_frames", 1)):
            im.seek(i)
            frame = im.copy()
            outputs = [o for o in jobs.get(i, []) if o.get("translation") is not None]
            if not outputs:
                frames.append(frame)
                continue
            for o in outputs:
                scale = _scale_for(frame.size, o) if len(outputs) == 1 else None
                if scale is None:  # dewarped or split page: use the corrected image that OCR read
                    with Image.open(o["png"]) as processed:
                        frames.append(compose_image(processed.convert("RGB"), o["translation"], settings))
                else:
                    base = frame.convert("RGBA") if frame.mode in ("RGBA", "LA", "P") else frame.convert("RGB")
                    if base.mode == "RGBA":
                        flat = Image.new("RGB", base.size, "white")
                        flat.paste(base, mask=base.split()[3])
                        base = flat
                    frames.append(compose_image(base, o["translation"], settings, scale))
    return _write_image(frames, kind_ext, info, out_path)


def _write_image(frames, ext, info, out_path):
    params = {}
    if info.get("dpi"):
        params["dpi"] = info["dpi"]
    if info.get("icc_profile"):
        params["icc_profile"] = info["icc_profile"]
    ext = ext.lower()
    if ext in {"jpg", "jpeg"}:
        exif = info.get("exif")
        if exif:
            data = Image.Exif()
            data.load(exif)
            data[0x0112] = 1  # the pixels are saved upright, as OCR read them
            params["exif"] = data.tobytes()
        frames[0].convert("RGB").save(out_path, "JPEG", quality=95, subsampling=0, **params)
    elif ext in {"tif", "tiff"}:
        rgb = [f.convert("RGB") for f in frames]
        rgb[0].save(out_path, "TIFF", save_all=True, append_images=rgb[1:], compression="tiff_lzw", **params)
    elif ext == "webp":
        frames[0].save(out_path, "WEBP", quality=95, method=6, **{k: v for k, v in params.items() if k != "dpi"})
    elif ext == "bmp":
        frames[0].convert("RGB").save(out_path, "BMP")
    else:
        frames[0].save(out_path, "PNG", optimize=True, **params)
    return out_path


# ---------------------------------------------------------------- PDF

_RL_FONTS = {}


def _rl_font(bold, italic):
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    key = (bold, italic)
    if key not in _RL_FONTS:
        path = font_path(bold, italic)
        name = "Panel" + {(False, False): "", (True, False): "-Bold", (False, True): "-Italic",
                          (True, True): "-BoldItalic"}[key]
        try:
            pdfmetrics.registerFont(TTFont(name, path))
            _RL_FONTS[key] = name
        except Exception:
            _RL_FONTS[key] = {(False, False): "Helvetica", (True, False): "Helvetica-Bold",
                              (False, True): "Helvetica-Oblique", (True, True): "Helvetica-BoldOblique"}[key]
    return _RL_FONTS[key]


def _rl_measure(text, run, size):
    from reportlab.pdfbase.pdfmetrics import stringWidth

    return stringWidth(text, _rl_font(run.get("bold", False), run.get("italic", False)), size)


def _rl_color(rgb):
    from reportlab.lib.colors import Color

    return Color(*(v / 255 for v in rgb))


def _rl_badge(c, x, top_y, number, size, H):
    r = size / 2
    c.setFillColor(_rl_color(BADGE))
    c.circle(x + r, H - (top_y + r), r, stroke=0, fill=1)
    c.setFillColor(_rl_color((255, 255, 255)))
    c.setFont(_rl_font(True, False), size * 0.55)
    c.drawCentredString(x + r, H - (top_y + r) - size * 0.19, str(number))


def _draw_pdf_overlay(c, p, segments, scale):
    """Draws the panel and the page numbers on a reportlab canvas the size of the new page."""
    W, H = p["canvas"]
    px, py, pw, ph = p["panel"]
    c.setFillColor(_rl_color(PANEL_BG))
    c.rect(px, H - py - ph, pw, ph, stroke=0, fill=1)
    c.setStrokeColor(_rl_color(EDGE))
    c.setLineWidth(1)
    edge = {"right": (px, py, px, py + ph), "left": (px + pw, py, px + pw, py + ph),
            "bottom": (px, py, px + pw, py), "top": (px, py + ph, px + pw, py + ph)}[p["position"]]
    c.line(edge[0], H - edge[1], edge[2], H - edge[3])
    m = p["margin"]
    c.setFillColor(_rl_color(MUTED))
    c.setFont(_rl_font(True, False), p["header"])
    c.drawString(px + m, H - (py + m + p["header"]), p["title"])

    top, size, line_h = py + m + p["header_h"], p["size"], p["line_h"]
    badge = size * 1.5
    for line in p["lines"]:
        y = top + line["y"]
        if line["no"] is not None:
            _rl_badge(c, px + m, y + (line_h - badge) / 2, line["no"], badge, H)
        for x, text, run, chip_w in line["pieces"]:
            font = _rl_font(run.get("bold", False), run.get("italic", False))
            color, bg = run_colors(run)
            x0 = px + m + p["indent"] + x
            if bg:
                c.setFillColor(_rl_color(bg))
                c.rect(x0 - 1, H - (y + line_h), chip_w + 2, line_h, stroke=0, fill=1)
            c.setFillColor(_rl_color(color))
            c.setFont(font, size)
            c.drawString(x0, H - (y + (line_h + size * 0.7) / 2), text)
    if p["numbered"]:
        mark = max(7, p["short"] / 45)
        ox, oy = p["page_xy"]
        for no, x, y in _badges(segments, scale):
            _rl_badge(c, ox + max(0, x - mark / 2), oy + max(0, y - mark / 2), no, mark, H)


def save_pdf(src, jobs, settings, out_path, pdf_lock=None):
    """Writes the original PDF with a translation panel added to each translated page.
    Untranslated pages are copied unchanged. jobs: {page index: [outputs]}."""
    import pypdfium2 as pdfium
    from reportlab.pdfgen import canvas as rl_canvas

    lock = pdf_lock or _NullLock()
    with lock:
        doc = pdfium.PdfDocument(str(src))
        sizes = {i: (doc[i].get_size(), doc[i].get_rotation()) for i in jobs}
    # 1. One overlay page per translated page, drawn with reportlab (real, selectable text).
    buf = io.BytesIO()
    rl = rl_canvas.Canvas(buf)
    plans = {}
    for i in sorted(jobs):
        outputs = [o for o in jobs[i] if o.get("translation") is not None]
        if not outputs:
            continue
        (w, h), rotation = sizes[i]
        o = outputs[0]
        scale = w / o["width"]  # OCR pixels → PDF points
        dpi = 72.0 / scale
        direct = len(outputs) == 1 and rotation == 0 and abs(o["height"] * scale - h) < 3
        if direct:
            p = plan(w, h, o["translation"], settings, _rl_measure, min_size=6.5)
            rl.setPageSize(p["canvas"])
            _draw_pdf_overlay(rl, p, o["translation"], scale)
            rl.showPage()
            plans[i] = ("overlay", p)
        else:  # rotated or dewarped pages: the corrected page image with the panel drawn in
            for o in outputs:
                with Image.open(o["png"]) as processed:
                    img = compose_image(processed.convert("RGB"), o["translation"], settings)
                pw, ph = img.width * 72.0 / dpi, img.height * 72.0 / dpi
                rl.setPageSize((pw, ph))
                from reportlab.lib.utils import ImageReader

                bio = io.BytesIO()
                img.save(bio, "JPEG", quality=92)
                bio.seek(0)
                rl.drawImage(ImageReader(bio), 0, 0, pw, ph)
                rl.showPage()
                plans.setdefault(i, ("pages", []))[1].append(None)
    rl.save()

    # 2. Assemble: original page as a form placed on a larger page, with the overlay on top.
    with lock:
        overlay = pdfium.PdfDocument(buf.getvalue())
        out = pdfium.PdfDocument.new()
        k = 0
        for i in range(len(doc)):
            if i not in plans:
                out.import_pages(doc, [i])
                continue
            mode, p = plans[i]
            if mode == "pages":
                out.import_pages(overlay, list(range(k, k + len(p))))
                k += len(p)
                continue
            W, H = p["canvas"]
            ox, oy = p["page_xy"]
            page = out.new_page(W, H)
            original = doc.page_as_xobject(i, out).as_pageobject()
            w, h = sizes[i][0]
            original.transform(pdfium.PdfMatrix().translate(ox, H - oy - h))
            page.insert_obj(original)
            panel = overlay.page_as_xobject(k, out).as_pageobject()
            page.insert_obj(panel)
            page.gen_content()
            k += 1
        out.save(str(out_path))
        # pypdfium2 frees the documents itself; closing them by hand in the wrong order fails
        del out, overlay, doc
    return out_path


class _NullLock:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False
