"""One-time setup of local translation.

Detects the graphics card, picks a translation model that fits its memory, installs
Ollama when it is missing (Windows: winget, macOS/Linux: prints the command), downloads
the model and saves the choice to translation_config.json.

    python setup_translation.py              # automatic choice from the graphics card
    python setup_translation.py --tier small # force a tier: tiny, small, medium, large
    python setup_translation.py --model gemma3:12b  # any Ollama model
    python setup_translation.py --list       # show the tiers and what this PC would get
"""

import argparse
import shutil
import subprocess
import sys

import translate as tl


def install_ollama():
    if sys.platform == "win32" and shutil.which("winget"):
        print("Installing Ollama with winget…")
        subprocess.run(["winget", "install", "--id", "Ollama.Ollama", "-e", "--source", "winget",
                        "--accept-package-agreements", "--accept-source-agreements"], check=False)
        return bool(tl.find_ollama())
    if sys.platform == "darwin":
        print("Install Ollama from https://ollama.com/download/mac (or: brew install ollama), then run this again.")
    elif sys.platform.startswith("linux"):
        print("Install Ollama with:  curl -fsSL https://ollama.com/install.sh | sh  then run this again.")
    else:
        print("Install Ollama from https://ollama.com/download, then run this again.")
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--tier", choices=[t["id"] for t in tl.TIERS])
    group.add_argument("--model")
    parser.add_argument("--list", action="store_true", help="show the tiers and exit")
    parser.add_argument("--no-download", action="store_true", help="only save the choice")
    args = parser.parse_args()
    for stream in (sys.stdout, sys.stderr):  # Windows consoles default to a legacy code page
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    gpu = tl.detect_gpu()
    recommended = tl.recommend_tier(gpu)
    print(f"Graphics card: {gpu['name']} · {gpu['vram_gb']} GB" if gpu else "Graphics card: none found (CPU only)")
    print(f"Recommended:   {recommended['label']} → {recommended['model']}\n")

    if args.list:
        for tier in tl.TIERS:
            mark = "*" if tier is recommended else " "
            print(f" {mark} {tier['id']:<7} {tier['model']:<14} download {tier['download']:<7} {tier['label']}")
        return

    if args.model:
        model, tier_id = args.model, "custom"
    else:
        tier = tl.tier_by_id(args.tier) if args.tier else recommended
        model, tier_id = tier["model"], tier["id"]
    config = tl.save_config(model=model, tier=tier_id)
    print(f"Translation model set to {model} (saved in {tl.CONFIG_PATH.name}).")
    if args.no_download:
        return

    if not tl.find_ollama() and not install_ollama():
        sys.exit(1)
    if not tl.ensure_ollama(config["ollama_url"]):
        sys.exit("Ollama is installed but did not start. Start the Ollama app once, then run this again.")
    if tl.has_model(config["ollama_url"], model):
        print(f"{model} is already downloaded. Ready.")
        return

    print(f"Downloading {model} (this happens once)…")
    last = [""]

    def progress(status, fraction):
        line = f"  {status}" + (f" {fraction * 100:5.1f}%" if fraction is not None else "")
        if line != last[0]:
            print("\r" + line.ljust(70), end="", flush=True)
            last[0] = line

    try:
        tl.pull_model(config["ollama_url"], model, progress)
    except tl.TranslationError as exc:
        sys.exit(f"\nDownload failed: {exc}")
    print(f"\n{model} is ready. Start the app with start.bat (Windows) or start.sh.")


if __name__ == "__main__":
    main()
