#!/usr/bin/env python3
"""
first ever run:
1. setup script

otherwise:
seekr.py -i tracks.json -d Z:\\music --score 80
"""
import sys
import os
import importlib.util
import argparse
import json
import logging
import csv
from collections import Counter
import re
import sqlite3
import hashlib
import shutil
import subprocess
import time
from pathlib import Path
from datetime import datetime

# -- ensure venv and dependencies exist ---------------------------------------
venv_dir = Path(__file__).parent / '.venv'
if not venv_dir.exists():
    print("Error: no .venv found. Please run the setup script first.")
    sys.exit(1)

# Check if current interpreter is inside .venv
try:
    in_venv = Path(sys.prefix).resolve().as_posix().startswith(venv_dir.resolve().as_posix())
except Exception:
    in_venv = False

if not in_venv:
    # Try to re-run using the venv's python (avoid exec hang in some shells)
    scripts_dir = 'Scripts' if os.name == 'nt' else 'bin'
    candidates = [
        venv_dir / scripts_dir / ('python.exe' if os.name == 'nt' else 'python3'),
        venv_dir / scripts_dir / ('python'     if os.name != 'nt' else 'python.exe'),
    ]
    venv_python = next((p for p in candidates if p.exists()), None)
    if venv_python is not None:
        print("[seekr] initializing, app will relaunch and load shortly…")
        try:
            completed = subprocess.run([str(venv_python), *sys.argv], check=False)
            sys.exit(completed.returncode)
        except KeyboardInterrupt:
            # Propagate Ctrl+C cleanly
            sys.exit(130)
        except Exception as e:
            print(f"Error: failed to launch in venv: {e}")
            sys.exit(1)
    else:
        print("Error: .venv exists but no Python interpreter found inside it."
              "       Re-run the setup script or recreate the venv.")
        sys.exit(1)

# If we reach here, we're in the venv.
required = ['rapidfuzz', 'pyrekordbox', 'rich', 'tinytag', 'numpy']
missing = [m for m in required if importlib.util.find_spec(m) is None]
if missing:
    setup_path = Path(__file__).parent / 'setup.ps1'
    print(f"Missing dependencies: {', '.join(missing)}")
    print("Run this in PowerShell to update:")
    print(f'  & "{setup_path.resolve()}"')
    print("Then relaunch seekr.")
    sys.exit(1)

# core imports
from rapidfuzz import fuzz, process as rfprocess
import numpy as np
from pyrekordbox import Rekordbox6Database, RekordboxXml
from tinytag import TinyTag
from rich.console import Console, Group
from rich.table import Table
from rich.status import Status
from rich.progress import Progress, BarColumn, TextColumn, TimeRemainingColumn
from rich.theme import Theme
from rich.live import Live
from rich.panel import Panel
from rich.text import Text
from rich.spinner import Spinner as RichSpinner
from rich.progress_bar import ProgressBar

# theme + console
SEEKR_THEME = Theme({
    "brand":          "bold cyan",
    "brand.dim":      "dim cyan",
    "tagline":        "dim white",
    "error":          "red",
    "warn":           "yellow",
    "ok":             "green",
    "info":           "bold",
    "muted":          "dim",
    "status.found":   "green",
    "status.partial": "yellow",
    "status.missing": "red",
})

console = Console(theme=SEEKR_THEME)


class spinner:
    """Animated spinner using rich."""
    def __init__(self, message):
        self.message = message
        self.result = None
        self._status = Status(message + "...", console=console, spinner="dots")

    def __enter__(self):
        self._status.start()
        return self

    def __exit__(self, *_):
        self._status.stop()
        suffix = f" {self.result}" if self.result else " done"
        console.print(f"{self.message}... {suffix}")


class LoadingDisplay:
    """Kiosk-style loading display using rich.live.Live panels."""

    # use ASCII-safe icons for cp1252 compatibility (legacy Windows console)
    ICON_DONE = "+" if console.legacy_windows else "✓"
    ICON_FAIL = "x" if console.legacy_windows else "✗"
    ICON_PENDING = "." if console.legacy_windows else "·"

    def __init__(self):
        self.steps = []
        self.phase = ""
        self._live = None
        self._spinner = RichSpinner("line" if console.legacy_windows else "dots")
        self._last_width = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if self._live is not None:
            try:
                self._live.stop()
            except Exception:
                pass
            self._live = None

    def begin_phase(self, name):
        self.steps = []
        self.phase = name
        self._live = Live(get_renderable=self._build_panel, console=console, transient=True, refresh_per_second=10)
        self._live.start()

    def end_phase(self):
        if self._live is None:
            return
        # brief pause so user can see completed phase before it erases
        time.sleep(2)
        self._live.stop()
        self._live = None

    def add_step(self, label):
        idx = len(self.steps)
        self.steps.append({"label": label, "status": "active", "result": None})
        return idx

    def finish_step(self, idx, result=None):
        self.steps[idx]["status"] = "done"
        self.steps[idx]["result"] = result

    def set_progress(self, idx, completed, total):
        self.steps[idx]["progress"] = (completed, total)
        if "start_time" not in self.steps[idx]:
            self.steps[idx]["start_time"] = time.monotonic()

    def fail_step(self, idx, error=None):
        self.steps[idx]["status"] = "error"
        self.steps[idx]["result"] = error

    def pause(self):
        if self._live:
            self._live.transient = True
            self._live.stop()

    def resume(self):
        if self._live is None and self.steps:
            self._live = Live(get_renderable=self._build_panel, console=console, transient=True, refresh_per_second=10)
            self._live.start()
        elif self._live:
            self._live.transient = True
            self._live.start()

    def _build_panel(self):
        # detect terminal resize and invalidate Rich's cached shape so the
        # cursor-up math resets — otherwise a mid-run resize stacks frames.
        # touches a Rich internal (_live_render._shape); stable across 13.x.
        current_width = console.size.width
        if self._last_width is not None and current_width != self._last_width:
            if self._live is not None:
                try:
                    self._live._live_render._shape = None
                except Exception:
                    pass
        self._last_width = current_width

        lines = []
        for step in self.steps:
            if step["status"] == "done":
                icon = Text(f"{self.ICON_DONE} ", style="ok")
                label = Text(step["label"])
                if step["result"]:
                    label.append(f"  {step['result']}", style="muted")
            elif step["status"] == "error":
                icon = Text(f"{self.ICON_FAIL} ", style="error")
                label = Text(step["label"])
                if step["result"]:
                    label.append(f"  {step['result']}", style="error")
            elif step["status"] == "active":
                icon = self._spinner.render(time.monotonic())
                icon.append(" ")
                label = Text(step["label"] + "...")
                if step.get("progress"):
                    completed, total = step["progress"]
                    label.append(f"  {completed}/{total}", style="muted")
                    elapsed = time.monotonic() - step.get("start_time", time.monotonic())
                    if completed > 0:
                        eta = int(elapsed / completed * (total - completed))
                        m, s = divmod(eta, 60)
                        label.append(f"  {m}:{s:02d}", style="muted")
                elif step["result"]:
                    label.append(f"  {step['result']}", style="muted")
            else:
                icon = Text(f"{self.ICON_PENDING} ", style="muted")
                label = Text(step["label"], style="muted")
            line = Text()
            line.append_text(icon)
            line.append_text(label)
            if step.get("progress") and step["status"] == "active":
                completed, total = step["progress"]
                lines.append(line)
                lines.append(ProgressBar(total=total, completed=completed, width=40))
                continue
            lines.append(line)
        return Panel(Group(*lines), title=self.phase, border_style="brand.dim", padding=(0, 1))


class loading_step:
    """Context manager for steps inside a LoadingDisplay phase."""

    def __init__(self, display, label):
        self.display = display
        self.result = None
        self._index = display.add_step(label)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, *_):
        if exc_type:
            self.display.fail_step(self._index)
        else:
            self.display.finish_step(self._index, self.result)


# banner
BANNER_LINES = [
    r"        _            _            _            _              _      ",
    r"       / /\         /\ \         /\ \         /\_\           /\ \    ",
    r"      / /  \       /  \ \       /  \ \       / / /  _       /  \ \   ",
    r"     / / /\ \__   / /\ \ \     / /\ \ \     / / /  /\_\    / /\ \ \  ",
    r"    / / /\ \___\ / / /\ \_\   / / /\ \_\   / / /__/ / /   / / /\ \_\ ",
    r"    \ \ \ \/___// /_/_ \/_/  / /_/_ \/_/  / /\_____/ /   / / /_/ / / ",
    r"     \ \ \     / /____/\    / /____/\    / /\_______/   / / /__\/ /  ",
    r" _    \ \ \   / /\____\/   / /\____\/   / / /\ \ \     / / /_____/   ",
    r"/_/\__/ / /  / / /______  / / /______  / / /  \ \ \   / / /\ \ \     ",
    r"\ \/___/ /  / / /_______\/ / /_______\/ / /    \ \ \ / / /  \ \ \    ",
    r" \_____\/   \/__________/\/__________/\/_/      \_\_\\/_/    \_\/    ",
]

BANNER_COLORS = [
    "bright_cyan", "cyan", "bright_green", "green",
    "yellow", "bright_yellow", "bright_magenta", "magenta",
    "bright_red", "red", "bright_cyan",
]

MIN_CONSOLE_WIDTH = max(len(line) for line in BANNER_LINES) + 4  # banner + margin


def check_terminal_width():
    """Warn and gate if terminal is too narrow for the UI."""
    cols = shutil.get_terminal_size((80, 24)).columns
    if cols >= MIN_CONSOLE_WIDTH:
        return
    console.print()
    console.print(
        f"[error]terminal too narrow: {cols} cols (minimum {MIN_CONSOLE_WIDTH})[/error]"
    )
    console.print(
        "[error]the app may be unusable at this width. "
        "widen your console window and relaunch.[/error]"
    )
    console.print()
    time.sleep(5)
    choice = input("proceed anyway? [y/N]: ").strip().lower()
    if choice != 'y':
        sys.exit(0)
    console.print()


def print_banner():
    """Display the seekr ASCII banner with rainbow gradient."""
    console.print()
    for line, color in zip(BANNER_LINES, BANNER_COLORS):
        console.print(line, style=color, highlight=False)
    console.print("[tagline]  a dj utility built by tavoo[/tagline]\n")


# patterns to strip out mix-annotations and feature-annotations
ORIGINAL_MIX_PATTERNS = ['(original mix)', 'original mix', '(orig mix)', 'orig mix']
FEAT_PATTERNS = [
    r"\(ft\.?\.?.*?\)",    # "(ft. djinn)"
    r"\(feat\.?\.?.*?\)",  # "(feat. djinn)"
    r",\s*ft\.?\.?.*$",    # ", ft. djinn"
    r",\s*feat\.?\.?.*$",  # ", feat. djinn"
    r"\s+ft\.?\.?.*$",     # " ft. djinn"
    r"\s+feat\.?\.?.*$",   # " feat. djinn"
]

# supported audio file extensions for index scanning
AUDIO_EXTENSIONS = {
    '.mp3', '.flac', '.wav', '.aiff', '.aif',
    '.m4a', '.aac', '.ogg', '.wma', '.alac'
}

def strip_mix_annotations(s):
    """Remove any 'original mix' variants."""
    t = s or ''
    for pat in ORIGINAL_MIX_PATTERNS:
        t = t.replace(pat, '') \
             .replace(pat.title(), '') \
             .replace(pat.upper(), '')
    return t.strip()

def strip_features(s):
    """Remove feature-annotations like 'ft. artist' or 'feat. artist'."""
    t = s or ''
    for pat in FEAT_PATTERNS:
        t = re.sub(pat, '', t, flags=re.IGNORECASE)
    return t.strip()

def norm(s):
    """Lowercase, strip mixes & features, trim."""
    t = (s or '').lower()
    t = strip_mix_annotations(t)
    t = strip_features(t)
    return t.strip()

def split_artists(s):
    """
    Split a multi-artist string into individual artist tokens.
    Splits on commas, &, '/', ';', or the word 'and'.
    """
    parts = re.split(r'[,&/;]|\band\b', s, flags=re.IGNORECASE)
    return [p.strip() for p in parts if p.strip()]

def read_id3_tags(file_path):
    """
    Read ID3 tags from an audio file using tinytag.
    Returns a dict with tag values, or empty dict if reading fails.
    """
    try:
        tag = TinyTag.get(file_path)
        return {
            'title': tag.title,
            'artist': tag.artist,
            'album': tag.album,
            'year': tag.year,
            'track_num': tag.track,
            'genre': tag.genre,
            'album_artist': tag.albumartist,
        }
    except Exception:
        return {}

# -- index infrastructure ------------------------------------------------------
INDEX_DIR_NAME = '.seekr-index'
CONFIG_FILE_NAME = 'seekr-config.json'

def ensure_index_dir():
    """Create the index directory in the script's directory if it doesn't exist."""
    script_dir = Path(__file__).parent
    index_dir = script_dir / INDEX_DIR_NAME
    index_dir.mkdir(exist_ok=True)
    return index_dir

def load_config():
    """Load seekr-config.json from next to this script. Returns defaults if missing or malformed."""
    config_path = Path(__file__).parent / CONFIG_FILE_NAME
    default = {'search_dirs': []}
    if not config_path.exists():
        return default
    try:
        with open(config_path, encoding='utf-8') as f:
            data = json.load(f)
        if not isinstance(data, dict):
            logger.warning(f"Config file ignored: expected object, got {type(data).__name__}")
            return default
        dirs = data.get('search_dirs', [])
        if not isinstance(dirs, list):
            logger.warning(f"Config 'search_dirs' ignored: expected array, got {type(dirs).__name__}")
            dirs = []
        return {'search_dirs': dirs}
    except json.JSONDecodeError as e:
        logger.warning(f"Config file malformed, using defaults: {e}")
        return default
    except OSError as e:
        logger.warning(f"Could not read config file: {e}")
        return default


def save_config(config):
    """Write config dict to seekr-config.json next to this script."""
    config_path = Path(__file__).parent / CONFIG_FILE_NAME
    with open(config_path, 'w', encoding='utf-8') as f:
        json.dump(config, f, indent=2)


def get_index_db_path(target_path):
    """
    Return the path to the index database for a given target directory.
    Uses MD5 hash of the absolute path to create a unique filename.
    """
    index_dir = ensure_index_dir()
    path_str = str(Path(target_path).resolve())
    path_hash = hashlib.md5(path_str.encode('utf-8')).hexdigest()[:12]
    return index_dir / f'index_{path_hash}.db'

def init_index_db(db_path):
    """
    Initialize the index database with the required schema.
    Returns a connection to the database.
    """
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS index_meta (
            key TEXT PRIMARY KEY,
            value TEXT
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS files (
            id INTEGER PRIMARY KEY,
            abs_path TEXT UNIQUE,
            mtime REAL,
            size INTEGER,
            -- ID3 primary (for matching)
            id3_title TEXT,
            id3_title_norm TEXT,
            id3_artist TEXT,
            id3_artist_norm TEXT,
            id3_album TEXT,
            id3_album_norm TEXT,
            -- ID3 enrichment (for reports)
            id3_year TEXT,
            id3_track_num TEXT,
            id3_genre TEXT,
            id3_album_artist TEXT,
            -- fallback
            filename TEXT,
            stem_norm TEXT
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS artist_tokens (
            file_id INTEGER,
            artist_token TEXT,
            source TEXT,
            FOREIGN KEY (file_id) REFERENCES files(id)
        )
    ''')

    # indexes for faster lookups
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_files_abs_path ON files(abs_path)')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_files_id3_title_norm ON files(id3_title_norm)')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_files_stem_norm ON files(stem_norm)')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_artist_tokens_token ON artist_tokens(artist_token)')

    conn.commit()
    return conn

def build_index(conn, target_path, show_progress=True, progress_callback=None):
    """
    Build or rebuild the file index for a target directory.
    Scans all audio files, reads ID3 tags, and populates the database.
    If progress_callback is provided, calls it with (completed, total) instead of showing a Progress bar.
    """
    cursor = conn.cursor()
    target = Path(target_path).resolve()

    # clear existing data
    cursor.execute('DELETE FROM artist_tokens')
    cursor.execute('DELETE FROM files')

    # collect audio files
    all_files = [f for f in target.rglob('*') if f.suffix.lower() in AUDIO_EXTENSIONS]

    if progress_callback:
        progress_callback(0, len(all_files))
        show_progress = False

    if show_progress:
        _progress = Progress(TextColumn("[info]{task.description}"), BarColumn(), TextColumn("{task.completed}/{task.total}"), TimeRemainingColumn(), console=console)
        _progress.start()
        _task = _progress.add_task("Building index", total=len(all_files))

    for _fi, file_path in enumerate(all_files):
        try:
            stat = file_path.stat()
            mtime = stat.st_mtime
            size = stat.st_size
        except OSError:
            continue

        # read ID3 tags
        tags = read_id3_tags(str(file_path))

        # normalize values
        id3_title = tags.get('title') or ''
        id3_artist = tags.get('artist') or ''
        id3_album = tags.get('album') or ''

        cursor.execute('''
            INSERT OR REPLACE INTO files (
                abs_path, mtime, size,
                id3_title, id3_title_norm,
                id3_artist, id3_artist_norm,
                id3_album, id3_album_norm,
                id3_year, id3_track_num, id3_genre, id3_album_artist,
                filename, stem_norm
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            str(file_path),
            mtime,
            size,
            id3_title,
            norm(id3_title),
            id3_artist,
            norm(id3_artist),
            id3_album,
            norm(id3_album),
            tags.get('year'),
            tags.get('track_num'),
            tags.get('genre'),
            tags.get('album_artist'),
            file_path.name,
            norm(file_path.stem),
        ))

        file_id = cursor.lastrowid

        # populate artist tokens from ID3 artist
        if id3_artist:
            for token in split_artists(norm(id3_artist)):
                cursor.execute(
                    'INSERT INTO artist_tokens (file_id, artist_token, source) VALUES (?, ?, ?)',
                    (file_id, token, 'id3')
                )

        # populate artist tokens from folder names (fallback source)
        try:
            rel_dirs = file_path.relative_to(target).parts[:-1]
            for folder in rel_dirs:
                for token in split_artists(norm(folder)):
                    cursor.execute(
                        'INSERT INTO artist_tokens (file_id, artist_token, source) VALUES (?, ?, ?)',
                        (file_id, token, 'folder')
                    )
        except ValueError:
            pass

        if show_progress:
            _progress.advance(_task)
        if progress_callback:
            progress_callback(_fi + 1, len(all_files))

    if show_progress:
        _progress.stop()

    # store metadata
    cursor.execute(
        'INSERT OR REPLACE INTO index_meta (key, value) VALUES (?, ?)',
        ('target_path', str(target))
    )
    cursor.execute(
        'INSERT OR REPLACE INTO index_meta (key, value) VALUES (?, ?)',
        ('built_at', datetime.now().isoformat())
    )
    cursor.execute(
        'INSERT OR REPLACE INTO index_meta (key, value) VALUES (?, ?)',
        ('file_count', str(len(all_files)))
    )

    conn.commit()
    return len(all_files)

def quick_file_count(target_path):
    """Fast audio file count via os.walk (no per-file stat, just directory listings)."""
    count = 0
    for _root, _dirs, files in os.walk(target_path):
        for f in files:
            if os.path.splitext(f)[1].lower() in AUDIO_EXTENSIONS:
                count += 1
    return count


def get_index_age_hours(conn):
    """Return hours since last index update, or None if never updated."""
    cursor = conn.cursor()
    cursor.execute('SELECT value FROM index_meta WHERE key = ?', ('updated_at',))
    row = cursor.fetchone()
    if not row:
        cursor.execute('SELECT value FROM index_meta WHERE key = ?', ('built_at',))
        row = cursor.fetchone()
    if not row:
        return None
    try:
        last = datetime.fromisoformat(row['value'])
        return (datetime.now() - last).total_seconds() / 3600
    except (ValueError, TypeError):
        return None


def get_stored_file_count(conn):
    """Return the stored file_count from index_meta, or 0."""
    cursor = conn.cursor()
    cursor.execute('SELECT value FROM index_meta WHERE key = ?', ('file_count',))
    row = cursor.fetchone()
    return int(row['value']) if row else 0


def validate_index(conn):
    """
    Quick validation check for the index.
    Returns True if index appears valid, False if rebuild is needed.
    """
    cursor = conn.cursor()

    # check if files table has any data
    cursor.execute('SELECT COUNT(*) FROM files')
    file_count = cursor.fetchone()[0]

    if file_count == 0:
        return False

    # check if metadata exists
    cursor.execute('SELECT value FROM index_meta WHERE key = ?', ('target_path',))
    row = cursor.fetchone()
    if not row:
        return False

    return True

def incremental_update(conn, target_path, show_progress=True, progress_callback=None):
    """
    Incrementally update the index by comparing mtime/size.
    - Removes entries for deleted files
    - Updates entries for modified files (mtime/size changed)
    - Adds entries for new files
    Returns tuple: (added, updated, removed)
    """
    cursor = conn.cursor()
    target = Path(target_path).resolve()

    # get current files on disk
    current_files = {str(f): f for f in target.rglob('*') if f.suffix.lower() in AUDIO_EXTENSIONS}

    # get indexed files
    cursor.execute('SELECT id, abs_path, mtime, size FROM files')
    indexed = {row['abs_path']: dict(row) for row in cursor.fetchall()}

    added = 0
    updated = 0
    removed = 0

    # find deleted files (in index but not on disk)
    deleted_paths = set(indexed.keys()) - set(current_files.keys())
    for path in deleted_paths:
        file_id = indexed[path]['id']
        cursor.execute('DELETE FROM artist_tokens WHERE file_id = ?', (file_id,))
        cursor.execute('DELETE FROM files WHERE id = ?', (file_id,))
        removed += 1

    # find new or modified files
    to_process = []
    for path, file_path in current_files.items():
        if path not in indexed:
            to_process.append((file_path, 'new'))
        else:
            try:
                stat = file_path.stat()
                if stat.st_mtime != indexed[path]['mtime'] or stat.st_size != indexed[path]['size']:
                    to_process.append((file_path, 'update'))
            except OSError:
                continue

    if progress_callback and to_process:
        progress_callback(0, len(to_process))
        show_progress = False

    if show_progress and to_process:
        _progress = Progress(TextColumn("[info]{task.description}"), BarColumn(), TextColumn("{task.completed}/{task.total}"), TimeRemainingColumn(), console=console)
        _progress.start()
        _task = _progress.add_task("Updating index", total=len(to_process))
    else:
        _progress = None

    for _ui, (file_path, action) in enumerate(to_process):
        try:
            stat = file_path.stat()
            mtime = stat.st_mtime
            size = stat.st_size
        except OSError:
            continue

        tags = read_id3_tags(str(file_path))
        id3_title = tags.get('title') or ''
        id3_artist = tags.get('artist') or ''
        id3_album = tags.get('album') or ''

        if action == 'update':
            # remove old artist tokens
            cursor.execute(
                'SELECT id FROM files WHERE abs_path = ?',
                (str(file_path),)
            )
            row = cursor.fetchone()
            if row:
                cursor.execute('DELETE FROM artist_tokens WHERE file_id = ?', (row['id'],))

        cursor.execute('''
            INSERT OR REPLACE INTO files (
                abs_path, mtime, size,
                id3_title, id3_title_norm,
                id3_artist, id3_artist_norm,
                id3_album, id3_album_norm,
                id3_year, id3_track_num, id3_genre, id3_album_artist,
                filename, stem_norm
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            str(file_path),
            mtime,
            size,
            id3_title,
            norm(id3_title),
            id3_artist,
            norm(id3_artist),
            id3_album,
            norm(id3_album),
            tags.get('year'),
            tags.get('track_num'),
            tags.get('genre'),
            tags.get('album_artist'),
            file_path.name,
            norm(file_path.stem),
        ))

        file_id = cursor.lastrowid

        # populate artist tokens
        if id3_artist:
            for token in split_artists(norm(id3_artist)):
                cursor.execute(
                    'INSERT INTO artist_tokens (file_id, artist_token, source) VALUES (?, ?, ?)',
                    (file_id, token, 'id3')
                )

        try:
            rel_dirs = file_path.relative_to(target).parts[:-1]
            for folder in rel_dirs:
                for token in split_artists(norm(folder)):
                    cursor.execute(
                        'INSERT INTO artist_tokens (file_id, artist_token, source) VALUES (?, ?, ?)',
                        (file_id, token, 'folder')
                    )
        except ValueError:
            pass

        if action == 'new':
            added += 1
        else:
            updated += 1

        if _progress:
            _progress.advance(_task)
        if progress_callback:
            progress_callback(_ui + 1, len(to_process))

    if _progress:
        _progress.stop()

    # update metadata
    cursor.execute('SELECT COUNT(*) FROM files')
    total = cursor.fetchone()[0]
    cursor.execute(
        'INSERT OR REPLACE INTO index_meta (key, value) VALUES (?, ?)',
        ('file_count', str(total))
    )
    cursor.execute(
        'INSERT OR REPLACE INTO index_meta (key, value) VALUES (?, ?)',
        ('updated_at', datetime.now().isoformat())
    )

    conn.commit()
    return (added, updated, removed)


# --- precompute helpers for batch matching ---

def _precompute_rb(contents):
    """Pre-normalize Rekordbox records for batch cdist matching."""
    records = []
    title_choices = []
    composite_expanded = []
    composite_to_rec = []
    artist_expanded = []
    artist_to_rec = []

    for i, c in enumerate(contents):
        raw_title = c.get('title', '')
        raw_artist = c.get('artist', '')
        t_val = norm(raw_title)
        a_val = norm(raw_artist)
        db_artists = split_artists(a_val) or ['']

        records.append({
            'raw_title': raw_title,
            'raw_artist': raw_artist,
            'folder_path': c.get('folder_path', ''),
        })
        title_choices.append(t_val)

        for db_a in db_artists:
            composite_expanded.append(f"{t_val}::{db_a}")
            composite_to_rec.append(i)
            artist_expanded.append(db_a)
            artist_to_rec.append(i)

    return {
        'records': records,
        'title_choices': title_choices,
        'composite_expanded': composite_expanded,
        'composite_to_rec': np.array(composite_to_rec, dtype=np.int32),
        'artist_expanded': artist_expanded,
        'artist_to_rec': np.array(artist_to_rec, dtype=np.int32),
        'num_records': len(records),
    }


def _precompute_id3(files_with_id3):
    """Pre-expand ID3 file records for batch cdist matching."""
    rows = list(files_with_id3)
    title_choices = []
    album_choices = []
    composite_expanded = []
    composite_to_row = []
    artist_expanded = []
    artist_to_row = []
    has_album = []

    for i, row in enumerate(rows):
        id3_title_norm = row['id3_title_norm'] or ''
        id3_artist_norm = row['id3_artist_norm'] or ''
        id3_album_norm = row['id3_album_norm'] or ''
        db_artists = split_artists(id3_artist_norm) if id3_artist_norm else ['']

        title_choices.append(id3_title_norm)
        album_choices.append(id3_album_norm)
        has_album.append(bool(id3_album_norm))

        for db_a in db_artists:
            composite_expanded.append(f"{id3_title_norm}::{db_a}")
            composite_to_row.append(i)
            artist_expanded.append(db_a)
            artist_to_row.append(i)

    return {
        'rows': rows,
        'title_choices': title_choices,
        'album_choices': album_choices,
        'has_album': np.array(has_album, dtype=bool),
        'composite_expanded': composite_expanded,
        'composite_to_row': np.array(composite_to_row, dtype=np.int32),
        'artist_expanded': artist_expanded,
        'artist_to_row': np.array(artist_to_row, dtype=np.int32),
        'num_rows': len(rows),
    }


def _precompute_fallback(all_files, artist_tokens_map):
    """Pre-expand fallback file records for batch cdist matching."""
    rows = list(all_files)
    stem_choices = []
    folder_artist_expanded = []
    folder_artist_to_row = []

    for i, row in enumerate(rows):
        stem_choices.append(row['stem_norm'] or '')
        folder_artists = artist_tokens_map.get(row['id'], [''])
        if not folder_artists:
            folder_artists = ['']
        for fa in folder_artists:
            folder_artist_expanded.append(fa)
            folder_artist_to_row.append(i)

    return {
        'rows': rows,
        'stem_choices': stem_choices,
        'folder_artist_expanded': folder_artist_expanded,
        'folder_artist_to_row': np.array(folder_artist_to_row, dtype=np.int32),
        'num_rows': len(rows),
    }


def _reduce_max_by_group(scores, group_ids, num_groups):
    """Reduce a 1-D score array to per-group max using group_ids mapping."""
    result = np.zeros(num_groups, dtype=scores.dtype)
    np.maximum.at(result, group_ids, scores)
    return result


# --- matching functions (cdist-accelerated) ---

def search_index_id3(files_or_pre, title, artist, album, score_cut):
    """
    Tier 1 search: match against ID3 tags (in-memory).
    Accepts either raw file list or precomputed dict from _precompute_id3().
    """
    if isinstance(files_or_pre, dict) and 'rows' in files_or_pre:
        return _search_index_id3_cdist(files_or_pre, title, artist, album, score_cut)

    # legacy path
    files_with_id3 = files_or_pre
    results = []
    input_artists = split_artists(artist) if artist else ['']

    for row in files_with_id3:
        best_score = 0
        id3_title_norm = row['id3_title_norm'] or ''
        id3_artist_norm = row['id3_artist_norm'] or ''
        id3_album_norm = row['id3_album_norm'] or ''
        db_artists = split_artists(id3_artist_norm) if id3_artist_norm else ['']

        if title and artist:
            for in_a in input_artists:
                for db_a in db_artists:
                    q = f"{title}::{in_a}"
                    d = f"{id3_title_norm}::{db_a}"
                    score = fuzz.token_set_ratio(q, d)
                    if album and id3_album_norm:
                        album_score = fuzz.token_set_ratio(album, id3_album_norm)
                        score = (score * 2 + album_score) // 3
                    best_score = max(best_score, score)
        elif title:
            best_score = fuzz.token_set_ratio(title, id3_title_norm)
        elif artist:
            for in_a in input_artists:
                for db_a in db_artists:
                    best_score = max(best_score, fuzz.token_set_ratio(in_a, db_a))

        if best_score >= score_cut:
            results.append({
                'score': best_score,
                'item': f"{row['id3_artist'] or ''} - {row['id3_title'] or ''}".strip(' -'),
                'path': row['abs_path'],
                'match_source': 'id3',
                'id3_title': row['id3_title'],
                'id3_artist': row['id3_artist'],
                'id3_album': row['id3_album'],
                'id3_year': row['id3_year'],
                'id3_genre': row['id3_genre'],
            })

    return results


def _search_index_id3_cdist(pre, title, artist, album, score_cut):
    """cdist-accelerated search_index_id3."""
    if not title and not artist:
        return []

    rows = pre['rows']
    n = pre['num_rows']

    if title and artist:
        queries = [f"{title}::{a}" for a in split_artists(artist)]
        matrix = rfprocess.cdist(queries, pre['composite_expanded'],
                                 scorer=fuzz.token_set_ratio, dtype=np.float64,
                                 workers=-1)
        # max across query variants → best score per expanded choice
        best_per_expanded = matrix.max(axis=0)

        # album blend: apply per-expanded-choice BEFORE reducing to per-row
        if album:
            album_matrix = rfprocess.cdist([album], pre['album_choices'],
                                           scorer=fuzz.token_set_ratio, dtype=np.float64,
                                           workers=-1)[0]
            # for each expanded choice, get its row's album score
            album_per_expanded = album_matrix[pre['composite_to_row']]
            # mask: only blend where the row has album data
            has_album_per_expanded = pre['has_album'][pre['composite_to_row']]
            # blend: (score * 2 + album_score) // 3, only where both have album
            blended = np.where(
                has_album_per_expanded,
                (best_per_expanded * 2 + album_per_expanded) // 3,
                best_per_expanded
            )
            best_per_expanded = blended

        best_per_row = _reduce_max_by_group(best_per_expanded.astype(np.float64),
                                            pre['composite_to_row'], n)
    elif title:
        matrix = rfprocess.cdist([title], pre['title_choices'],
                                 scorer=fuzz.token_set_ratio, dtype=np.float64,
                                 workers=-1)
        best_per_row = matrix[0]
    else:  # artist only
        queries = split_artists(artist)
        matrix = rfprocess.cdist(queries, pre['artist_expanded'],
                                 scorer=fuzz.token_set_ratio, dtype=np.float64,
                                 workers=-1)
        best_per_expanded = matrix.max(axis=0)
        best_per_row = _reduce_max_by_group(best_per_expanded, pre['artist_to_row'], n)

    results = []
    for i in np.where(best_per_row >= score_cut)[0]:
        row = rows[i]
        results.append({
            'score': float(best_per_row[i]),
            'item': f"{row['id3_artist'] or ''} - {row['id3_title'] or ''}".strip(' -'),
            'path': row['abs_path'],
            'match_source': 'id3',
            'id3_title': row['id3_title'],
            'id3_artist': row['id3_artist'],
            'id3_album': row['id3_album'],
            'id3_year': row['id3_year'],
            'id3_genre': row['id3_genre'],
        })
    return results

def search_index_fallback(files_or_pre, artist_tokens_map_or_none, title, artist, score_cut, exclude_paths=None):
    """
    Tier 2 search: match against filename and folder tokens (in-memory).
    Accepts either raw file list + artist_tokens_map, or precomputed dict from _precompute_fallback().
    """
    if isinstance(files_or_pre, dict) and 'stem_choices' in files_or_pre:
        return _search_index_fallback_cdist(files_or_pre, title, artist, score_cut, exclude_paths)

    # legacy path
    all_files = files_or_pre
    artist_tokens_map = artist_tokens_map_or_none
    results = []
    exclude = exclude_paths or set()
    input_artists = split_artists(artist) if artist else ['']

    for row in all_files:
        if row['abs_path'] in exclude:
            continue

        best_score = 0
        stem_norm = row['stem_norm'] or ''

        folder_artists = artist_tokens_map.get(row['id'], [''])
        if not folder_artists:
            folder_artists = ['']

        if title and artist:
            t_score = fuzz.token_set_ratio(title, stem_norm)
            a_scores = []
            for folder_a in folder_artists:
                for in_a in input_artists:
                    a_scores.append(fuzz.token_set_ratio(in_a, folder_a))
            a_score = max(a_scores) if a_scores else 0
            if t_score >= score_cut and a_score >= score_cut:
                best_score = min(t_score, a_score)
        elif title:
            t_score = fuzz.token_set_ratio(title, stem_norm)
            if t_score >= score_cut:
                best_score = t_score
        elif artist:
            a_scores = []
            for folder_a in folder_artists:
                for in_a in input_artists:
                    a_scores.append(fuzz.token_set_ratio(in_a, folder_a))
            a_score = max(a_scores) if a_scores else 0
            if a_score >= score_cut:
                best_score = a_score

        if best_score >= score_cut:
            results.append({
                'score': best_score,
                'item': row['filename'],
                'path': row['abs_path'],
                'match_source': 'filename',
                'id3_title': row['id3_title'],
                'id3_artist': row['id3_artist'],
                'id3_album': row['id3_album'],
                'id3_year': row['id3_year'],
                'id3_genre': row['id3_genre'],
            })

    return results


def _search_index_fallback_cdist(pre, title, artist, score_cut, exclude_paths=None):
    """cdist-accelerated search_index_fallback."""
    if not title and not artist:
        return []

    rows = pre['rows']
    n = pre['num_rows']
    exclude = exclude_paths or set()

    if title and artist:
        # separate title and artist cdist, then min(t, a) strict AND
        t_matrix = rfprocess.cdist([title], pre['stem_choices'],
                                   scorer=fuzz.token_set_ratio, dtype=np.float64,
                                   workers=-1)
        t_scores = t_matrix[0]  # 1-D: per row

        a_queries = split_artists(artist)
        a_matrix = rfprocess.cdist(a_queries, pre['folder_artist_expanded'],
                                   scorer=fuzz.token_set_ratio, dtype=np.float64,
                                   workers=-1)
        a_best_expanded = a_matrix.max(axis=0)
        a_scores = _reduce_max_by_group(a_best_expanded, pre['folder_artist_to_row'], n)

        # strict AND: both must >= score_cut, then take min
        both_pass = (t_scores >= score_cut) & (a_scores >= score_cut)
        best_per_row = np.where(both_pass, np.minimum(t_scores, a_scores), 0)
    elif title:
        t_matrix = rfprocess.cdist([title], pre['stem_choices'],
                                   scorer=fuzz.token_set_ratio, dtype=np.float64,
                                   score_cutoff=score_cut, workers=-1)
        best_per_row = t_matrix[0]
    else:  # artist only
        a_queries = split_artists(artist)
        a_matrix = rfprocess.cdist(a_queries, pre['folder_artist_expanded'],
                                   scorer=fuzz.token_set_ratio, dtype=np.float64,
                                   workers=-1)
        a_best_expanded = a_matrix.max(axis=0)
        best_per_row = _reduce_max_by_group(a_best_expanded, pre['folder_artist_to_row'], n)

    results = []
    for i in np.where(best_per_row >= score_cut)[0]:
        row = rows[i]
        if row['abs_path'] in exclude:
            continue
        results.append({
            'score': float(best_per_row[i]),
            'item': row['filename'],
            'path': row['abs_path'],
            'match_source': 'filename',
            'id3_title': row['id3_title'],
            'id3_artist': row['id3_artist'],
            'id3_album': row['id3_album'],
            'id3_year': row['id3_year'],
            'id3_genre': row['id3_genre'],
        })
    return results

def search_index(index_data, title, artist, album, score_cut):
    """
    Search the index using both tiers (in-memory).
    Returns combined results sorted by score, with match_source indicating tier.
    Skips tier 2 if all indexed files have ID3 tags.
    Uses cdist-accelerated path when precomputed data is available.
    """
    # tier 1: ID3 matching — use precomputed if available
    id3_source = index_data.get('id3_pre') or index_data['files_with_id3']
    id3_results = search_index_id3(id3_source, title, artist, album, score_cut)

    if not index_data['has_files_without_id3']:
        return sorted(id3_results, key=lambda x: x['score'], reverse=True)

    # tier 2: filename fallback (exclude paths already matched by ID3)
    matched_paths = {r['path'] for r in id3_results}
    fb_source = index_data.get('fallback_pre')
    if fb_source:
        fallback_results = search_index_fallback(fb_source, None, title, artist, score_cut, matched_paths)
    else:
        fallback_results = search_index_fallback(
            index_data['all_files'], index_data['artist_tokens_map'],
            title, artist, score_cut, matched_paths
        )

    all_results = id3_results + fallback_results
    return sorted(all_results, key=lambda x: x['score'], reverse=True)

# setup logging
logger = logging.getLogger('seekr')
handler = logging.StreamHandler()
handler.setFormatter(
    logging.Formatter('%(asctime)s %(levelname)s: %(message)s', datefmt='%H:%M:%S')
)
logger.addHandler(handler)

def setup_logging(debug):
    logger.setLevel(logging.DEBUG if debug else logging.INFO)
    if debug:
        logger.debug('debug mode enabled')


def scan_rekordbox(contents_or_pre, title, artist, score_cut):
    """
    Search the Rekordbox DB for matches to title and/or artist.
    Accepts either raw contents list or precomputed dict from _precompute_rb().
    """
    if isinstance(contents_or_pre, dict) and 'records' in contents_or_pre:
        return _scan_rekordbox_cdist(contents_or_pre, title, artist, score_cut)

    # legacy path: raw contents list
    results = []
    input_artists = split_artists(artist) if artist else ['']
    for c in contents_or_pre:
        raw_title = c.get('title', '')
        raw_artist = c.get('artist', '')
        t_val = norm(raw_title)
        a_val = norm(raw_artist)
        db_artists = split_artists(a_val) or ['']

        best_score = 0
        if title and artist:
            for in_a in input_artists:
                for db_a in db_artists:
                    q = f"{title}::{in_a}"
                    d = f"{t_val}::{db_a}"
                    best_score = max(best_score, fuzz.token_set_ratio(q, d))
        elif title:
            best_score = fuzz.token_set_ratio(title, t_val)
        elif artist:
            for in_a in input_artists:
                for db_a in db_artists:
                    best_score = max(best_score, fuzz.token_set_ratio(in_a, db_a))

        if best_score >= score_cut:
            results.append({
                'score': best_score,
                'item': f"{raw_artist} - {raw_title}",
                'folder_path': c.get('folder_path', ''),
            })

    return sorted(results, key=lambda x: x['score'], reverse=True)


def _scan_rekordbox_cdist(pre, title, artist, score_cut):
    """cdist-accelerated scan_rekordbox."""
    if not title and not artist:
        return []

    records = pre['records']
    n = pre['num_records']

    if title and artist:
        queries = [f"{title}::{a}" for a in split_artists(artist)]
        matrix = rfprocess.cdist(queries, pre['composite_expanded'],
                                 scorer=fuzz.token_set_ratio, dtype=np.float64,
                                 score_cutoff=score_cut, workers=-1)
        # max across query variants, then reduce expanded → per-record
        best_per_expanded = matrix.max(axis=0)
        best_per_rec = _reduce_max_by_group(best_per_expanded, pre['composite_to_rec'], n)
    elif title:
        matrix = rfprocess.cdist([title], pre['title_choices'],
                                 scorer=fuzz.token_set_ratio, dtype=np.float64,
                                 score_cutoff=score_cut, workers=-1)
        best_per_rec = matrix[0]
    else:  # artist only
        queries = split_artists(artist)
        matrix = rfprocess.cdist(queries, pre['artist_expanded'],
                                 scorer=fuzz.token_set_ratio, dtype=np.float64,
                                 score_cutoff=score_cut, workers=-1)
        best_per_expanded = matrix.max(axis=0)
        best_per_rec = _reduce_max_by_group(best_per_expanded, pre['artist_to_rec'], n)

    results = []
    for i in np.where(best_per_rec >= score_cut)[0]:
        r = records[i]
        results.append({
            'score': float(best_per_rec[i]),
            'item': f"{r['raw_artist']} - {r['raw_title']}",
            'folder_path': r['folder_path'],
        })
    return sorted(results, key=lambda x: x['score'], reverse=True)

def generate_playlist_xml(results, playlist_name, output_path):
    """Generate a rekordbox-importable XML playlist from matched tracks."""
    seen_paths = set()
    matched = []
    skipped_cloud = 0
    for r in results:
        if r['rb_count'] == 0:
            continue
        # find first candidate with a valid local path (drive letter)
        picked = None
        for candidate in r['rb_items']:
            fp = candidate.get('folder_path', '')
            if fp and len(fp) >= 3 and fp[1] == ':' and fp not in seen_paths:
                picked = candidate
                break
        if picked:
            seen_paths.add(picked['folder_path'])
            matched.append(picked)
        else:
            skipped_cloud += 1

    if skipped_cloud:
        console.print(f"[warn]playlist: {skipped_cloud} track(s) skipped (no local file path)[/warn]")

    if not matched:
        return None, 0

    xml_db = RekordboxXml(name="seekr", version="1.0.0")
    playlist = xml_db.add_playlist(playlist_name)

    for mt in matched:
        track = xml_db.add_track(mt['folder_path'])
        playlist.add_track(track.TrackID)

    xml_db.save(output_path)
    return output_path, len(matched)

def interactive_mode(config):
    """Interactive menu flow. Returns an argparse-compatible namespace."""
    print_banner()
    console.print("[brand]interactive mode[/brand]\n")

    # 1. resolve input file (INPUT folder auto-detect, independent of config)
    input_dir = Path(__file__).resolve().parent / 'INPUT'
    input_files = sorted(input_dir.glob('*.json'), key=lambda f: f.stat().st_mtime, reverse=True) if input_dir.is_dir() else []
    valid_dirs = [d for d in config.get('search_dirs', []) if Path(d).is_dir()]

    input_path = None
    if len(input_files) == 1:
        input_path = str(input_files[0])
        console.print(f"  input: [muted]{input_files[0].name}[/muted]")
    elif len(input_files) > 1:
        console.print("  files in INPUT/:")
        for i, f in enumerate(input_files, 1):
            console.print(f"    {i}. {f.name}")
        console.print()
        pick = input(f"pick [1-{len(input_files)}] or [q] quit: ").strip().lower()
        if pick == 'q':
            sys.exit(0)
        try:
            idx = int(pick) - 1
            if 0 <= idx < len(input_files):
                input_path = str(input_files[idx])
        except ValueError:
            pass
        if not input_path:
            input_path = str(input_files[0])
            console.print(f"  [muted]using most recent: {input_files[0].name}[/muted]")
        else:
            console.print(f"  input: [muted]{Path(input_path).name}[/muted]")

    if not input_path:
        while True:
            input_path = input("input file: ").strip().strip('"').strip("'")
            if not input_path:
                continue
            if input_path.lower() == 'q':
                sys.exit(0)
            if Path(input_path).is_file():
                break
            console.print(f"  [error]file not found: {input_path}[/error]")

    # 2. search directories
    search_dirs = []
    invalid_dirs = [d for d in config.get('search_dirs', []) if not Path(d).is_dir()]
    for d in invalid_dirs:
        console.print(f"  [warn]config dir not found, skipping: {d}[/warn]")

    if len(valid_dirs) == 1:
        search_dirs = valid_dirs
        console.print(f"\nsearch dir: {valid_dirs[0]}")
    elif len(valid_dirs) > 1:
        console.print(f"\nsearch dirs (from {CONFIG_FILE_NAME}):")
        for i, d in enumerate(valid_dirs, 1):
            console.print(f"  {i}. {d}")
        console.print()
        choice = input("[a] search all  |  [1-{}] pick  |  [enter] all  |  [q] quit: ".format(len(valid_dirs))).strip().lower()
        if choice == 'q':
            sys.exit(0)
        elif choice == 'a' or choice == '':
            search_dirs = valid_dirs
        else:
            picks = []
            for part in choice.replace(',', ' ').split():
                try:
                    idx = int(part) - 1
                    if 0 <= idx < len(valid_dirs):
                        picks.append(valid_dirs[idx])
                except ValueError:
                    pass
            search_dirs = picks if picks else valid_dirs
    else:
        console.print("\nno search directories configured.")
        dir_input = input("enter a directory path (or press enter to skip): ").strip().strip('"').strip("'")
        if dir_input and Path(dir_input).is_dir():
            search_dirs = [dir_input]
            save_choice = input("save to config? [y/n]: ").strip().lower()
            if save_choice == 'y':
                config['search_dirs'] = [dir_input]
                save_config(config)
                console.print(f"  saved to {CONFIG_FILE_NAME}")
        elif dir_input:
            console.print("  [warn]directory not found, skipping filesystem search[/warn]")

    # 3. output toggles
    opts = {'report': True, 'dllist': True, 'playlist': True}
    console.print("\noutput options:")
    console.print(f"  \\[r] report        {'✓' if opts['report'] else '✗'}")
    console.print(f"  \\[d] download list {'✓' if opts['dllist'] else '✗'}")
    console.print(f"  \\[p] playlist      {'✓' if opts['playlist'] else '✗'}")
    console.print()
    toggle_input = input("[enter] run with defaults  |  [r/d/p] toggle  |  [q] quit: ").strip().lower()
    if toggle_input == 'q':
        sys.exit(0)
    for ch in toggle_input:
        if ch == 'r':
            opts['report'] = not opts['report']
        elif ch == 'd':
            opts['dllist'] = not opts['dllist']
        elif ch == 'p':
            opts['playlist'] = not opts['playlist']
    if toggle_input:
        console.print(f"  report: {'✓' if opts['report'] else '✗'}  |  download list: {'✓' if opts['dllist'] else '✗'}  |  playlist: {'✓' if opts['playlist'] else '✗'}")

    console.print()

    # return args-compatible namespace
    return argparse.Namespace(
        input=input_path,
        dir=None,
        score=80,
        debug=False,
        verbose=False,
        report=opts['report'],
        dllist=opts['dllist'],
        rebuild=False,
        index_info=False,
        playlist=opts['playlist'],
        _search_dirs=search_dirs,
    )


def main():
    # load config early for both paths
    config = load_config()
    check_terminal_width()

    # no args → interactive mode
    if len(sys.argv) == 1:
        try:
            args = interactive_mode(config)
        except (KeyboardInterrupt, EOFError):
            console.print()
            sys.exit(0)
        console.clear()
        print_banner()
        setup_logging(False)
    else:
        ap = argparse.ArgumentParser(description='seekr: match tracks in Rekordbox & filesystem')
        ap.add_argument('-i', '--input',   required=True,               help='JSON file with title & artist')
        ap.add_argument('-d', '--dir',     help='root dir to search (overrides config)')
        ap.add_argument('--score',         type=int, default=80,        help='min similarity 0-100')
        ap.add_argument('--debug',         action='store_true',         help='enable debug logging')
        ap.add_argument('--verbose',       action='store_true',         help='detailed output')
        ap.add_argument('--report',        action='store_true',         help='generate JSON report')
        ap.add_argument('--dllist',        action='store_true',         help='generate download-list of missing items (CSV)')
        ap.add_argument('--rebuild',       action='store_true',         help='force rebuild of file index')
        ap.add_argument('--index-info',    action='store_true',         help='show index stats and exit')
        ap.add_argument('--playlist',     nargs='?', const=True, default=False, metavar='NAME',
                                                                       help='generate rekordbox XML playlist of matched tracks (optional: playlist name)')
        args = ap.parse_args()
        print_banner()
        setup_logging(args.debug)
        args._search_dirs = None  # CLI uses args.dir / config fallback

    # load & normalize input, skip blank rows
    try:
        raw = json.load(open(args.input, encoding='utf-8'))
    except Exception as e:
        console.print(f"[error]input error: {e}[/error]")
        sys.exit(1)

    items = []
    for idx, row in enumerate(raw):
        rt = (row.get('title')  or '').strip()
        ra = (row.get('artist') or '').strip()
        ral = (row.get('album') or '').strip()
        t = norm(rt)
        a = norm(ra)
        al = norm(ral)
        if not (t or a):
            logger.debug(f"Skipping empty input row #{idx}")
            continue
        items.append({'title': t, 'artist': a, 'album': al, 'raw_artist': ra, 'raw_title': rt})

    # --- Rekordbox bootstrap + library read ---
    recs = []
    rb_error = None
    with LoadingDisplay() as loading:
        loading.begin_phase("rekordbox")

        with loading_step(loading, "loading rekordbox"):
            try:
                subprocess.run(
                    [sys.executable, '-m', 'pyrekordbox', 'install-sqlcipher'],
                    check=False,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.STDOUT,
                )
            except Exception:
                if args.debug:
                    logger.debug("SQLCipher install attempt failed (ignored)")

            try:
                _ = next(iter(Rekordbox6Database().get_content()), None)
                if args.debug:
                    logger.debug("Rekordbox key bootstrap succeeded")
            except Exception as e:
                loading.end_phase()
                console.print(f"[error]Rekordbox key bootstrap failed: {e}[/error]")
                sys.exit(1)

        with loading_step(loading, "reading rekordbox library") as step:
            try:
                db = Rekordbox6Database()

                # discover cloud storage root for resolving relative paths
                cloud_root = ''
                try:
                    import xml.etree.ElementTree as ET
                    settings_path = Path(os.environ.get('APPDATA', '')) / 'Pioneer' / 'rekordbox6' / 'rekordbox3.settings'
                    if settings_path.exists():
                        tree = ET.parse(settings_path)
                        for elem in tree.iter('VALUE'):
                            if elem.get('name') == 'DropboxSharingPath':
                                candidate = Path(elem.get('val', '')) / 'rekordbox'
                                if candidate.exists():
                                    cloud_root = str(candidate)
                                    if args.debug:
                                        logger.debug(f"Cloud root: {cloud_root}")
                                break
                except Exception:
                    pass

                for c in db.get_content(rb_local_deleted=0):
                    artist_obj = getattr(c, 'Artist', None)
                    fp = getattr(c, 'FolderPath', '') or ''
                    # resolve cloud relative paths to local absolute paths
                    if fp and (len(fp) < 3 or fp[1] != ':') and cloud_root:
                        resolved = os.path.normpath(cloud_root + fp)
                        if not os.path.exists(resolved) and fp.startswith('/rekordbox/'):
                            resolved = os.path.normpath(cloud_root + fp[len('/rekordbox'):])
                        if os.path.exists(resolved):
                            fp = resolved.replace('\\', '/')
                    recs.append({
                        'title': getattr(c, 'Title', '') or '',
                        'artist': getattr(artist_obj, 'Name', '') if artist_obj else '',
                        'folder_path': fp,
                    })
                step.result = f"{len(recs)} tracks"
            except Exception as e:
                step.result = "error"
                rb_error = e

        loading.end_phase()

    if rb_error:
        console.print(f"[error]Rekordbox error: {rb_error}[/error]")
        sys.exit(1)

    # precompute Rekordbox data for cdist-accelerated matching
    rb_pre = _precompute_rb(recs)

    # -- filesystem index setup --
    # resolve search directories: interactive sets _search_dirs, CLI uses --dir / config fallback
    search_dirs = []
    if args._search_dirs is not None:
        search_dirs = args._search_dirs
    elif args.dir:
        search_dirs = [args.dir]
    elif config['search_dirs']:
        for d in config['search_dirs']:
            if Path(d).is_dir():
                search_dirs.append(d)
            else:
                logger.warning(f"Config search dir not found, skipping: {d}")
        if search_dirs:
            console.print(f"using {len(search_dirs)} search dir(s) from config")

    # --index-info: show stats for first dir and exit (CLI only)
    if args.index_info and search_dirs:
        db_path = get_index_db_path(search_dirs[0])
        index_conn = init_index_db(db_path)
        cursor = index_conn.cursor()
        cursor.execute('SELECT value FROM index_meta WHERE key = ?', ('target_path',))
        row = cursor.fetchone()
        target = row['value'] if row else 'unknown'
        cursor.execute('SELECT value FROM index_meta WHERE key = ?', ('file_count',))
        row = cursor.fetchone()
        count = row['value'] if row else '0'
        cursor.execute('SELECT value FROM index_meta WHERE key = ?', ('built_at',))
        row = cursor.fetchone()
        built = row['value'] if row else 'never'
        cursor.execute('SELECT value FROM index_meta WHERE key = ?', ('updated_at',))
        row = cursor.fetchone()
        updated = row['value'] if row else 'never'
        info_table = Table(title="Index Info")
        info_table.add_column("property", style="bold")
        info_table.add_column("value")
        info_table.add_row("target", target)
        info_table.add_row("files", count)
        info_table.add_row("built", built)
        info_table.add_row("updated", updated)
        console.print(info_table)
        index_conn.close()
        sys.exit(0)

    # build/update indexes and preload data per search dir (separate to avoid file_id collisions)
    index_conns = []
    per_dir_index_data = []

    for search_dir in search_dirs:
        dir_label = Path(search_dir).name
        db_path = get_index_db_path(search_dir)
        conn = init_index_db(db_path)
        index_conns.append(conn)

        if args.rebuild or not validate_index(conn):
            # full rebuild with progress bar inside kiosk
            with LoadingDisplay() as loading:
                loading.begin_phase(f"index: {dir_label}")
                step_idx = loading.add_step(f"building index for {search_dir}")
                loading.set_progress(step_idx, 0, 1)
                count = build_index(conn, search_dir, show_progress=False,
                    progress_callback=lambda c, t: loading.set_progress(step_idx, c, t))
                loading.finish_step(step_idx, f"indexed {count} files")

                with loading_step(loading, "loading index") as step:
                    cursor = conn.cursor()
                    cursor.execute('SELECT * FROM files')
                    dir_files = [dict(row) for row in cursor.fetchall()]

                    cursor.execute('SELECT file_id, artist_token FROM artist_tokens WHERE source = ?', ('folder',))
                    dir_artist_tokens = {}
                    for row in cursor.fetchall():
                        dir_artist_tokens.setdefault(row['file_id'], []).append(row['artist_token'])

                    if dir_files:
                        files_with_id3 = [f for f in dir_files if f.get('id3_title_norm')]
                        idx_entry = {
                            'all_files': dir_files,
                            'files_with_id3': files_with_id3,
                            'has_files_without_id3': len(files_with_id3) < len(dir_files),
                            'artist_tokens_map': dir_artist_tokens,
                            'id3_pre': _precompute_id3(files_with_id3),
                            'fallback_pre': _precompute_fallback(dir_files, dir_artist_tokens),
                        }
                        per_dir_index_data.append(idx_entry)
                        step.result = f"{len(dir_files)} files"
                    else:
                        step.result = "empty"

                loading.end_phase()
        elif args._search_dirs is not None:
            # interactive mode: quick count gate + staleness prompt
            with LoadingDisplay() as loading:
                loading.begin_phase(f"index: {dir_label}")

                with loading_step(loading, f"checking {search_dir}") as step:
                    disk_count = quick_file_count(search_dir)
                    stored_count = get_stored_file_count(conn)
                    step.result = f"{disk_count} on disk, {stored_count} indexed"

                needs_deep_check = disk_count != stored_count
                age_hours = get_index_age_hours(conn)

                if not needs_deep_check and age_hours is not None and age_hours > 24:
                    age_str = f"{int(age_hours)}h" if age_hours < 48 else f"{int(age_hours / 24)}d"
                    loading.pause()
                    try:
                        answer = input(f"  index is {age_str} old. recheck for changes? [y/N]: ").strip().lower()
                        needs_deep_check = answer == 'y'
                    except (KeyboardInterrupt, EOFError):
                        needs_deep_check = False
                    loading.resume()

                if needs_deep_check:
                    step_idx = loading.add_step(f"scanning {search_dir} for changes")
                    loading.set_progress(step_idx, 0, 1)
                    added, updated, removed = incremental_update(conn, search_dir, show_progress=False,
                        progress_callback=lambda c, t: loading.set_progress(step_idx, c, t))
                    if added or updated or removed:
                        loading.finish_step(step_idx, f"+{added} ~{updated} -{removed}")
                    else:
                        loading.finish_step(step_idx, "no changes found")

                with loading_step(loading, "loading index") as step:
                    cursor = conn.cursor()
                    cursor.execute('SELECT * FROM files')
                    dir_files = [dict(row) for row in cursor.fetchall()]

                    cursor.execute('SELECT file_id, artist_token FROM artist_tokens WHERE source = ?', ('folder',))
                    dir_artist_tokens = {}
                    for row in cursor.fetchall():
                        dir_artist_tokens.setdefault(row['file_id'], []).append(row['artist_token'])

                    if dir_files:
                        files_with_id3 = [f for f in dir_files if f.get('id3_title_norm')]
                        idx_entry = {
                            'all_files': dir_files,
                            'files_with_id3': files_with_id3,
                            'has_files_without_id3': len(files_with_id3) < len(dir_files),
                            'artist_tokens_map': dir_artist_tokens,
                            'id3_pre': _precompute_id3(files_with_id3),
                            'fallback_pre': _precompute_fallback(dir_files, dir_artist_tokens),
                        }
                        per_dir_index_data.append(idx_entry)
                        step.result = f"{len(dir_files)} files"
                    else:
                        step.result = "empty"

                loading.end_phase()
        else:
            # CLI mode: incremental check + preload in one phase
            with LoadingDisplay() as loading:
                loading.begin_phase(f"index: {dir_label}")

                step_idx = loading.add_step(f"checking {search_dir}")
                loading.set_progress(step_idx, 0, 1)
                added, updated, removed = incremental_update(conn, search_dir, show_progress=False,
                    progress_callback=lambda c, t: loading.set_progress(step_idx, c, t))
                if added or updated or removed:
                    loading.finish_step(step_idx, f"+{added} ~{updated} -{removed}")
                else:
                    loading.finish_step(step_idx, "up to date")

                with loading_step(loading, "loading index") as step:
                    cursor = conn.cursor()
                    cursor.execute('SELECT * FROM files')
                    dir_files = [dict(row) for row in cursor.fetchall()]

                    cursor.execute('SELECT file_id, artist_token FROM artist_tokens WHERE source = ?', ('folder',))
                    dir_artist_tokens = {}
                    for row in cursor.fetchall():
                        dir_artist_tokens.setdefault(row['file_id'], []).append(row['artist_token'])

                    if dir_files:
                        files_with_id3 = [f for f in dir_files if f.get('id3_title_norm')]
                        idx_entry = {
                            'all_files': dir_files,
                            'files_with_id3': files_with_id3,
                            'has_files_without_id3': len(files_with_id3) < len(dir_files),
                            'artist_tokens_map': dir_artist_tokens,
                            'id3_pre': _precompute_id3(files_with_id3),
                            'fallback_pre': _precompute_fallback(dir_files, dir_artist_tokens),
                        }
                        per_dir_index_data.append(idx_entry)
                        step.result = f"{len(dir_files)} files"
                    else:
                        step.result = "empty"

                loading.end_phase()

    # process items
    results = []
    total = len(items)
    pl_label = Path(args.input).stem
    with LoadingDisplay() as loading:
        loading.begin_phase(f"matching: {pl_label}")
        step_idx = loading.add_step(f"matching {total} tracks")
        loading.set_progress(step_idx, 0, total)
        for i, row in enumerate(items):
            rb_hits = scan_rekordbox(rb_pre, row['title'], row['artist'], args.score)

            # search each dir's index independently, merge results deduped by path
            fs_hits_by_path = {}
            for idx_data in per_dir_index_data:
                for hit in search_index(idx_data, row['title'], row['artist'], row['album'], args.score):
                    existing = fs_hits_by_path.get(hit['path'])
                    if existing is None or hit['score'] > existing['score']:
                        fs_hits_by_path[hit['path']] = hit
            fs_hits = sorted(fs_hits_by_path.values(), key=lambda x: x['score'], reverse=True)
            results.append({
                'artist':     row['artist'],
                'title':      row['title'],
                'raw_artist': row['raw_artist'],
                'raw_title':  row['raw_title'],
                'rb_count':   len(rb_hits),
                'fs_count':   len(fs_hits),
                'rb_items':   rb_hits,
                'fs_items':   fs_hits
            })
            loading.set_progress(step_idx, i + 1, total)
        loading.finish_step(step_idx, f"{total} tracks")
        loading.end_phase()

    console.print()

    # summary counts
    rb_ct   = sum(r['rb_count'] > 0 for r in results)
    fs_ct   = sum(r['rb_count'] == 0 and r['fs_count'] > 0 for r in results)
    none_ct = sum(r['rb_count'] == 0 and r['fs_count'] == 0 for r in results)

    # print summary table
    summary_table = Table(title="Summary")
    summary_table.add_column("status", style="bold")
    summary_table.add_column("count", justify="right")
    summary_table.add_row("[status.found]match in rb[/status.found]", str(rb_ct))
    summary_table.add_row("[status.partial]match on fs[/status.partial]", str(fs_ct))
    summary_table.add_row("[status.missing]no match[/status.missing]", str(none_ct))
    console.print(summary_table)
    console.print(f"  [muted]{len(results)} tracks[/muted]")

    # non-verbose: artist-grouped breakdown of missing tracks
    if not args.verbose:
        missing = [r for r in results if r['rb_count'] == 0 and r['fs_count'] == 0]
        if missing:
            display_name = {}
            counts = Counter()
            for r in missing:
                key = r['artist']
                counts[key] += 1
                if key not in display_name:
                    display_name[key] = r['raw_artist'] or key
            console.print("\n[status.missing]no match[/status.missing]")
            for artist_key, count in counts.most_common():
                name = display_name[artist_key]
                console.print(f"  [muted]({count})[/muted] [status.missing]{name}[/status.missing]")
        console.print()

    # verbose output
    if args.verbose:
        detail_table = Table(title="Detailed Summary")
        detail_table.add_column("artist")
        detail_table.add_column("title")
        detail_table.add_column("rb", justify="right")
        detail_table.add_column("fs", justify="right")
        for r in results:
            style = "status.found" if r['rb_count'] > 0 else "status.partial" if r['fs_count'] > 0 else "status.missing"
            detail_table.add_row(
                f"[{style}]{r['artist']}[/{style}]",
                f"[{style}]{r['title']}[/{style}]",
                f"[{style}]{r['rb_count']}[/{style}]",
                f"[{style}]{r['fs_count']}[/{style}]",
            )
        console.print(detail_table)

        for r in results:
            term = f"{r['artist']} - {r['title']}".strip(' - ')
            if r['rb_count'] > 0:
                console.print(f"\n[info]\\[{term}][/info] Rekordbox matches ({r['rb_count']}):")
                for h in r['rb_items']:
                    console.print(f"  [muted]-[/muted] {h['item']} [muted](score {h['score']})[/muted]")
            if r['fs_count'] > 0:
                console.print(f"\n[info]\\[{term}][/info] Filesystem matches ({r['fs_count']}):")
                for h in r['fs_items']:
                    console.print(f"  [muted]-[/muted] {h['item']} [muted](score {h['score']}) at {h['path']}[/muted]")

    # download-list CSV
    # output directory: OUTPUT folder next to this script
    out_dir = Path(__file__).resolve().parent / 'OUTPUT'
    out_dir.mkdir(exist_ok=True)
    ts = datetime.now().strftime('%Y%m%d_%H%M%S')

    if args.dllist:
        dl = [
            {'fetched': False, 'artist': r['artist'], 'title': r['title']}
            for r in results
            if r['rb_count'] == 0 and r['fs_count'] == 0
        ]
        if dl:
            out = out_dir / f"{ts}_download-list.csv"
            with open(out, 'w', newline='', encoding='utf-8') as f:
                writer = csv.DictWriter(f, fieldnames=['fetched', 'artist', 'title'])
                writer.writeheader()
                for row in dl:
                    writer.writerow(row)
            console.print(f"\n[ok]download-list:[/ok]\n[muted]{out}[/muted]")

    # JSON report
    if args.report:
        out = out_dir / f"{ts}_report.json"
        with open(out, 'w', encoding='utf-8') as f:
            json.dump(results, f, indent=2)
        console.print(f"\n[ok]report:[/ok]\n[muted]{out}[/muted]")

    # rekordbox XML playlist
    if args.playlist:
        pl_name = args.playlist if isinstance(args.playlist, str) else f"seekr - {ts}"
        xml_path = out_dir / f"{ts}_playlist.xml"
        out_path, track_count = generate_playlist_xml(results, pl_name, xml_path)
        if out_path:
            console.print(f"\n[ok]playlist XML:[/ok]\n[muted]{out_path}[/muted]\n[muted]({track_count} tracks, playlist: \"{pl_name}\")[/muted]")
        else:
            console.print("[warn]no rekordbox matches to export as playlist[/warn]")

    # cleanup
    for conn in index_conns:
        conn.close()

    # pause so user can read output before terminal closes
    input("\nPress Enter to exit...")

if __name__ == '__main__':
    main()
