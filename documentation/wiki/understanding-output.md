# understanding output

what seekr's results look like and how to read them.

<p align="center">
  <img src="../img/job-done-output.png" alt="seekr output showing summary, missing tracks, and file paths" width="500"/>
</p>

## console summary

every run prints a summary table:

```
Summary:
┌────────────────────┬───────┐
│ status             │ count │
├────────────────────┼───────┤
│ match in rb        │    12 │
│ match on fs        │     5 │
│ no match           │     3 │
└────────────────────┴───────┘
```

- **match in rb** (green) — found in your rekordbox library
- **match on fs** (yellow) — found in your music folder but not rekordbox
- **no match** (red) — not found anywhere

if there are missing tracks, they're listed below the table:

```
no match
--------
artist - title
artist - title
--------
```

## verbose mode

`--verbose` adds a detailed table and per-track breakdown:

```
┌──────────┬──────────────┬──────────┬──────────┐
│ artist   │ title        │ rb_count │ fs_count │
├──────────┼──────────────┼──────────┼──────────┤
│ artist a │ track one    │        1 │        2 │
│ artist b │ track two    │        0 │        0 │
└──────────┴──────────────┴──────────┴──────────┘
```

followed by match details for each track:

```
[artist a - track one] Rekordbox matches (1):
  - artist a - track one (score 95)
[artist a - track one] Filesystem matches (2):
  - track_one.mp3 (score 91) at /music/artist a/track_one.mp3
  - track one (remix).flac (score 82) at /music/artist a/track one (remix).flac
```

use verbose when you want to understand why a track matched or didn't. see [matching explained](matching-explained.md) for how to interpret scores.

## json report

`--report` saves a full report as `YYYYMMDD_HHMMSS_report.json`.

structure:

```json
[
  {
    "artist": "artist name",
    "title": "track name",
    "rb_count": 1,
    "fs_count": 2,
    "rb_items": [
      {"score": 95, "item": "artist - title"}
    ],
    "fs_items": [
      {
        "score": 91,
        "item": "filename.mp3",
        "path": "/full/path/to/file.mp3",
        "match_source": "id3",
        "id3_title": "Track Name",
        "id3_artist": "Artist Name",
        "id3_album": "Album Name",
        "id3_year": "2023",
        "id3_genre": "House"
      }
    ]
  }
]
```

`match_source` is either `id3` (matched via ID3 tags) or `filename` (matched via file/folder name).

## download list

`--dllist` saves a CSV as `YYYYMMDD_HHMMSS_download-list.csv`. only includes tracks with zero matches.

```csv
fetched,artist,title
False,artist b,track two
False,artist c,track three
```

the `fetched` column starts as `False` — use it as a manual checkbox while acquiring missing tracks.

## playlist xml

`--playlist` saves a rekordbox-importable XML as `YYYYMMDD_HHMMSS_playlist.xml`.

the XML contains a COLLECTION of matched tracks and a PLAYLIST referencing them. each track's Location is a `file://` URI pointing to the local file.

if some tracks are cloud-synced (stored in Dropbox via rekordbox cloud), seekr resolves them to their local Dropbox path automatically. tracks without any local path are skipped — the console shows how many.

see [rekordbox import](rekordbox-import.md) for how to get this into rekordbox.

## where files go

all generated files are saved in the `OUTPUT/` folder next to `seekr.py` — this folder is in your seekr install directory (`~/seekr` default). filenames are timestamped so multiple runs don't overwrite each other.
