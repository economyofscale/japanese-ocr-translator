"""Local web interface for reading and translating Japanese documents. Runs only on this PC (127.0.0.1).

Unofficial. Text recognition is done by YomiToku (https://github.com/kotaro-kinoshita/yomitoku).
"""

import argparse
import json
import mimetypes
import os
import queue
import subprocess
import sys
import re
import shutil
import tempfile
import threading
import time
import traceback
import uuid
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, quote, unquote, urlparse

import cv2
import numpy as np
from PIL import Image, ImageOps

import compose
import styles as st
import translate as tl

APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"
DATA_DIR = Path(tempfile.mkdtemp(prefix="japanese-ocr-translator-"))

IMAGE_EXTS = {"jpg", "jpeg", "png", "bmp", "tif", "tiff", "webp"}
INPUT_EXTS = IMAGE_EXTS | {"pdf"}
EXPORT_FORMATS = {"md", "html", "json", "csv", "pdf", "translated"}
MAX_UPLOAD_BYTES = 2 * 1024**3
PREVIEW_DPI = 110

LOCK = threading.RLock()
# PDFium is not thread-safe: concurrent use corrupts the heap and kills the process.
PDF_LOCK = threading.RLock()
FILES = {}
JOBS = queue.Queue()
BUSY = {"queued", "running", "translating"}
RUN = {"active": False, "label": "Idle", "done": 0, "total": 0}
ENGINE = {"analyzer": None, "key": None, "device": None}
# Download state of a translation model, and the files written to the output folder.
MODEL_PULL = {"model": None, "status": "", "fraction": None, "error": None}
SAVED = []
GPU = {}


class ClientError(Exception):
    """A request problem that can be shown to the user as is."""


# ---------------------------------------------------------------- files


def safe_stem(name):
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", Path(name).stem).strip(" .")
    return stem[:80] or "document"


def add_file(name, source):
    name = Path(name.replace("\\", "/")).name
    ext = Path(name).suffix[1:].lower()
    if ext not in INPUT_EXTS:
        source.unlink(missing_ok=True)
        raise ClientError(f"Unsupported file type: {name}")

    fid = uuid.uuid4().hex[:12]
    folder = DATA_DIR / fid
    folder.mkdir()
    try:
        if ext == "webp":
            # YomiToku has no WebP loader, so the first frame is stored as a lossless PNG.
            path = folder / "input.png"
            with Image.open(source) as img:
                ImageOps.exif_transpose(img).convert("RGB").save(path)
            shutil.move(str(source), folder / "original.webp")
        else:
            path = folder / f"input.{ext}"
            shutil.move(str(source), path)

        from yomitoku.data.functions import load_image, load_pdf

        kind = "pdf" if ext == "pdf" else "image"
        if kind == "pdf":
            with PDF_LOCK:
                count = len(load_pdf(path))
        else:
            count = len(load_image(path))
    except ClientError:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    except Exception as exc:
        shutil.rmtree(folder, ignore_errors=True)
        source.unlink(missing_ok=True)
        raise ClientError(f"Could not read {name}: {exc}") from exc

    pages = [
        {"index": i, "status": "ready", "error": None, "seconds": None, "outputs": []}
        for i in range(count)
    ]
    with LOCK:
        original = folder / "original.webp" if ext == "webp" else path
        FILES[fid] = {"id": fid, "name": name, "kind": kind, "path": path, "original": original,
                      "folder": folder, "pages": pages}
    return fid


def page_array(item, index, dpi):
    from yomitoku.data.functions import load_image, load_pdf

    if item["kind"] == "pdf":
        with PDF_LOCK:
            return load_pdf(item["path"], dpi=dpi)[index]
    return load_image(item["path"])[index]


def get_file_page(fid, index):
    item = FILES.get(fid)
    if item is None or not 0 <= index < len(item["pages"]):
        raise ClientError("Page not found")
    return item, item["pages"][index]


def write_image(path, img, **params):
    flags = [v for pair in params.values() for v in pair]
    ok, data = cv2.imencode(path.suffix, img, flags)
    if not ok:
        raise RuntimeError("Could not encode image")
    path.write_bytes(data.tobytes())


def read_image(path):
    return cv2.imdecode(np.fromfile(str(path), np.uint8), cv2.IMREAD_COLOR)


def preview_path(item, index, thumb=False):
    path = item["folder"] / f"{'thumb' if thumb else 'preview'}_{index}.jpg"
    with PDF_LOCK:  # also stops two requests from writing the same cached file
        if not path.exists():
            img = page_array(item, index, PREVIEW_DPI)
            if thumb:
                scale = min(120 / img.shape[1], 150 / img.shape[0], 1)
                img = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
            write_image(path, img, quality=(cv2.IMWRITE_JPEG_QUALITY, 85))
    return path


def public_state():
    with LOCK:
        return {
            "device": ENGINE["device"],
            "run": dict(RUN),
            "pull": dict(MODEL_PULL),
            "saved": SAVED[-30:],
            "files": [
                {
                    "id": f["id"],
                    "name": f["name"],
                    "kind": f["kind"],
                    "pages": [
                        {
                            "index": p["index"],
                            "status": p["status"],
                            "error": p["error"],
                            "seconds": p["seconds"],
                            "outputs": len(p["outputs"]),
                            "translated": any(o.get("translation") is not None for o in p["outputs"]),
                            "translate_error": p.get("translate_error"),
                        }
                        for p in f["pages"]
                    ],
                }
                for f in FILES.values()
            ],
        }


# ---------------------------------------------------------------- analysis


def clean_options(raw):
    raw = raw or {}
    order = raw.get("reading_order", "auto")
    if order not in {"auto", "left2right", "top2bottom", "right2left"}:
        order = "auto"
    try:
        dpi = max(72, min(600, int(raw.get("dpi", 200))))
    except (TypeError, ValueError):
        dpi = 200
    return {
        "lite": bool(raw.get("lite")),
        "dewarp": bool(raw.get("dewarp")),
        "ignore_meta": bool(raw.get("ignore_meta")),
        "ignore_ruby": bool(raw.get("ignore_ruby")),
        "reading_order": order,
        "dpi": dpi,
    }


def clean_translation(raw):
    """Translation settings of a run, or None for OCR only."""
    raw = raw or {}
    mode = raw.get("mode")
    if mode not in {"translate", "compose"}:
        return None
    config = tl.load_config()
    model = str(raw.get("model") or config["model"])
    if not re.fullmatch(r"[\w.\-:/]+", model):
        raise ClientError("Invalid model name")
    folder = str(raw.get("out_dir") or "").strip() or str(tl.DEFAULT_OUT_DIR)
    out_dir = Path(os.path.expandvars(os.path.expanduser(folder)))
    if not out_dir.is_absolute():
        raise ClientError("Enter a full folder path for the translated files, e.g. C:\\Users\\you\\Documents\\Translated")
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ClientError(f"Cannot use the output folder: {exc}") from exc
    base = str(raw.get("base_name") or "").strip()
    return {
        "mode": mode,
        "url": config["ollama_url"],
        "model": model,
        "lang": raw.get("lang") if raw.get("lang") in tl.LANGUAGES else "en",
        "genre": raw.get("genre") if raw.get("genre") in tl.ALL_GENRES else "general",
        "context": str(raw.get("context") or "")[:2000],
        "glossary": str(raw.get("glossary") or "")[:5000],
        "position": raw.get("position") if raw.get("position") in tl.POSITIONS else "right",
        "numbered": bool(raw.get("numbered", True)),
        "align": "left" if raw.get("align") == "left" else "justify",
        "include_original": bool(raw.get("include_original")),
        "skip_sfx": bool(raw.get("skip_sfx", True)),
        "match_style": bool(raw.get("match_style", True)),
        "out_dir": str(out_dir),
        "base_name": re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", base).strip(" .")[:80],
    }


def get_analyzer(opts):
    key = tuple(sorted((k, v) for k, v in opts.items() if k != "dpi"))
    if ENGINE["analyzer"] is not None and ENGINE["key"] == key:
        return ENGINE["analyzer"]

    import torch
    from yomitoku import DocumentAnalyzer

    ENGINE["analyzer"] = None
    if torch.cuda.is_available():
        torch.cuda.empty_cache()
    device = "cuda" if torch.cuda.is_available() else "cpu"

    configs = {
        "preprocess": {"dewarper": {"model_name": "pagenet_v2", "path_cfg": None}},
        "ocr": {"text_detector": {}, "text_recognizer": {}},
        "layout_analyzer": {"layout_parser": {}, "table_structure_recognizer": {}},
    }
    if opts["lite"]:
        configs["ocr"]["text_recognizer"]["model_name"] = "parseq-tiny-dynw-v5"
        configs["ocr"]["text_recognizer"]["source_downscale"] = True
        if device == "cpu":
            configs["ocr"]["text_detector"]["infer_onnx"] = True
            configs["ocr"]["text_recognizer"]["num_parallel_batches"] = 4
    else:
        configs["ocr"]["text_recognizer"]["model_name"] = "parseq-middle-dynw-v5"
        configs["ocr"]["text_detector"]["model_name"] = "dbnetv2_1"

    ENGINE["analyzer"] = DocumentAnalyzer(
        configs=configs,
        visualize=False,
        device=device,
        ignore_meta=opts["ignore_meta"],
        reading_order=opts["reading_order"],
        ignore_ruby=opts["ignore_ruby"],
        ruby_threshold=1.0,
        enable_dewarp=opts["dewarp"],
        dewarp_coordinate="dewarped",
    )
    ENGINE["key"] = key
    ENGINE["device"] = torch.cuda.get_device_name(0) if device == "cuda" else "CPU"
    return ENGINE["analyzer"]


def analyze(fid, index, opts, tr=None, reuse=False):
    with LOCK:
        item, page = get_file_page(fid, index)
        if page["status"] != "queued":
            return
        page.update(status="running", error=None)
        RUN["label"] = f"{item['name']} · page {index + 1}"

    if not reuse:
        run_ocr(item, page, index, opts)
    if tr and page["status"] == "running":
        with LOCK:
            page["status"] = "translating"
        translate_page(item, page, index, tr)
    with LOCK:
        if page["status"] in {"running", "translating"}:
            page["status"] = "done"


def translate_page(item, page, index, tr):
    started = time.perf_counter()
    try:
        for k, output in enumerate(page["outputs"]):
            result = output["result"]
            segments = tl.segments_from_result(result)
            if tr.get("match_style", True):
                st.apply_styles(read_image(output["png"]), result, segments)

            def progress(n, total, k=k):
                part = f" (part {n + 1}/{total})" if total > 1 else ""
                with LOCK:
                    RUN["label"] = f"Translating {item['name']} · page {index + 1}{part}"

            tl.translate_segments(segments, tr, progress, words_of=lambda seg: st.words_in(result, seg["box"]))
            output["translation"] = segments
            output["translation_settings"] = {"lang": tr["lang"], "genre": tr["genre"], "model": tr["model"]}
        with LOCK:
            page["translate_seconds"] = round(time.perf_counter() - started, 2)
    except Exception as exc:
        if not isinstance(exc, tl.TranslationError):
            traceback.print_exc()
        with LOCK:
            page["translate_error"] = str(exc) or type(exc).__name__


def run_ocr(item, page, index, opts):
    from yomitoku.export import convert_markdown

    started = time.perf_counter()
    try:
        analyzer = get_analyzer(opts)
        with LOCK:
            RUN["label"] = f"Analyzing {item['name']} · page {index + 1}"
        img = page_array(item, index, opts["dpi"])
        analyzed = analyzer.analyze_pages(img)

        outputs = []
        for k, (result, _, _) in enumerate(analyzed):
            tag = f"p{index + 1}" if len(analyzed) == 1 else f"p{index + 1}_{k + 1}"
            processed = analyzer.processed_imgs[k]
            png = item["folder"] / f"result_{index}_{k}.png"
            jpg = item["folder"] / f"result_{index}_{k}.jpg"
            write_image(png, processed)
            write_image(jpg, processed, quality=(cv2.IMWRITE_JPEG_QUALITY, 90))
            markdown, _ = convert_markdown(
                result,
                str(item["folder"] / f"{tag}.md"),
                ignore_line_break=False,
                img=processed,
                export_figure=False,
                export_figure_letter=False,
                figure_width=200,
                figure_dir="figures",
            )
            outputs.append(
                {
                    "tag": tag,
                    "result": result,
                    "png": png,
                    "jpg": jpg,
                    "width": int(processed.shape[1]),
                    "height": int(processed.shape[0]),
                    "markdown": markdown,
                }
            )
        with LOCK:
            page.update(outputs=outputs, seconds=round(time.perf_counter() - started, 2),
                        ocr_key=json.dumps(opts, sort_keys=True))
    except Exception as exc:
        traceback.print_exc()
        with LOCK:
            page.update(status="error", error=str(exc) or type(exc).__name__)


def worker():
    while True:
        fid, index, opts, tr, reuse = JOBS.get()
        try:
            if fid in FILES:
                analyze(fid, index, opts, tr, reuse)
        except ClientError:
            pass
        except Exception:
            traceback.print_exc()
        finally:
            try:
                save_if_finished(fid)
            except Exception:
                traceback.print_exc()
            with LOCK:
                RUN["done"] += 1
                if JOBS.empty():
                    RUN.update(active=False, label="Idle")
            JOBS.task_done()


def check_translator(tr):
    if not tl.ensure_ollama(tr["url"]):
        raise ClientError("The translation engine (Ollama) is not running or not installed. "
                          "Run setup_translation.py once, or install Ollama from ollama.com.")
    if not tl.has_model(tr["url"], tr["model"]):
        raise ClientError(f"The translation model {tr['model']} is not downloaded yet. "
                          "Open Settings and click Download model.")


def start_run(body):
    opts = clean_options(body.get("options"))
    tr = clean_translation(body.get("translation"))
    if tr:
        check_translator(tr)
        tr["dpi"] = opts["dpi"]
    ocr_key = json.dumps(opts, sort_keys=True)
    added = 0
    with LOCK:
        if not RUN["active"]:
            RUN.update(done=0, total=0)
        for entry in body.get("pages", []):
            try:
                fid, index = entry[0], int(entry[1])
                item, page = get_file_page(fid, index)
            except (ClientError, IndexError, TypeError, ValueError):
                continue
            if page["status"] in BUSY:
                continue
            # A page that was already read with the same settings is only translated again.
            reuse = bool(tr and page["status"] == "done" and page["outputs"] and page.get("ocr_key") == ocr_key)
            if reuse:
                page.update(status="queued", error=None, translate_error=None)
            else:
                page.update(status="queued", error=None, outputs=[], seconds=None, translate_error=None)
            if tr:
                if item.get("save") is not tr:
                    item.update(save=tr, save_pages=set())
                item["save_pages"].add(index)
            JOBS.put((fid, index, opts, tr, reuse))
            added += 1
        if added:
            RUN["total"] += added
            RUN.update(active=True, label="Starting…")
    return {"queued": added}


def save_if_finished(fid):
    """Writes the translated file once every queued page of it is finished."""
    with LOCK:
        item = FILES.get(fid)
        if not item or not item.get("save"):
            return
        if any(p["status"] in BUSY for p in item["pages"]):
            return
        tr = item.pop("save")
        indices = sorted(item.pop("save_pages", ()))
        pages = [(i, list(item["pages"][i]["outputs"])) for i in indices if item["pages"][i]["status"] == "done"]
    try:
        path = save_translation(item, tr, pages)
        entry = {"name": path.name, "path": str(path), "folder": str(path.parent), "error": None}
    except Exception as exc:
        if not isinstance(exc, ClientError):
            traceback.print_exc()
        entry = {"name": item["name"], "path": None, "folder": tr["out_dir"], "error": str(exc)}
    with LOCK:
        entry["id"] = len(SAVED) + 1
        SAVED.append(entry)


def save_translation(item, tr, pages):
    parts = []
    for index, outputs in pages:
        for k, o in enumerate(outputs):
            if o.get("translation") is not None:
                label = f"Page {index + 1}" + (f", part {k + 1}" if len(outputs) > 1 else "")
                parts.append((label, o))
    if not parts:
        raise ClientError(f"{item['name']}: nothing was translated, so no file was saved.")

    folder = Path(tr["out_dir"])
    stem = safe_stem(item["name"])
    if tr["mode"] == "translate":
        path = tl.next_name(folder, tr["base_name"], stem, "md")
        text = tl.translation_markdown(item["name"], [(label, o["translation"]) for label, o in parts],
                                       tr, tr["include_original"])
        path.write_text(text, encoding="utf-8")
        return path

    return write_with_panel(item, tr, pages, folder, tr["base_name"])


def write_with_panel(item, settings, pages, folder, base_name):
    """The original file in its own format with the translation panel added to translated pages."""
    jobs = {index: outputs for index, outputs in pages}
    stem = safe_stem(item["name"])
    if item["kind"] == "pdf":
        path = tl.next_name(folder, base_name, stem, "pdf")
        return compose.save_pdf(item["path"], jobs, settings, path, PDF_LOCK)
    ext = Path(item["original"]).suffix[1:].lower()
    path = tl.next_name(folder, base_name, stem, ext)
    return compose.save_image(item["original"], ext, jobs, settings, path)


def cancel_run():
    with LOCK:
        removed = 0
        for item in FILES.values():  # stopped runs do not write half-finished files
            item.pop("save", None)
            item.pop("save_pages", None)
        while True:
            try:
                fid, index, *_ = JOBS.get_nowait()
            except queue.Empty:
                break
            JOBS.task_done()
            removed += 1
            if fid in FILES:
                page = FILES[fid]["pages"][index]
                page["status"] = "done" if page["outputs"] else "ready"
        RUN["total"] = max(RUN["done"], RUN["total"] - removed)
        if not any(p["status"] in {"running", "translating"} for f in FILES.values() for p in f["pages"]):
            RUN.update(active=False, label="Idle")
    return {"cancelled": removed}


def remove_file(fid):
    with LOCK:
        item = FILES.get(fid)
        if item is None:
            return
        if any(p["status"] in {"running", "translating"} for p in item["pages"]):
            raise ClientError("This file is being analyzed. Stop or wait, then remove it.")
        del FILES[fid]
    shutil.rmtree(item["folder"], ignore_errors=True)


# ---------------------------------------------------------------- export


def export_documents(body):
    from yomitoku.cli.main import merge_all_pages, save_merged_file
    from yomitoku.export import convert_csv, convert_html, convert_json, convert_markdown

    fmt = body.get("format")
    if fmt not in EXPORT_FORMATS:
        raise ClientError("Unknown export format")
    if fmt == "translated":
        return export_translated(body)
    wanted = body.get("files")
    no_breaks = bool(body.get("ignore_line_break"))
    figures = bool(body.get("figures")) and fmt != "pdf"
    letters = bool(body.get("figure_letter"))
    encoding = "utf-8-sig" if fmt == "csv" else "utf-8"

    with LOCK:
        items = [f for f in FILES.values() if wanted is None or f["id"] in wanted]
        snapshot = [(f["name"], [o for p in f["pages"] for o in p["outputs"]]) for f in items]

    out_dir = Path(tempfile.mkdtemp(dir=DATA_DIR, prefix="export_"))
    try:
        produced, used = [], set()
        for name, outputs in snapshot:
            if not outputs:
                continue
            stem = base = safe_stem(name)
            n = 2
            while stem.lower() in used:
                stem, n = f"{base}_{n}", n + 1
            used.add(stem.lower())

            rows, imgs = [], []
            for o in outputs:
                img = read_image(o["png"])
                imgs.append(img)
                page_path = str(out_dir / f"{stem}_{o['tag']}.{fmt}")
                common = {"ignore_line_break": no_breaks, "img": img, "export_figure": figures, "figure_dir": "figures"}
                if fmt == "json":
                    data = convert_json(o["result"], page_path, no_breaks, img, figures, "figures").model_dump()
                elif fmt == "csv":
                    data = convert_csv(o["result"], page_path, no_breaks, img, figures, letters, "figures")
                elif fmt == "html":
                    data, _ = convert_html(o["result"], page_path, export_figure_letter=letters, figure_width=200, **common)
                elif fmt == "md":
                    data, _ = convert_markdown(o["result"], page_path, export_figure_letter=letters, figure_width=200, **common)
                else:
                    data = o["result"]
                rows.append({"format": fmt, "data": data, "tag": o["tag"]})

            args = SimpleNamespace(format=fmt, encoding=encoding, font_path=None, pdf_quality="high")
            target = out_dir / f"{stem}.{fmt}"
            save_merged_file(str(target), args, merge_all_pages(rows), imgs)
            produced.append(target)

        if not produced:
            raise ClientError("There are no finished results to export yet.")

        extras = [p for p in out_dir.rglob("*") if p.is_file() and p not in produced]
        if len(produced) == 1 and not extras:
            return produced[0].name, produced[0].read_bytes()

        archive = DATA_DIR / f"{uuid.uuid4().hex}.zip"
        try:
            with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
                for path in sorted(p for p in out_dir.rglob("*") if p.is_file()):
                    zf.write(path, path.relative_to(out_dir).as_posix())
            label = f"{produced[0].stem}_{fmt}.zip" if len(produced) == 1 else f"japanese_ocr_{fmt}.zip"
            return label, archive.read_bytes()
        finally:
            archive.unlink(missing_ok=True)
    finally:
        shutil.rmtree(out_dir, ignore_errors=True)


def export_translated(body):
    """Original files with the translation panel, built from the translations already made."""
    wanted = body.get("files")
    position = body.get("position") if body.get("position") in tl.POSITIONS else "right"
    with LOCK:
        snapshot = []
        for f in FILES.values():
            if wanted is not None and f["id"] not in wanted:
                continue
            pages = [(p["index"], list(p["outputs"])) for p in f["pages"]
                     if any(o.get("translation") is not None for o in p["outputs"])]
            if pages:
                snapshot.append((f, pages))
    if not snapshot:
        raise ClientError("Nothing is translated yet. Choose a translation task and press Start.")

    out_dir = Path(tempfile.mkdtemp(dir=DATA_DIR, prefix="export_"))
    try:
        produced = []
        for item, pages in snapshot:
            used = next(o["translation_settings"] for _, outs in pages for o in outs if o.get("translation_settings"))
            settings = {"position": position, "numbered": bool(body.get("numbered", True)),
                        "align": "left" if body.get("align") == "left" else "justify",
                        "lang": used["lang"], "genre": used["genre"]}
            produced.append(write_with_panel(item, settings, pages, out_dir, ""))
        if len(produced) == 1:
            return produced[0].name, produced[0].read_bytes()
        archive = DATA_DIR / f"{uuid.uuid4().hex}.zip"
        try:
            with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
                for path in produced:
                    zf.write(path, path.name)
            return "translated_files.zip", archive.read_bytes()
        finally:
            archive.unlink(missing_ok=True)
    finally:
        shutil.rmtree(out_dir, ignore_errors=True)


# ---------------------------------------------------------------- translation setup


def translation_info(extras=False):
    config = tl.load_config()
    if "gpu" not in GPU:
        GPU["gpu"] = tl.detect_gpu()
    gpu = GPU["gpu"]
    version = tl.ollama_running(config["ollama_url"])
    return {
        "model": config["model"],
        "tier": config.get("tier"),
        "gpu": gpu,
        "recommended": tl.recommend_tier(gpu),
        "tiers": tl.TIERS,
        "ollama": {"installed": bool(tl.find_ollama()), "running": bool(version), "version": version},
        "installed_models": tl.installed_models(config["ollama_url"]) if version else [],
        "languages": tl.LANGUAGES,
        "genres": {k: v[0] for k, v in (tl.ALL_GENRES if extras else tl.GENRES).items()},
        "default_out_dir": str(tl.DEFAULT_OUT_DIR),
    }


def start_pull(model):
    if not re.fullmatch(r"[\w.\-:/]+", model):
        raise ClientError("Invalid model name")
    url = tl.load_config()["ollama_url"]
    with LOCK:
        if MODEL_PULL["model"]:
            raise ClientError(f"Already downloading {MODEL_PULL['model']}.")
        MODEL_PULL.update(model=model, status="Starting…", fraction=None, error=None)

    def run():
        def progress(status, fraction):
            with LOCK:
                MODEL_PULL.update(status=status, fraction=fraction)

        error = None
        try:
            if not tl.ensure_ollama(url):
                raise tl.TranslationError("Ollama is not installed. Install it from ollama.com, then try again.")
            tl.pull_model(url, model, progress)
        except Exception as exc:
            error = str(exc)
        with LOCK:
            MODEL_PULL.update(model=None, status="Failed" if error else f"{model} is ready",
                              fraction=None, error=error)

    threading.Thread(target=run, daemon=True).start()
    return {"started": model}


def open_folder(path):
    folder = Path(str(path or tl.DEFAULT_OUT_DIR))
    if not folder.is_absolute():
        raise ClientError("Not a folder")
    folder.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(folder)  # noqa: S606 - opens the folder in Explorer
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(folder)])
    return {"ok": True}


# ---------------------------------------------------------------- http


class Handler(BaseHTTPRequestHandler):
    server_version = "JapaneseOcrTranslator"
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def allowed(self):
        """Blocks other websites from reaching this local server through the browser."""
        port = self.server.server_address[1]
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if self.headers.get("Host") not in hosts:
            return False
        origin = self.headers.get("Origin")
        return origin is None or origin in {f"http://{h}" for h in hosts}

    def send_bytes(self, data, ctype, status=200, headers=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, value, status=200):
        self.send_bytes(json.dumps(value, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", status)

    def send_path(self, path):
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype.endswith("javascript"):
            ctype += "; charset=utf-8"
        self.send_bytes(path.read_bytes(), ctype)

    def body_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > 10 * 1024**2:
            raise ClientError("Request too large")
        try:
            value = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError as exc:
            raise ClientError("Invalid request") from exc
        if not isinstance(value, dict):
            raise ClientError("Invalid request")
        return value

    def dispatch(self, method):
        if not self.allowed():
            self.close_connection = True
            return self.send_json({"error": "Forbidden"}, 403)
        url = urlparse(self.path)
        try:
            getattr(self, f"route_{method}")(url.path, parse_qs(url.query))
        except ClientError as exc:
            self.close_connection = True
            self.send_json({"error": str(exc)}, 400)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception as exc:
            traceback.print_exc()
            self.close_connection = True
            self.send_json({"error": str(exc)}, 500)

    def do_GET(self):
        self.dispatch("get")

    def do_POST(self):
        self.dispatch("post")

    def do_DELETE(self):
        self.dispatch("delete")

    def route_get(self, path, query):
        if path == "/":
            return self.send_path(STATIC_DIR / "landing.html")
        if path == "/app":
            return self.send_path(STATIC_DIR / "index.html")
        if path.startswith("/static/"):
            target = (STATIC_DIR / unquote(path[8:])).resolve()
            if not target.is_relative_to(STATIC_DIR) or not target.is_file():
                return self.send_json({"error": "Not found"}, 404)
            return self.send_path(target)
        if path == "/api/state":
            return self.send_json(public_state())
        if path == "/api/translation":
            return self.send_json(translation_info("extras" in query))

        match = re.fullmatch(r"/api/page/([0-9a-f]{12})/(\d+)/(preview|thumb|image|result)", path)
        if not match:
            return self.send_json({"error": "Not found"}, 404)
        fid, index, what = match.group(1), int(match.group(2)), match.group(3)
        with LOCK:
            item, page = get_file_page(fid, index)
            outputs = list(page["outputs"])
        if what in {"preview", "thumb"}:
            return self.send_path(preview_path(item, index, what == "thumb"))

        k = int(query.get("k", ["0"])[0])
        if not 0 <= k < len(outputs):
            raise ClientError("No result for this page")
        output = outputs[k]
        if what == "image":
            return self.send_path(output["jpg"])
        result = output["result"].model_dump()
        self.send_json(
            {
                "tag": output["tag"],
                "width": output["width"],
                "height": output["height"],
                "count": len(outputs),
                "markdown": output["markdown"],
                "result": result,
                "translation": output.get("translation"),
                "translation_settings": output.get("translation_settings"),
                "translate_error": page.get("translate_error"),
            }
        )

    def route_post(self, path, query):
        if path == "/api/files":
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > MAX_UPLOAD_BYTES:
                raise ClientError("The file is empty or larger than 2 GB.")
            name = query.get("name", [""])[0]
            if Path(name).suffix[1:].lower() not in INPUT_EXTS:
                raise ClientError(f"Unsupported file type: {name or 'unknown'}")
            source = DATA_DIR / f"upload_{uuid.uuid4().hex}"
            remaining = length
            with source.open("wb") as handle:
                while remaining:
                    chunk = self.rfile.read(min(1024 * 1024, remaining))
                    if not chunk:
                        source.unlink(missing_ok=True)
                        raise ClientError("Upload was interrupted.")
                    handle.write(chunk)
                    remaining -= len(chunk)
            return self.send_json({"id": add_file(name, source)})
        if path == "/api/run":
            return self.send_json(start_run(self.body_json()))
        if path == "/api/cancel":
            self.body_json()
            return self.send_json(cancel_run())
        if path == "/api/translation/model":
            model = str(self.body_json().get("model") or "")
            if not re.fullmatch(r"[\w.\-:/]+", model):
                raise ClientError("Invalid model name")
            tier = next((t["id"] for t in tl.TIERS if t["model"] == model), "custom")
            tl.save_config(model=model, tier=tier)
            return self.send_json(translation_info())
        if path == "/api/translation/pull":
            return self.send_json(start_pull(str(self.body_json().get("model") or "")))
        if path == "/api/open-folder":
            return self.send_json(open_folder(self.body_json().get("path")))
        if path == "/api/export":
            name, data = export_documents(self.body_json())
            ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
            disposition = f"attachment; filename*=UTF-8''{quote(name)}"
            return self.send_bytes(data, ctype, headers={"Content-Disposition": disposition, "X-Filename": quote(name)})
        self.send_json({"error": "Not found"}, 404)

    def route_delete(self, path, _query):
        match = re.fullmatch(r"/api/files/([0-9a-f]{12})", path)
        if not match:
            return self.send_json({"error": "Not found"}, 404)
        remove_file(match.group(1))
        self.send_json({"ok": True})


def main():
    parser = argparse.ArgumentParser(description="Japanese OCR Translator")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()

    mimetypes.add_type("text/javascript", ".js")
    mimetypes.add_type("image/webp", ".webp")

    server = None
    for port in range(args.port, args.port + 20):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    if server is None:
        raise SystemExit("No free local port found.")

    threading.Thread(target=worker, daemon=True).start()
    # Start the local translation engine early so the first translation does not wait for it.
    threading.Thread(target=tl.ensure_ollama, args=(tl.load_config()["ollama_url"],), daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"Japanese OCR Translator is running at {url}\nClose this window to stop it.", flush=True)
    if not args.no_browser:
        threading.Timer(0.5, webbrowser.open, [url]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        shutil.rmtree(DATA_DIR, ignore_errors=True)


if __name__ == "__main__":
    main()
