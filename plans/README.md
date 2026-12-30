# Edit plans

A plan describes videos (reels or long cuts) as ordered clip lists. The timeline tool reads a plan plus `video_index.jsonl` and writes DaVinci Resolve-ready FCPXML + SRT files.

## Quick start

1. Copy the example and keep personal plans gitignored:

   ```bash
   cp plans/example.yaml plans/my-project.local.yaml
   ```

2. Edit titles and `filename` values to match your index (basename only).

3. Generate:

   ```bash
   python3 video-indexer/make_timelines.py --plan plans/my-project.local.yaml --all
   ```

See the main [README](../README.md#resolve-timelines) for Resolve import steps, and [Saving and using timelines](../README.md#saving-and-using-timelines) for where files go, segment backfill, trim tips, and Resolve Free import.

**Trim tip:** a `moment` hint keeps just the matching spoken bit (plus handles) — good for reels/shorts. For long cuts, omit `moment` (or set explicit `in`/`out`) so each clip can use more of its length within `target_length`.

## Format (version 1)

| Field | Where | Meaning |
| --- | --- | --- |
| `version` | root | Must be `1` |
| `defaults.handle_sec` | root | Extra seconds before/after a moment match (default `1`) |
| `defaults.aspect` | root | `9:16` or `16:9` |
| `videos[].title` | video | Display name and Resolve project/timeline name |
| `videos[].type` | video | `reel` or `long` |
| `videos[].aspect` | video | `9:16` (vertical) or `16:9` |
| `videos[].target_length` | video | Soft length budget in seconds |
| `videos[].captions.en` / `.ko` | video | Optional full-timeline subtitle text |
| `videos[].clips[].filename` | clip | Basename as in the index |
| `videos[].clips[].in` / `out` | clip | Explicit trim in seconds (optional) |
| `videos[].clips[].moment` | clip | Text to find in transcript segments or frame notes |
| `videos[].clips[].notes` | clip | Editor notes only (not written into FCPXML) |

JSON plans with the same shape are also accepted (`.json`).

## Privacy

Never commit real plans. Use `*.local.yaml` / `*.local.json` (gitignored). The example file uses only fake clip names.
