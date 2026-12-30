# Third-party notices

This repository ships only its own helper scripts and documentation. It does **not** vendor, bundle, or redistribute third-party source trees, binaries, or model weights. Users install each dependency themselves and use it under that project's own terms. Invocations here are out-of-process (shell / CLI / HTTP to a local server).

This repository currently has **no `LICENSE` file**. That is intentional until the owner chooses one; absence of a license is not a grant of rights to third-party components listed below.

| Component | Used for | License / terms (verified) | How this repo uses it |
| --- | --- | --- | --- |
| [RobustVideoMatting](https://github.com/PeterL1n/RobustVideoMatting) (code + `rvm_mobilenetv3.pth` release assets) | Person cutout / matting | **GPL-3.0** ([repo license](https://github.com/PeterL1n/RobustVideoMatting/blob/master/LICENSE); GitHub `gpl-3.0`; weights published on the same project's releases with no separate license statement) | Cloned/downloaded only at setup into `RVM_DIR` (default `~/RobustVideoMatting`) by `tools/setup_rvm.sh`. `tools/cutout.sh` runs that install's `inference.py` as an external program. **Not copied into this repository.** |
| [FFmpeg](https://ffmpeg.org/) (`ffmpeg` / `ffprobe`) | Resize, probe, ProRes mux | **LGPL 2.1+** by default; builds with optional GPL components are **GPL v2+** ([FFmpeg legal](https://ffmpeg.org/legal.html)) | System binary only (`brew install ffmpeg`, etc.). Scripts call the executables; nothing is bundled. |
| [mlx-whisper](https://pypi.org/project/mlx-whisper/) | Final-cut subtitles | **MIT** (PyPI; package from [mlx-examples](https://github.com/ml-explore/mlx-examples/blob/main/LICENSE)) | User installs into a venv (e.g. `~/whisper-env` or the indexer venv). `tools/subtitle_final.sh` invokes the `mlx_whisper` CLI. |
| [OpenAI Whisper](https://github.com/openai/whisper) (upstream models) | Model weights pulled by mlx-whisper | **MIT** (code and weights per upstream README/LICENSE) | Downloaded by the user's mlx-whisper install / Hugging Face Hub — not stored in this repo. |
| [Ollama](https://github.com/ollama/ollama) | Local LLM/VLM server | **MIT** | User installs the app/CLI. Indexer and optional `--ko` translation call the local HTTP API. |
| [Gemma](https://ai.google.dev/gemma/terms) models (e.g. `gemma3:4b` via Ollama) | Vision notes / optional translation | **Gemma Terms of Use** (Gemma 1–3 family; separate Gemma 4 license on Google's site) | Pulled by the user with `ollama pull`. Weights are **not** bundled here. Redistribution and use must follow Google's terms and prohibited-use policy. |

## Practical rules for contributors

- Do not add RVM source, checkpoints, FFmpeg binaries, Whisper/Gemma weights, or other model files to git.
- Prefer documenting install steps and environment/config paths (`RVM_DIR`, `WHISPER_BIN`, `video-indexer/config.local.json`) over copying third-party trees.
- Keep calling external tools as separate processes so GPL/LGPL copyleft and model terms stay with those installs.
