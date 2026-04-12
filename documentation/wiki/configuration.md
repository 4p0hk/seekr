# configuration

all settings, config files, and CLI flags.

## configuration file

`seekr-config.json` sits next to `seekr.py` and stores persistent settings. after installation, this is your seekr install directory (`~/seekr` default). it's created automatically when you configure directories in interactive mode, or you can create it manually:

```json
{
  "search_dirs": [
    "Z:\\media\\audio\\music",
    "D:\\dj\\library"
  ]
}
```

### search_dirs

an array of directory paths to scan for music files. supports multiple directories — seekr builds a separate index for each.

when using CLI flags, `-d` overrides config: if you pass `-d`, seekr uses only that directory, ignoring `search_dirs`. without `-d`, seekr falls back to `search_dirs` from the config file.

in interactive mode, `search_dirs` are loaded automatically and shown at launch. you can add new directories during the interactive flow and save them to config.

## interactive mode

run seekr with no arguments to launch interactive mode:

```
python seekr.py
```

interactive mode auto-detects JSON files in the `INPUT/` folder (uses the most recent by date) and loads search directories from `seekr-config.json`. if both are available, seekr shows what it found and lets you proceed immediately or edit settings. otherwise it prompts for each one.

all CLI flags below still work for scripted or advanced use.

## input

| flag | required | description |
|------|----------|-------------|
| `-i FILE` | CLI only | JSON playlist file exported from [soundiiz.com](https://soundiiz.com). in interactive mode, seekr auto-detects from `INPUT/` |
| `-d PATH` | no | root directory of your music collection to search |

without `-d`, seekr only searches your rekordbox library.

## scoring

| flag | default | description |
|------|---------|-------------|
| `--score N` | 80 | minimum similarity score (0-100) to count as a match |

higher = stricter, lower = more lenient. see [matching explained](matching-explained.md) for tuning guidance.

## output

| flag | description |
|------|-------------|
| `--report` | save a full JSON report of all results |
| `--dllist` | save a CSV checklist of missing tracks |
| `--playlist [NAME]` | generate a rekordbox XML playlist of matched tracks. optional: custom playlist name |
| `--verbose` | show detailed per-track breakdown in console |

`--playlist` creates an XML file importable by rekordbox. see [rekordbox import](rekordbox-import.md) for the import workflow.

see [understanding output](understanding-output.md) for what each format looks like.

## index

| flag | description |
|------|-------------|
| `--rebuild` | force a full rescan of the music directory |
| `--index-info` | show index stats and exit (no search) |

see [index management](index-management.md) for how the index works.

## debugging

| flag | description |
|------|-------------|
| `--debug` | enable timestamped debug logging to console |

## input format

seekr reads the JSON export from soundiiz.com. the expected fields per track:

- `title` — track name
- `artist` — artist name
- `album` — album name (optional, improves matching when present)

rows where both title and artist are blank are silently skipped. all fields are trimmed of whitespace before processing.
