"""Local translation: model choice by graphics card, Ollama client
and text-type presets.

Everything runs on this PC. The only network traffic goes to the local Ollama server
(127.0.0.1) and, once, to the Ollama model registry when a model is downloaded.
"""

import json
import os
import platform
import re
import shutil
import subprocess
import sys
import textwrap
import time
import urllib.error
import urllib.request
from pathlib import Path

import styles as st

APP_DIR = Path(__file__).resolve().parent
CONFIG_PATH = APP_DIR / "translation_config.json"
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_OUT_DIR = Path.home() / "Documents" / "Japanese OCR Translations"

# ---------------------------------------------------------------- model tiers
# Chosen from the graphics card memory (VRAM). Edit this table to change the models;
# any model in the Ollama library that can follow instructions will work.
# YomiToku itself needs about 2 GB of VRAM next to the translation model.
TIERS = [
    {"id": "tiny", "min_vram_gb": 0, "model": "qwen3:4b", "download": "2.5 GB",
     "label": "Tiny · CPU or graphics card under 6 GB"},
    {"id": "small", "min_vram_gb": 6, "model": "qwen3:8b", "download": "5.2 GB",
     "label": "Small · graphics card with 6–11 GB"},
    {"id": "medium", "min_vram_gb": 12, "model": "qwen3:14b", "download": "9.3 GB",
     "label": "Medium · graphics card with 12–19 GB"},
    {"id": "large", "min_vram_gb": 20, "model": "qwen3:30b", "download": "19 GB",
     "label": "Large · graphics card with 20 GB or more"},
]

LANGUAGES = {"en": "English", "de": "German", "fr": "French", "es": "Spanish"}

# Text types steer word choice and tone. Each one is added to the translator's instructions.
GENRES = {
    "general": ("General", "General text. Use a neutral, natural style."),
    "business": ("Business / correspondence",
                 "Business documents, e-mails, invoices, contracts or reports. Use a formal, precise business "
                 "register. Render keigo as polite professional language, not as literal honorifics. "
                 "Keep company names, amounts, dates, reference numbers and units exact."),
    "legal": ("Legal / official",
              "Legal or official documents (contracts, terms, government forms, certificates). Be exact and "
              "literal where meaning matters; use the established legal terminology of the target language."),
    "technical": ("Technical / manual",
                  "Technical manuals, specifications, instructions or scientific text. Use standard technical "
                  "terminology, imperative mood for instructions, and keep model numbers and values unchanged."),
    "medical": ("Medical / pharmacy",
                "Medical documents, package inserts or health information. Use correct medical terminology "
                "and keep dosages and units exact."),
    "tourism": ("Tourism / travel",
                "Tourist information, signs, brochures, timetables, maps or hotel information. Use a friendly, "
                "clear style. Give place names in Hepburn romanization and keep well-known English names "
                "(e.g. Tokyo Station)."),
    "food": ("Menu / food",
             "Restaurant menus, recipes or food packaging. Name dishes in a way a foreign diner understands; "
             "keep the Japanese dish name in romaji where it is the usual name (e.g. ramen, karaage)."),
    "news": ("News / article", "News articles, blogs or essays. Use a clear journalistic style."),
    "literature": ("Literature / novel",
                   "Fiction or light novels. Keep the author's voice, tone, rhythm and character speech styles; "
                   "translate idioms by meaning."),
    "manga": ("Manga / comedy",
              "Manga, comics or comedy. Keep it punchy and natural like real dialogue. Carry over jokes, puns "
              "and tsukkomi by intent. Render stammering (べ、別に) as a stammer (\"I-it's not like…\") and "
              "drawn-out words naturally. Keep honorifics such as -san, -chan, -kun and senpai."),
    "casual": ("Casual / chat / social media",
               "Chats, social media posts or informal notes. Use casual, idiomatic language and slang that "
               "fits the target language."),
}

EXTRAS = {
    "extra": ("After hours",
              "Fiction written for grown-up readers, about grown-up characters. Translate explicit language "
              "naturally, with the same intensity as the original. Do not soften, summarize or skip anything, "
              "and do not add warnings. Keep honorifics."),
}
ALL_GENRES = {**GENRES, **EXTRAS}

POSITIONS = {"right", "left", "bottom", "top"}


# ---------------------------------------------------------------- config


def load_config():
    config = {"ollama_url": DEFAULT_OLLAMA_URL, "model": None, "tier": None}
    try:
        config.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    if not config.get("model"):
        tier = recommend_tier(detect_gpu())
        config.update(model=tier["model"], tier=tier["id"])
    return config


def save_config(**changes):
    config = load_config()
    config.update(changes)
    CONFIG_PATH.write_text(json.dumps(config, indent=2), encoding="utf-8")
    return config


# ---------------------------------------------------------------- hardware


def detect_gpu():
    """Returns {"name", "vram_gb", "kind"} for the best graphics device, or None for CPU only."""
    if shutil.which("nvidia-smi"):
        try:
            out = subprocess.run(
                ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=10, check=True,
            ).stdout
            gpus = []
            for line in out.strip().splitlines():
                name, mem = [part.strip() for part in line.rsplit(",", 1)]
                gpus.append({"name": name, "vram_gb": round(int(mem) / 1024, 1), "kind": "nvidia"})
            if gpus:
                return max(gpus, key=lambda g: g["vram_gb"])
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    if sys.platform == "darwin" and platform.machine() == "arm64":
        try:
            total = int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True,
                                       timeout=5).stdout)
            # Apple silicon shares memory; about two thirds of it can go to the GPU.
            return {"name": "Apple silicon", "vram_gb": round(total / 1024**3 * 0.66, 1), "kind": "apple"}
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    try:
        import torch

        if torch.cuda.is_available():
            props = torch.cuda.get_device_properties(0)
            return {"name": props.name, "vram_gb": round(props.total_memory / 1024**3, 1), "kind": "cuda"}
    except Exception:
        pass
    return None


def recommend_tier(gpu):
    vram = gpu["vram_gb"] if gpu else 0
    best = TIERS[0]
    for tier in TIERS:
        if vram >= tier["min_vram_gb"]:
            best = tier
    return best


def tier_by_id(tier_id):
    return next((t for t in TIERS if t["id"] == tier_id), None)


# ---------------------------------------------------------------- ollama


class TranslationError(Exception):
    """A translation problem that can be shown to the user as is."""


def _request(url, path, body=None, timeout=10):
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url.rstrip("/") + path, data=data,
                                 headers={"Content-Type": "application/json"})
    return urllib.request.urlopen(req, timeout=timeout)


def ollama_running(url):
    try:
        with _request(url, "/api/version", timeout=2) as resp:
            return json.load(resp).get("version")
    except (OSError, ValueError):
        return None


def find_ollama():
    path = shutil.which("ollama")
    if path:
        return path
    candidates = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe",
        Path("/usr/local/bin/ollama"),
        Path("/Applications/Ollama.app/Contents/Resources/ollama"),
    ]
    return next((str(p) for p in candidates if p.is_file()), None)


def ensure_ollama(url):
    """Starts the Ollama server in the background when it is installed but not running."""
    if ollama_running(url):
        return True
    exe = find_ollama()
    if not exe:
        return False
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS
    subprocess.Popen([exe, "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     stdin=subprocess.DEVNULL, creationflags=flags)
    for _ in range(30):
        time.sleep(0.5)
        if ollama_running(url):
            return True
    return False


def installed_models(url):
    try:
        with _request(url, "/api/tags", timeout=5) as resp:
            return sorted(m["name"] for m in json.load(resp).get("models", []))
    except (OSError, ValueError):
        return []


def has_model(url, model):
    names = installed_models(url)
    return model in names or (":" not in model and f"{model}:latest" in names)


def pull_model(url, model, progress=None):
    """Downloads a model through Ollama. progress(text, fraction or None) is called while it runs."""
    try:
        with _request(url, "/api/pull", {"model": model, "stream": True}, timeout=3600) as resp:
            for line in resp:
                if not line.strip():
                    continue
                event = json.loads(line)
                if event.get("error"):
                    raise TranslationError(event["error"])
                if progress:
                    total, done = event.get("total"), event.get("completed")
                    progress(event.get("status", ""), done / total if total and done else None)
    except urllib.error.HTTPError as exc:
        raise TranslationError(_http_error(exc)) from exc
    except OSError as exc:
        raise TranslationError(f"Could not reach Ollama: {exc}") from exc


def _http_error(exc):
    try:
        return json.loads(exc.read()).get("error") or str(exc)
    except Exception:
        return str(exc)


def chat_json(url, model, messages, schema, timeout=900):
    body = {
        "model": model,
        "messages": messages,
        "stream": False,
        "format": schema,
        "think": False,  # Qwen3 and similar models answer directly instead of reasoning first
        "keep_alive": "15m",
        "options": {"temperature": 0.2, "num_ctx": 8192},
    }
    for attempt in range(2):
        try:
            with _request(url, "/api/chat", body, timeout=timeout) as resp:
                content = json.load(resp)["message"]["content"]
            return json.loads(content)
        except urllib.error.HTTPError as exc:
            message = _http_error(exc)
            if attempt == 0 and "think" in message.lower():
                body.pop("think")  # models without a thinking mode reject the setting
                continue
            if "not found" in message.lower():
                raise TranslationError(f"The model {model} is not installed. Download it in Settings.") from exc
            raise TranslationError(f"Ollama: {message}") from exc
        except (OSError, ValueError, KeyError) as exc:
            raise TranslationError(f"Could not reach the translation model: {exc}") from exc
    raise TranslationError("The translation model did not answer.")


# ---------------------------------------------------------------- segments


LIST_START = re.compile(r"^\s*([・•●○◆◇■□▪▶►※＊*\-–—]|\(?\d{1,3}[\).．.、]|[（(]\d{1,3}[）)]|[①-⑳]|[a-zA-Z][\).]\s)")
SENTENCE_END = re.compile(r"[。．.!?！？」』）)…♪〜~]\s*$")


def flow_lines(text):
    """Joins the visual line wraps of a Japanese paragraph into running text. Breaks stay only
    before list items, so the translation reads like normal prose instead of short broken lines."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return ""
    out = lines[0]
    for line in lines[1:]:
        if LIST_START.match(line):
            out += "\n" + line
        else:
            ascii_edge = out[-1:].isascii() and out[-1:].isalnum() and line[:1].isascii() and line[:1].isalnum()
            out += (" " if ascii_edge else "") + line
    return out


def _char_size(box):
    return max(1, min(box[2] - box[0], box[3] - box[1]))


def _gap(a, b):
    dx = max(0, max(a[0], b[0]) - min(a[2], b[2]))
    dy = max(0, max(a[1], b[1]) - min(a[3], b[3]))
    return max(dx, dy)


def merge_fragments(items):
    """Joins blocks that are pieces of one sentence: neighbours in reading order that sit close
    together, have similar text size, and where the first one does not end a sentence.
    This avoids translations of single words (split speech bubbles, vertical columns)."""
    merged = []
    for item in items:
        order, kind, box, text = item
        if merged:
            p_order, p_kind, p_box, p_text = merged[-1]
            size_a, size_b = _char_size(p_box), _char_size(box)
            if (kind == p_kind and kind in {"paragraph", "figure"}
                    and not SENTENCE_END.search(p_text)
                    and not LIST_START.match(text)
                    and max(size_a, size_b) / min(size_a, size_b) < 1.7
                    and _gap(p_box, box) < 0.9 * min(size_a, size_b)):
                union = [min(p_box[0], box[0]), min(p_box[1], box[1]), max(p_box[2], box[2]), max(p_box[3], box[3])]
                merged[-1] = (p_order, kind, union, p_text + text)
                continue
        merged.append(item)
    return merged


def _rank(order):
    return 10**9 if order is None else order


def segments_from_result(result):
    """Text blocks of a YomiToku page in reading order: [{"id", "kind", "box", "text"}]."""
    items = []
    for p in result.paragraphs:
        if (p.contents or "").strip():
            items.append((p.order, "heading" if p.role == "section_headings" else "paragraph", list(p.box),
                          flow_lines(p.contents)))
    for t in result.tables:
        rows = {}
        for c in sorted(t.cells, key=lambda c: (c.row, c.col)):
            rows.setdefault(c.row, []).append(flow_lines(c.contents or "").replace("\n", " "))
        text = "\n".join(" | ".join(cells) for _, cells in sorted(rows.items()) if any(cells))
        if text.strip():
            items.append((t.order, "table", list(t.box), text))
    for f in result.figures:
        # A whole comic page can be one figure, so every speech bubble or label in it is its own block.
        for n, p in enumerate(f.paragraphs):
            text = flow_lines(p.contents or "")
            if text:
                items.append(((_rank(f.order), n if p.order is None else p.order), "figure", list(p.box), text))
    items.sort(key=lambda it: it[0] if isinstance(it[0], tuple) else (_rank(it[0]), 0))
    items = merge_fragments(items)
    return [{"id": i + 1, "kind": kind, "box": box, "text": text.strip()}
            for i, (_, kind, box, text) in enumerate(items)]


# Hearts, stars, notes, emoji and other pictures in the text are not translated.
DECORATION = re.compile(
    "[\u2600-\u2712\u2715-\u2775\u2794-\u27bf\u2b00-\u2bff\U0001f000-\U0001faff\ufe0f\u200d\u2661\u2665\u2763\u2764"
    "\u2605\u2606\u266a\u266b\u266c\u266d\u266f\u3030\u303d\u2049\u203c]+")
DECORATION_WORDS = re.compile(
    r"\s*[\(\[（【]\s*(?:hearts?|stars?|music(?:al)? notes?|notes?|emojis?|sparkles?|kiss(?:es)?|"
    r"herz(?:en)?|sterne?|noten?|c(?:œ|oe)urs?|[ée]toiles?|corazon(?:es)?|corazón|estrellas?)\s*[\)\]）】]",
    re.IGNORECASE)


# Punctuation in its vertical-writing form, mapped one to one to the normal form.
VERTICAL = str.maketrans({"⋮": "…", "︙": "…", "︰": "‥", "︱": "ー", "︲": "–", "︳": "_", "︴": "_",
                          "︵": "（", "︶": "）", "︷": "｛", "︸": "｝", "︹": "〔", "︺": "〕", "︻": "【",
                          "︼": "】", "︽": "《", "︾": "》", "︿": "〈", "﹀": "〉", "﹁": "「", "﹂": "」",
                          "﹃": "『", "﹄": "』", "︐": "、", "︑": "、", "︒": "。", "︓": "：", "︔": "；",
                          "︕": "！", "︖": "？", "〳": "", "〴": "", "〵": ""})


def strip_decoration(text):
    text = text.translate(VERTICAL)
    text = re.sub("[\u2606\u2605]+\u5f61", "", text)  # ☆彡 star trail
    text = DECORATION_WORDS.sub("", DECORATION.sub("", text))
    return re.sub(r"[ \t]{2,}", " ", text).strip()


def flow_translation(text, kind):
    """Removes line breaks the model copied from the layout; keeps rows of tables and list items."""
    if kind == "table":
        return text
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return ""
    out = lines[0]
    for line in lines[1:]:
        out += ("\n" if LIST_START.match(line) else " ") + line
    return out


SCHEMA = {
    "type": "object",
    "properties": {
        "translations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "kind": {"type": "string", "enum": ["text", "sound_effect"]},
                    "text": {"type": "string"},
                },
                "required": ["id", "kind", "text"],
            },
        }
    },
    "required": ["translations"],
}


def system_prompt(lang, genre, context, glossary):
    language = LANGUAGES.get(lang, "English")
    _, guidance = ALL_GENRES.get(genre, GENRES["general"])
    parts = [
        f"You are an expert Japanese-to-{language} translator. Translate the Japanese text segments "
        f"into natural, fluent {language}.",
        f"Text type: {guidance}",
        textwrap.dedent(f"""\
            Rules:
            - Translate every segment completely and faithfully. Never skip, summarize or merge segments.
            - The text comes from OCR and may contain misread characters or broken lines. Use the
              surrounding segments to work out the intended meaning.
            - Keep numbers, amounts, dates, codes, e-mail addresses and URLs exactly as written.
              Write personal names in Hepburn romanization, family name first as in the original.
            - Table segments use " | " between cells and line breaks between rows: keep that structure.
            - Write each segment as flowing text, the way a European reader expects to read it:
              complete, natural sentences in normal word order, with no line breaks inside a
              sentence. Use a line break only before a list item or between table rows.
            - Leave out hearts, stars, music notes, emoji and other decorative symbols (♡ ♥ ☆ ★ ♪).
              Do not describe them in words such as "(heart)".
            - Some segments mark differently colored or bold words with tags such as <s1>…</s1>.
              Put the same tag pair around the words of your translation that correspond to the
              tagged Japanese words. Keep every tag pair exactly once; never add other tags.
            - Set "kind" to "sound_effect" when the whole segment is only an onomatopoeia or sound
              effect drawn into a picture (for example ドン, ゴゴゴ, バキッ, ぷるん, ズキズキ, ピシッ), or
              meaningless characters misread from lines and drawings. Its "text" may then be empty.
              Use "text" for everything else, including exclamations and short spoken words
              (はい, えっ, ありがとう) and real katakana words (コーヒー, サービス).
            - Output only the translation in {language}: no notes, explanations or Japanese text,
              unless a term has no translation (then romanize it).
            - Answer with JSON: {{"translations": [{{"id": <segment id>, "kind": "text", "text": "<translation>"}}]}},
              one entry for each input segment, with the same ids."""),
    ]
    if context.strip():
        parts.append(f"Background from the user about this document: {context.strip()}")
    terms = [line.strip() for line in glossary.splitlines() if "=" in line]
    if terms:
        parts.append("Glossary — always use these translations:\n" + "\n".join(terms))
    return "\n\n".join(parts)


def _chunks(segments, limit=1800):
    chunk, size = [], 0
    for seg in segments:
        if chunk and size + len(seg["source"]) > limit:
            yield chunk
            chunk, size = [], 0
        chunk.append(seg)
        size += len(seg["source"])
    if chunk:
        yield chunk


def translate_segments(segments, settings, progress=None, words_of=None):
    """Translates the segments in place. Adds "translation" (plain text), "runs" (styled parts),
    "skip" (why a block is left out, or None) and "no" (display number of kept blocks).
    words_of(seg) returns the OCR lines of a block, for the noise check."""
    skip_sfx = settings.get("skip_sfx", True)
    todo = []
    for seg in segments:
        seg["skip"] = st.noise_reason(seg, words_of(seg) if words_of else []) if skip_sfx else None
        if seg["skip"]:
            seg["translation"], seg["runs"] = "", []
            continue
        seg["source"], seg["tags"] = st.tagged_source(seg)
        seg["source"] = strip_decoration(seg["source"])
        if not re.sub(r"</?s\d+>", "", seg["source"]).strip():
            seg.update(skip="symbols", translation="", runs=[])
            continue
        todo.append(seg)

    system = system_prompt(settings["lang"], settings["genre"], settings.get("context", ""),
                           settings.get("glossary", ""))
    previous = []
    chunks = list(_chunks(todo))
    for n, chunk in enumerate(chunks):
        if progress:
            progress(n, len(chunks))
        payload = {"segments": [{"id": s["id"], "text": s["source"]} for s in chunk]}
        user = ""
        if previous:
            user += ("Earlier on this page (already translated, for context only):\n"
                     + "\n".join(previous[-4:]) + "\n\n")
        user += "Translate these segments:\n" + json.dumps(payload, ensure_ascii=False)
        found = _ask(settings, system, user)
        missing = [s for s in chunk if s["id"] not in found or
                   (not found[s["id"]][1].strip() and found[s["id"]][0] != "sound_effect")]
        for seg in missing:  # one more try, one segment at a time
            single = json.dumps({"segments": [{"id": seg["id"], "text": seg["source"]}]}, ensure_ascii=False)
            found.update(_ask(settings, system, "Translate these segments:\n" + single))
        for seg in chunk:
            kind, text = found.get(seg["id"], ("text", ""))
            # Only short kana blocks may be dropped as sound effects, so real text is never lost.
            if skip_sfx and kind == "sound_effect" and st.sfx_candidate(seg):
                seg.update(skip="sound effect", translation="", runs=[])
                continue
            text = flow_translation(strip_decoration(text), seg["kind"]) or "[not translated] " + seg["text"]
            seg["runs"] = st.runs_from_translation(text, seg, seg["tags"])
            seg["translation"] = st.plain(seg["runs"])
            previous.append(seg["translation"][:300])

    number = 0
    for seg in segments:
        seg.pop("source", None)
        seg.pop("tags", None)
        seg.pop("char_styles", None)
        if seg.get("skip"):
            seg["no"] = None
        else:
            number += 1
            seg["no"] = number
    return segments


def _ask(settings, system, user):
    answer = chat_json(settings["url"], settings["model"],
                       [{"role": "system", "content": system}, {"role": "user", "content": user}], SCHEMA)
    found = {}
    for entry in answer.get("translations", []) if isinstance(answer, dict) else []:
        try:
            found[int(entry["id"])] = (str(entry.get("kind") or "text"), str(entry.get("text") or ""))
        except (KeyError, TypeError, ValueError):
            continue
    return found


def kept(segments):
    return [s for s in segments if not s.get("skip")]


# ---------------------------------------------------------------- output files


def next_name(folder, base, original_stem, ext):
    """<base>_001_translated.ext with the next free number, or <original>_translated.ext without a base."""
    if base:
        pattern = re.compile(rf"^{re.escape(base)}_(\d+)_translated\.", re.IGNORECASE)
        used = [int(m.group(1)) for p in folder.iterdir() if (m := pattern.match(p.name))]
        number = max(used, default=0) + 1
        while True:
            path = folder / f"{base}_{number:03d}_translated.{ext}"
            if not path.exists():
                return path
            number += 1
    path = folder / f"{original_stem}_translated.{ext}"
    n = 2
    while path.exists():
        path = folder / f"{original_stem}_{n}_translated.{ext}"
        n += 1
    return path


def _md_run(run):
    text = run["text"]
    lead, core, trail = re.match(r"^(\s*)(.*?)(\s*)$", text, re.S).groups()
    if not core:
        return text
    if run.get("bold") and run.get("italic"):
        core = f"***{core}***"
    elif run.get("bold"):
        core = f"**{core}**"
    elif run.get("italic"):
        core = f"*{core}*"
    if run.get("color") or run.get("bg"):
        css = ";".join(f"{k}:{v}" for k, v in (("color", run.get("color")), ("background", run.get("bg"))) if v)
        core = f'<span style="{css}">{core}</span>'
    return lead + core + trail


def translation_markdown(name, pages, settings, include_original):
    language = LANGUAGES.get(settings["lang"], "English")
    lines = [f"# {name} — {language} translation", ""]
    for label, segments in pages:
        if len(pages) > 1:
            lines += [f"## {label}", ""]
        for seg in kept(segments):
            text = "".join(_md_run(r) for r in seg["runs"])
            lines += [f"{seg['no']}. " + text.replace("\n", "  \n   "), ""]
            if include_original:
                lines += ["   > " + seg["text"].replace("\n", "\n   > "), ""]
    return "\n".join(lines)
