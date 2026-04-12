# index management

how seekr's file index works and how to maintain it.

## what the index is

when you point seekr at a music directory with `-d`, it builds a SQLite database containing:
- file paths, modification times, and sizes
- ID3 tags (title, artist, album, year, genre)
- pre-computed normalized tokens for fast matching

the index lives in `.seekr-index/` next to `seekr.py` — after installation, this is in your seekr install directory (`~/seekr` default). each music directory gets its own database file (named by hash), so you can index multiple directories independently.

## first run

the first time you use a music directory, seekr scans every audio file and reads its ID3 tags. this is the slow step — a progress bar shows how far along it is.

<p align="center">
  <img src="../img/caching-from-NAS.png" alt="seekr indexing a large music collection" width="600"/>
</p>

supported audio formats: `.mp3`, `.flac`, `.wav`, `.aiff`, `.aif`, `.m4a`, `.aac`, `.ogg`, `.wma`, `.alac`

after the initial scan, subsequent runs are fast.

## incremental updates

on every run, seekr automatically checks for changes by comparing file modification times and sizes against the index. only new, changed, or deleted files are processed.

when changes are detected, the console shows:

```
Index updated: +5 ~2 -1
```

- `+` files added
- `~` files updated (changed since last scan)
- `-` files removed (no longer on disk)

if nothing changed, no update message appears.

## when to rebuild

use [`--rebuild`](configuration.md) to force a full rescan from scratch. useful when:

- you suspect index corruption
- you bulk-edited ID3 tags using a tool that preserves file modification times (so seekr doesn't detect the changes)
- you did a major reorganization of your music folder structure

## checking index status

use [`--index-info`](configuration.md) to see index stats without running a search:

- target directory path
- total file count
- when the index was first built
- when it was last updated

## housekeeping

- the `.seekr-index/` folder is safe to delete at any time — seekr rebuilds it on the next run
- if you change your music directory path (even just the drive letter), seekr treats it as a new directory and creates a separate index
- old indexes for directories you no longer use just sit there harmlessly — delete them if you want to clean up
