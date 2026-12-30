"""Reads the look of the Japanese text on a page (text color, background color, bold, italic)
so the translation can be shown in the same style, and finds blocks that are not words:
sound effects, symbols and OCR noise from drawings.
"""

import re
import unicodedata

import cv2
import numpy as np

# ---------------------------------------------------------------- text style

DEFAULT = {"color": None, "bg": None, "bold": False, "italic": False}


def _hex(rgb):
    return "#%02x%02x%02x" % tuple(int(max(0, min(255, round(v)))) for v in rgb)


def _luminance(rgb):
    def chan(v):
        v = v / 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

    r, g, b = (chan(float(v)) for v in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def _saturation(rgb):
    hi, lo = max(rgb), min(rgb)
    return 0 if hi == 0 else (hi - lo) / hi


def _dist(a, b):
    return float(np.linalg.norm(np.asarray(a, float) - np.asarray(b, float)))


def _char_weight(ch):
    return 1.0 if unicodedata.east_asian_width(ch) in ("F", "W", "A") else 0.55


def _word_rect(word, shape):
    pts = np.asarray(word.points, float)
    x1, y1 = np.floor(pts.min(0)).astype(int)
    x2, y2 = np.ceil(pts.max(0)).astype(int)
    h, w = shape[:2]
    return max(0, x1), max(0, y1), min(w, x2), min(h, y2)


def _stroke_ratio(mask, size):
    """Average stroke thickness relative to the character size (bold text scores higher)."""
    area = int(mask.sum())
    if area < 12 or size <= 0:
        return None
    eroded = cv2.erode(mask.astype(np.uint8), np.ones((3, 3), np.uint8))
    perimeter = area - int(eroded.sum())
    if perimeter <= 0:
        return None
    return (2.0 * area / perimeter) / size


def _slant(mask):
    """Angle in degrees of the shear that makes the strokes most upright (italic text ≈ 10–15°)."""
    h, w = mask.shape
    if h < 10 or w < 20:
        return 0.0, 0.0
    scale = min(1.0, 48 / h)
    small = cv2.resize(mask.astype(np.uint8) * 255, (max(1, int(w * scale)), max(1, int(h * scale))),
                       interpolation=cv2.INTER_AREA)
    sh, sw = small.shape
    scores = {}
    for angle in range(-16, 17, 2):
        shift = np.tan(np.radians(angle))
        m = np.float32([[1, shift, -shift * sh / 2], [0, 1, 0]])
        sheared = cv2.warpAffine(small, m, (sw, sh))
        profile = sheared.sum(0).astype(float)
        scores[angle] = float((profile ** 2).sum())
    best = max(scores, key=scores.get)
    gain = scores[best] / scores[0] - 1 if scores[0] else 0
    return float(best), gain


def _analyze_word(img, word):
    """Per-character colors and stroke ratios of one text line, plus its background and slant."""
    x1, y1, x2, y2 = _word_rect(word, img.shape)
    text = word.content or ""
    if x2 - x1 < 4 or y2 - y1 < 4 or not text:
        return None
    crop = img[y1:y2, x1:x2].astype(np.int16)
    border = np.concatenate([crop[0], crop[-1], crop[:, 0], crop[:, -1]])
    bg = np.median(border, axis=0)
    dist = np.linalg.norm(crop - bg, axis=2)
    peak = float(dist.max())
    if peak < 40:
        return None
    thresh = max(40.0, peak * 0.45)
    mask = dist > thresh

    vertical = word.direction == "vertical"
    size = (x2 - x1) if vertical else (y2 - y1)
    weights = [_char_weight(c) for c in text]
    total = sum(weights) or 1
    length = (y2 - y1) if vertical else (x2 - x1)
    chars, pos = [], 0.0
    for ch, wgt in zip(text, weights):
        a, b = int(pos / total * length), int((pos + wgt) / total * length)
        pos += wgt
        cell = mask[a:b, :] if vertical else mask[:, a:b]
        cell_px = crop[a:b, :] if vertical else crop[:, a:b]
        cell_d = dist[a:b, :] if vertical else dist[:, a:b]
        if ch.isspace() or cell.sum() < 4:
            chars.append(None)
            continue
        core = cell & (cell_d >= np.percentile(cell_d[cell], 50))
        color = np.median(cell_px[core if core.sum() >= 3 else cell], axis=0)[::-1]  # BGR → RGB
        chars.append({"color": color, "stroke": _stroke_ratio(cell, size)})
    angle, gain = (0.0, 0.0) if vertical else _slant(mask)
    return {"chars": chars, "bg": bg[::-1], "italic": abs(angle) >= 8 and gain > 0.06,
            "stroke": _stroke_ratio(mask, size)}


def _inside(word, box):
    pts = np.asarray(word.points, float)
    cx, cy = pts.mean(0)
    return box[0] - 2 <= cx <= box[2] + 2 and box[1] - 2 <= cy <= box[3] + 2


def apply_styles(img, result, segments):
    """Sets seg["char_styles"] (one style dict per character of seg["text"]) and seg["style"]
    (the style of the whole block when it has one). img is the BGR page image."""
    words = [w for w in result.words if (w.content or "").strip()]
    analyzed = {id(w): _analyze_word(img, w) for w in words}

    # Page defaults: the most common text color, background and stroke thickness.
    colors, strokes, bgs = [], [], []
    for info in analyzed.values():
        if not info:
            continue
        bgs.append(info["bg"])
        if info["stroke"]:
            strokes.append(info["stroke"])
        colors += [c["color"] for c in info["chars"] if c]
    if not colors:
        return segments
    page_bg = np.median(np.asarray(bgs), axis=0)
    base_color = _dominant(colors)
    base_stroke = float(np.median(strokes)) if strokes else None

    palette = []

    def snap(color):
        for known in palette:
            if _dist(known, color) < 55:
                return known
        palette.append(color)
        return color

    for seg in segments:
        seg_words = [w for w in words if _inside(w, seg["box"])]
        styles = [None] * len(seg["text"])
        cursor = 0
        for w in sorted(seg_words, key=lambda w: (np.asarray(w.points)[:, 1].min(), np.asarray(w.points)[:, 0].min())):
            info = analyzed.get(id(w))
            if not info:
                continue
            start = seg["text"].find(w.content, cursor)
            if start < 0:
                start = seg["text"].find(w.content)
            if start < 0:
                continue
            cursor = start + len(w.content)
            word_bg = info["bg"]
            own_bg = _dist(word_bg, page_bg) > 60
            bold_word = bool(base_stroke and info["stroke"] and info["stroke"] > base_stroke * 1.35)
            for i, ch in enumerate(info["chars"]):
                style = dict(DEFAULT)
                if ch:
                    color = ch["color"]
                    # Near-black greys count as the normal text color; dark blue or red do not.
                    distinct = _dist(color, base_color) > 70 and not (
                        _luminance(color) < 0.08 and _luminance(base_color) < 0.08
                        and _saturation(color) < 0.35 and _saturation(base_color) < 0.35)
                    if distinct:
                        style["color"] = _hex(snap(color))
                    stroke = ch["stroke"]
                    style["bold"] = bold_word or bool(base_stroke and stroke and stroke > base_stroke * 1.6)
                if own_bg:
                    style["bg"] = _hex(word_bg)
                    if not style["color"] and contrast(base_color, word_bg) < 3:
                        style["color"] = _hex(ch["color"]) if ch else _hex((255, 255, 255))
                style["italic"] = info["italic"]
                styles[start + i] = style
        _smooth_bold(styles)
        seg["char_styles"] = [s or dict(DEFAULT) for s in styles]
        seg["style"] = _block_style(seg["char_styles"], seg["text"])
    return segments


def _dominant(colors):
    arr = np.asarray(colors, float)
    best, best_n = arr[0], 0
    for c in arr[:: max(1, len(arr) // 200)]:
        n = int((np.linalg.norm(arr - c, axis=1) < 50).sum())
        if n > best_n:
            best, best_n = c, n
    return np.median(arr[np.linalg.norm(arr - best, axis=1) < 50], axis=0)


def _smooth_bold(styles):
    """Single bold characters are usually measuring noise: drop them."""
    flags = [bool(s and s["bold"]) for s in styles]
    for i, flag in enumerate(flags):
        if flag and not ((i > 0 and flags[i - 1]) or (i + 1 < len(flags) and flags[i + 1])):
            styles[i]["bold"] = False


def style_key(style):
    return (style["color"], style["bg"], style["bold"], style["italic"])


def _block_style(char_styles, text):
    keys = [style_key(s) for s, ch in zip(char_styles, text) if not ch.isspace()]
    if not keys:
        return dict(DEFAULT)
    top = max(set(keys), key=keys.count)
    if keys.count(top) / len(keys) >= 0.85:
        return dict(zip(("color", "bg", "bold", "italic"), top))
    return None  # mixed styles inside the block


def tagged_source(seg):
    """Japanese text with <s1>…</s1> around parts that look different from the rest of the block.
    Returns (text, {tag number: style})."""
    styles = seg.get("char_styles")
    if not styles or seg.get("style") is not None:
        return seg["text"], {}
    base = _block_base(styles, seg["text"])
    out, tags, numbers = [], {}, {}
    current = None
    for ch, style in zip(seg["text"], styles):
        key = style_key(style)
        if ch.isspace() and current is not None:
            out.append(ch)
            continue
        wanted = None if key == base else key
        if wanted != current:
            if current is not None:
                out.append(f"</s{numbers[current]}>")
            if wanted is not None:
                numbers.setdefault(wanted, len(numbers) + 1)
                tags[numbers[wanted]] = dict(zip(("color", "bg", "bold", "italic"), wanted))
                out.append(f"<s{numbers[wanted]}>")
            current = wanted
        out.append(ch)
    if current is not None:
        out.append(f"</s{numbers[current]}>")
    return "".join(out), tags


def _block_base(styles, text):
    keys = [style_key(s) for s, ch in zip(styles, text) if not ch.isspace()]
    return max(set(keys), key=keys.count) if keys else style_key(DEFAULT)


TAG = re.compile(r"<s(\d+)>(.*?)</s\1>", re.S)


def runs_from_translation(translation, seg, tags):
    """Splits a translation with <sN> tags into styled runs: [{"text", "color", "bg", "bold", "italic"}]."""
    block = seg.get("style")
    if block is None and seg.get("char_styles"):
        block = dict(zip(("color", "bg", "bold", "italic"), _block_base(seg["char_styles"], seg["text"])))
    block = dict(block or DEFAULT)
    if seg.get("kind") == "heading":
        block["bold"] = True
    runs, pos = [], 0
    for m in TAG.finditer(translation):
        if m.start() > pos:
            runs.append({**block, "text": translation[pos:m.start()]})
        style = tags.get(int(m.group(1)))
        tagged = {**block, **style} if style else dict(block)
        if seg.get("kind") == "heading":
            tagged["bold"] = True
        runs.append({**tagged, "text": m.group(2)})
        pos = m.end()
    if pos < len(translation):
        runs.append({**block, "text": translation[pos:]})
    for run in runs:  # leftover or broken tags
        run["text"] = re.sub(r"</?s\d+>", "", run["text"])
    runs = [r for r in runs if r["text"]]
    if tags and len(runs) <= 1 and not TAG.search(translation):
        # The model dropped the tags: color the whole block when one style covers most of it.
        counts = {}
        for s, ch in zip(seg["char_styles"], seg["text"]):
            if not ch.isspace():
                counts[style_key(s)] = counts.get(style_key(s), 0) + 1
        top = max(counts, key=counts.get)
        if counts[top] / sum(counts.values()) >= 0.6:
            runs = [{**dict(zip(("color", "bg", "bold", "italic"), top)), "text": "".join(r["text"] for r in runs)}]
    return runs or [{**block, "text": ""}]


def plain(runs):
    return "".join(r["text"] for r in runs)


# ---------------------------------------------------------------- sound effects and noise

KANA_SFX = re.compile(r"^[\u3040-\u309f\u30a0-\u30ff\uff66-\uff9fー〜～~・…‥!?！？♪♡♥☆★、。\s]+$")
LETTERS = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaffA-Za-z0-9\uff10-\uff19\uff21-\uff5a]")
LINE_LIKE = set("一二三ニトノハミヘロ口|｜/／\\＼ー－-_＿=＝~〜～・.,，:;'\"`丶ヽヾ丿乀ｌlI↑↓←→")
KATAKANA = re.compile(r"^[\u30a0-\u30ff\uff66-\uff9f]+$")


def _base(text):
    return re.sub(r"[\s!?！？♪♡♥☆★、。…‥・〜～~ー－-]", "", text)


def noise_reason(seg, words):
    """Rule-based check: returns a reason when the block is clearly not text, else None."""
    text = seg["text"].strip()
    if not LETTERS.search(text):
        return "symbols"
    core = re.sub(r"\s", "", text)
    if len(core) <= 2 and all(ch in LINE_LIKE for ch in core):
        return "OCR noise"
    scores = [w.rec_score for w in words if w.rec_score is not None]
    if scores and len(core) <= 4 and sum(scores) / len(scores) < 0.45:
        return "OCR noise"
    base = _base(text)
    if KANA_SFX.match(text) and KATAKANA.match(base or "-") and len(base) >= 2:
        # Repeated katakana such as ゴゴゴ, ドドド, ドキドキ, ザワザワ are sound effects
        # (repeated hiragana is often a real word: はいはい, まあまあ).
        for size in (1, 2, 3):
            unit = base[:size]
            if len(base) >= size * 2 and len(base) % size == 0 and unit * (len(base) // size) == base:
                return "sound effect"
    return None


def sfx_candidate(seg):
    """Short kana-only blocks that might be a sound effect; the translation model decides."""
    text = seg["text"].strip()
    return bool(KANA_SFX.match(text)) and 0 < len(_base(text)) <= 8


def words_in(result, box):
    return [w for w in result.words if (w.content or "").strip() and _inside(w, box)]
