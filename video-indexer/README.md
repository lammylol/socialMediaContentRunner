# Video indexer

Fully local clip indexer and Resolve timeline export. Full setup and run instructions: [repository README](../README.md).

Run these commands from this directory:

```bash
bash setup.sh
cp config.example.json config.local.json   # edit locally; this file is gitignored
python3 index_videos.py "/path/to/clips" --dry-run
python3 index_videos.py "/path/to/clips" --limit 5
bash install_nightly.sh "/path/to/clips"
python3 index_videos.py --status
python3 index_videos.py --sync-only
python3 index_videos.py --backfill-segments
python3 index_videos.py --rebuild-md
python3 make_timelines.py --plan ../plans/example.yaml --all
```

The default index folder is `~/Movies/video-index`; timelines default to `~/Movies/video-timelines`. See the privacy instructions in the main README before contributing.
