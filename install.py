"""Installs the app into .venv next to this file, then sets up the local translation model.

    python install.py                    # everything
    python install.py --no-translation   # text recognition only
"""

import argparse
import shutil
import subprocess
import sys
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV = ROOT / ".venv"
# On Windows, PyPI only has the CPU build of PyTorch. NVIDIA cards need this index.
CUDA_INDEX = "https://download.pytorch.org/whl/cu128"


def main():
    parser = argparse.ArgumentParser(description="Install Japanese OCR Translator")
    parser.add_argument("--no-translation", action="store_true", help="skip Ollama and the translation model")
    args = parser.parse_args()
    if not (3, 10) <= sys.version_info[:2] <= (3, 13):
        sys.exit(f"Python 3.10 to 3.13 is needed, but this is {sys.version.split()[0]}.\n"
                 "Install Python 3.13 from https://www.python.org/downloads/ next to it, then run the installer again.")

    python = VENV / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    if not python.exists():
        print("Creating the Python environment...", flush=True)
        venv.create(VENV, with_pip=True)

    def pip(*what):
        subprocess.run([str(python), "-m", "pip", "install", *what], check=True)

    if sys.platform == "win32" and shutil.which("nvidia-smi"):
        print("NVIDIA graphics card found, installing PyTorch with CUDA...", flush=True)
        pip("torch", "torchvision", "--index-url", CUDA_INDEX)
    pip("-r", str(ROOT / "requirements.txt"))

    if not args.no_translation:
        subprocess.run([str(python), str(ROOT / "app" / "setup_translation.py")], check=True)
    print("\nDone. Start the app with " + ("start.bat" if sys.platform == "win32" else "./start.sh"))


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        sys.exit(f"\nInstallation stopped: a step failed with code {exc.returncode}. See the messages above.")
