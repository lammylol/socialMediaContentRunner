# Video indexer

Fully local clip indexer for your video clips. Full setup and run docs: [repo README](../README.md).

```bash
bash setup.sh
python3 index_videos.py "/path/to/clips" --dry-run
python3 index_videos.py "/path/to/clips" --limit 5
bash install_nightly.sh "/path/to/clips"
python3 index_videos.py --status
```

Outputs: `~/Documents/SocialMedia/video-index/` (gitignored). Agent conventions: [AGENTS.md](../AGENTS.md) → [my-ai](https://github.com/lammylol/my-ai).
