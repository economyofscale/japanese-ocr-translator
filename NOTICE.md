# Credits and licenses

Japanese OCR Translator is an unofficial, independent project. It is not made, endorsed or supported by
the author of YomiToku or by MLism Inc.

## This repository

The code in this repository is licensed under
[CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/): non-commercial use only, with
attribution, and changes shared under the same license. The full text is in [LICENSE](LICENSE).

The sunrise picture on the title screen was made with ChatGPT for this project.

## YomiToku

Text recognition and layout analysis are done by
[YomiToku](https://github.com/kotaro-kinoshita/yomitoku), © 2024 Kotaro Kinoshita, licensed under
CC BY-NC-SA 4.0. The same license covers its model weights.

This repository contains no YomiToku code or weights. The installer downloads the unmodified package from
PyPI, and YomiToku downloads its weights from Hugging Face on first use.

YomiToku's author explains what counts as commercial use in the
[usage guideline](https://github.com/kotaro-kinoshita/yomitoku/blob/main/docs/commercial_use_guideline.en.md).
Commercial licenses for YomiToku are available from <https://www.mlism.com/>.

## Other software

These are downloaded separately during installation and keep their own licenses. None of them is included here.

- [Ollama](https://github.com/ollama/ollama), which runs the translation model
- [Qwen3](https://github.com/QwenLM/Qwen3), the suggested translation models
- [PyTorch](https://github.com/pytorch/pytorch), [OpenCV](https://github.com/opencv/opencv-python),
  [NumPy](https://github.com/numpy/numpy), [Pillow](https://github.com/python-pillow/Pillow),
  [pypdfium2](https://github.com/pypdfium2-team/pypdfium2) and [ReportLab](https://www.reportlab.com/opensource/)
