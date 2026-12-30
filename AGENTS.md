# Agent instructions — socialMediaContentRunner

Local tooling for indexing video content. This repo holds free, on-device helpers that turn clips into searchable metadata (transcripts, frame notes, summaries) so a stronger LLM can pick clips for reels and long videos.

## Optional reference workspace: my-ai

Agent and research work may optionally refer to the loop conventions in **[my-ai](https://github.com/lammylol/my-ai)**. Do not modify that repo from here; read it and apply its rules.

| Topic | Link |
| --- | --- |
| Canonical agent instructions | [AGENTS.md](https://github.com/lammylol/my-ai/blob/main/AGENTS.md) |
| Work loop (size task → checks → review → commit) | [work-loop.md](https://github.com/lammylol/my-ai/blob/main/.ai/workflows/work-loop.md) |
| Five-part loop prompt (goal, scope, evals, budget, commit) | [loop-prompt.md](https://github.com/lammylol/my-ai/blob/main/scripts/loop/prompts/loop-prompt.md) |
| Loop engineering (iteration limits, stop retries, verification) | [loop-engineering.md](https://github.com/lammylol/my-ai/blob/main/docs/loop-engineering.md) |
| Review before finishing | [review-before-finishing.md](https://github.com/lammylol/my-ai/blob/main/.ai/workflows/review-before-finishing.md) |
| Internal tool pattern | [internal-tool.md](https://github.com/lammylol/my-ai/blob/main/.ai/workflows/internal-tool.md) |

**Practical mapping for this repo**

1. **State tracking** — Prefer durable files over chat. The indexer uses `processed.sqlite` plus `video_index.md` / `video_index.jsonl` under `the configured output directory (default ~/Movies/video-index/)` (gitignored).
2. **Iteration / loop budget** — Smoke with `--dry-run`, then `--limit 5` before a full run. Cap fix-up retries (my-ai Stop hook: 2).
3. **Verification** — Confirm syntax (`python3 -m py_compile video-indexer/index_videos.py`), dry-run counts, and that new entries appear in the index before claiming success.
4. **Output format** — Keep human-readable Markdown and machine-readable JSONL; don't invent clip content that the notes/transcript don't support.
5. **Stop rules** — Secrets and personal video data stay out of git. Don't force-push. Don't commit `video-index/`, `*.sqlite`, `venv/`, `config.local.json`, or frames. Report failures instead of looping forever.

## Layout

```text
video-indexer/     local clip indexer + Resolve timeline export
tools/             cutout + final-export subtitle helpers (external RVM / mlx-whisper)
plans/             example edit plans (personal plans: *.local.yaml, gitignored)
AGENTS.md          this file
README.md          setup and run instructions
THIRD_PARTY_NOTICES.md  external tools and licenses (nothing vendored)
```

## Safety

- Never commit transcripts, frame dumps, SQLite logs, clip files, `config.local.json`, personal edit plans (`plans/*.local.yaml`), or generated FCPXML/SRT timelines.
- This project must remain reusable for anyone who clones it. Keep personal settings in gitignored local configuration, and keep private notes outside this repository.
- Run `python3 scripts/privacy_check.py` before committing or pushing. Do not bypass the privacy hooks.
- Placeholders stay placeholders until filled in locally.
