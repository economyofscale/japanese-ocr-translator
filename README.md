![The title screen: おはよう becomes Good morning above a lake at sunrise, with a button to start translating](docs/title-screen.png)

# Japanese OCR Translator

Reads Japanese scans, photos and PDFs and translates them, entirely on your own computer.

> **Non-commercial use only.** This is an unofficial project built on
> [YomiToku](https://github.com/kotaro-kinoshita/yomitoku) by Kotaro Kinoshita. Client work and use that
> makes a business more productive count as commercial. See [License](#license).

![A Japanese library notice on the left, with its text blocks numbered, and the English translation on the right](docs/translation.png)

## What it does

- Reads printed Japanese, horizontal or vertical, including tables, figures and reading order
- Translates into English, German, French or Spanish with a local language model
- Puts the translation beside the original page, in the original file format, with numbered text blocks
- Keeps text colors, bold and italic in the translation
- Adjusts the wording to the kind of text: business, legal, technical, medical, menus, manga and more
- Exports Markdown, HTML, JSON, CSV and searchable PDF

Your documents are not uploaded. The internet is only needed to download the software and the models.

## Screenshots

**The translated file.** The translation is added beside the original page, and the numbers show which text belongs together.

![A Japanese café menu with the English translation in a panel on its right](docs/translated-page.png)

**The recognized Japanese text.** Point at a text block or table cell to find it on the page and see it enlarged.

![The recognized Japanese text and table, with one table cell highlighted on the page and enlarged](docs/japanese-text.png)

**Manga.** Each speech bubble is translated on its own, in reading order. Sound effects can be left out.

![An original manga page about a robot and a cat, with the numbered speech bubbles translated in a panel on the right](docs/manga-page.png)

![The same manga page in the app, with the translation and the parts that were left out](docs/manga-app.png)

The sample documents and the manga page were made for these screenshots. The translations are unedited output of the
small `qwen3:8b` model, with the names set under **Fixed terms** in Settings.

## Install

You need:

- [Python](https://www.python.org/downloads/) 3.10 to 3.13 (3.14 does not work yet; you can install 3.13 next to it)
- Several GB of free disk space, plus 2.5 to 19 GB for the translation model
- Preferably an NVIDIA graphics card. It also runs without one, but slowly.

**Windows:** download this repository and double-click `install.bat`.

**macOS and Linux:**

```sh
python3 install.py
```

The installer creates a private Python environment, installs YomiToku, and picks a translation model that fits
your graphics card. On Windows it also installs [Ollama](https://ollama.com), which runs that model. On macOS and
Linux it tells you how to install Ollama yourself.

To read text without translating, run `install.bat --no-translation` or `python3 install.py --no-translation`.

## Use

1. Start the app with `start.bat`, or `sh start.sh` on macOS and Linux. It opens in your browser.
   Click **Start translating**.
2. Drop files onto the window.
3. Choose a task at the top and press **Start**. The first run downloads the YomiToku models.
4. Translated files are saved to `Documents/Japanese OCR Translations`. You can change the folder in **Settings**.

**Export** saves the results in other formats.

### Choose another translation model

Pick one in **Settings**, or use the command line:

```sh
.venv/Scripts/python app/setup_translation.py --list               # show the suggested models
.venv/Scripts/python app/setup_translation.py --model gemma3:12b   # use any Ollama model
```

On macOS and Linux the path is `.venv/bin/python`.

## Good to know

- Machine translation makes mistakes. Do not rely on it for contracts, medicine or anything safety-related.
- The app has been tested on Windows 11 with an NVIDIA card. macOS and Linux are untested.
- You are responsible for having the right to copy and translate the documents you process.

## License

[CC BY-NC-SA 4.0](LICENSE), the same license as YomiToku. You may use, change and share this project for
non-commercial purposes if you give credit and keep the same license. Credits are in [NOTICE.md](NOTICE.md).

What counts as commercial use of YomiToku is explained in its
[usage guideline](https://github.com/kotaro-kinoshita/yomitoku/blob/main/docs/commercial_use_guideline.en.md).
For commercial use, contact [MLism](https://www.mlism.com/) about a YomiToku license.
