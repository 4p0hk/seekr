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
import re
import sqlite3
import hashlib
import subprocess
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
        print(f"[seekr] initializing, app will relaunch and load shortly…")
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
required = ['rapidfuzz', 'pyrekordbox', 'tabulate', 'colorama', 'tqdm', 'tinytag']
missing = [m for m in required if importlib.util.find_spec(m) is None]
if missing:
    print(f"Missing dependencies: {', '.join(missing)}")
    print(f"Install with: pip install {' '.join(missing)}")
    sys.exit(1)

# core imports
from rapidfuzz import fuzz
from pyrekordbox import Rekordbox6Database
from tabulate import tabulate
from colorama import Fore, Style, init as colorama_init
from tqdm import tqdm
from tinytag import TinyTag

# initialize colorama
colorama_init(autoreset=True)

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

def ensure_index_dir():
    """Create the index directory in the script's directory if it doesn't exist."""
    script_dir = Path(__file__).parent
    index_dir = script_dir / INDEX_DIR_NAME
    index_dir.mkdir(exist_ok=True)
    return index_dir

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

def build_index(conn, target_path, show_progress=True):
    """
    Build or rebuild the file index for a target directory.
    Scans all audio files, reads ID3 tags, and populates the database.
    """
    cursor = conn.cursor()
    target = Path(target_path).resolve()

    # clear existing data
    cursor.execute('DELETE FROM artist_tokens')
    cursor.execute('DELETE FROM files')

    # collect audio files
    all_files = [f for f in target.rglob('*') if f.suffix.lower() in AUDIO_EXTENSIONS]

    iterator = tqdm(all_files, desc='Building index', unit='file') if show_progress else all_files

    for file_path in iterator:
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

def incremental_update(conn, target_path, show_progress=True):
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

    iterator = tqdm(to_process, desc='Updating index', unit='file') if show_progress and to_process else to_process

    for file_path, action in iterator:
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

def search_index_id3(files_with_id3, title, artist, album, score_cut):
    """
    Tier 1 search: match against ID3 tags (in-memory).
    Returns list of matches with scores and metadata.
    """
    results = []
    input_artists = split_artists(artist) if artist else ['']

    for row in files_with_id3:
        best_score = 0
        id3_title_norm = row['id3_title_norm'] or ''
        id3_artist_norm = row['id3_artist_norm'] or ''
        id3_album_norm = row['id3_album_norm'] or ''
        db_artists = split_artists(id3_artist_norm) if id3_artist_norm else ['']

        # score based on available fields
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

def search_index_fallback(all_files, artist_tokens_map, title, artist, score_cut, exclude_paths=None):
    """
    Tier 2 search: match against filename and folder tokens (in-memory).
    Used when ID3 tags are missing or didn't match.
    """
    results = []
    exclude = exclude_paths or set()
    input_artists = split_artists(artist) if artist else ['']

    for row in all_files:
        if row['abs_path'] in exclude:
            continue

        best_score = 0
        stem_norm = row['stem_norm'] or ''

        # get folder artist tokens from preloaded map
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

def search_index(index_data, title, artist, album, score_cut):
    """
    Search the index using both tiers (in-memory).
    Returns combined results sorted by score, with match_source indicating tier.
    Skips tier 2 if all indexed files have ID3 tags.
    """
    # tier 1: ID3 matching
    id3_results = search_index_id3(index_data['files_with_id3'], title, artist, album, score_cut)

    if not index_data['has_files_without_id3']:
        # all files have ID3 tags, skip fallback
        return sorted(id3_results, key=lambda x: x['score'], reverse=True)

    # tier 2: filename fallback (exclude paths already matched by ID3)
    matched_paths = {r['path'] for r in id3_results}
    fallback_results = search_index_fallback(
        index_data['all_files'],
        index_data['artist_tokens_map'],
        title, artist, score_cut, matched_paths
    )

    # combine and sort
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
        logger.debug(Fore.YELLOW + 'debug mode enabled')


def scan_rekordbox(contents, title, artist, score_cut):
    """
    Search the Rekordbox DB for matches to title and/or artist.
    Splits multi-artist entries and picks the best score.
    contents: list of dicts with 'title' and 'artist' keys
    """
    results = []
    input_artists = split_artists(artist) if artist else ['']
    for c in contents:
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
                'item': f"{raw_artist} - {raw_title}"
            })

    return sorted(results, key=lambda x: x['score'], reverse=True)

def main():
    ap = argparse.ArgumentParser(description='seekr: match tracks in Rekordbox & filesystem')
    ap.add_argument('-i', '--input',   required=True,               help='JSON file with title & artist')
    ap.add_argument('-d', '--dir',     help='root dir to search')
    ap.add_argument('--score',         type=int, default=80,        help='min similarity 0-100')
    ap.add_argument('--debug',         action='store_true',         help='enable debug logging')
    ap.add_argument('--verbose',       action='store_true',         help='detailed output')
    ap.add_argument('--report',        action='store_true',         help='generate JSON report')
    ap.add_argument('--dllist',        action='store_true',         help='generate download-list of missing items (CSV)')
    ap.add_argument('--rebuild',       action='store_true',         help='force rebuild of file index')
    ap.add_argument('--index-info',    action='store_true',         help='show index stats and exit')
    args = ap.parse_args()
    setup_logging(args.debug)

    # load & normalize input, skip blank rows
    try:
        raw = json.load(open(args.input, encoding='utf-8'))
    except Exception as e:
        logger.error(Fore.RED + f"input error: {e}")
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
        items.append({'title': t, 'artist': a, 'album': al})

    # --- Rekordbox bootstrap: SQLCipher install (ignore errors) + silent key grab ---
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
            logger.debug(Fore.YELLOW + "Rekordbox key bootstrap succeeded" + Style.RESET_ALL)
    except Exception as e:
        logger.error(Fore.RED + f"Rekordbox key bootstrap failed: {e}")
        sys.exit(1)

    # load rekordbox DB - extract data while session is active to avoid lazy load issues
    try:
        recs = []
        for c in Rekordbox6Database().get_content():
            artist_obj = getattr(c, 'Artist', None)
            recs.append({
                'title': getattr(c, 'Title', '') or '',
                'artist': getattr(artist_obj, 'Name', '') if artist_obj else '',
            })
    except Exception as e:
        logger.error(Fore.RED + f"Rekordbox error: {e}")
        sys.exit(1)

    # -- filesystem index setup --
    index_conn = None
    if args.dir:
        db_path = get_index_db_path(args.dir)
        index_conn = init_index_db(db_path)

        # --index-info: show stats and exit
        if args.index_info:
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
            print(f"Index info:")
            print(f"  target:  {target}")
            print(f"  files:   {count}")
            print(f"  built:   {built}")
            print(f"  updated: {updated}")
            index_conn.close()
            sys.exit(0)

        # build or update index
        if args.rebuild or not validate_index(index_conn):
            logger.info("Building file index...")
            count = build_index(index_conn, args.dir)
            logger.info(f"Indexed {count} audio files")
        else:
            added, updated, removed = incremental_update(index_conn, args.dir)
            if added or updated or removed:
                logger.info(f"Index updated: +{added} ~{updated} -{removed}")

    # preload index data for fast in-memory search
    index_data = None
    if index_conn:
        cursor = index_conn.cursor()
        cursor.execute('SELECT * FROM files')
        all_files = [dict(row) for row in cursor.fetchall()]
        files_with_id3 = [f for f in all_files if f.get('id3_title_norm')]
        has_files_without_id3 = len(files_with_id3) < len(all_files)

        cursor.execute('SELECT file_id, artist_token FROM artist_tokens WHERE source = ?', ('folder',))
        artist_tokens_map = {}
        for row in cursor.fetchall():
            artist_tokens_map.setdefault(row['file_id'], []).append(row['artist_token'])

        index_data = {
            'all_files': all_files,
            'files_with_id3': files_with_id3,
            'has_files_without_id3': has_files_without_id3,
            'artist_tokens_map': artist_tokens_map,
        }
        logger.info(f"Loaded {len(all_files)} files into memory for search")

    # process items
    results = []
    for row in tqdm(items, desc='Processing items', unit='item'):
        rb_hits = scan_rekordbox(recs, row['title'], row['artist'], args.score)
        if index_data:
            fs_hits = search_index(index_data, row['title'], row['artist'], row['album'], args.score)
        else:
            fs_hits = []
        results.append({
            'artist':   row['artist'],
            'title':    row['title'],
            'rb_count': len(rb_hits),
            'fs_count': len(fs_hits),
            'rb_items': rb_hits,
            'fs_items': fs_hits
        })

    # summary counts
    rb_ct   = sum(r['rb_count'] > 0 for r in results)
    fs_ct   = sum(r['rb_count'] == 0 and r['fs_count'] > 0 for r in results)
    none_ct = sum(r['rb_count'] == 0 and r['fs_count'] == 0 for r in results)

    # print summary table
    print('\nSummary:')
    summary = [
        [Fore.GREEN + 'match in rb' + Style.RESET_ALL, rb_ct],
        [Fore.YELLOW + 'match on fs' + Style.RESET_ALL, fs_ct],
        [Fore.RED + 'no match'       + Style.RESET_ALL, none_ct]
    ]
    print(tabulate(summary, ['status', 'count'], tablefmt='grid'))

    # non-verbose: list no-match
    if not args.verbose:
        missing = [
            f"{r['artist']} - {r['title']}"
            for r in results
            if r['rb_count'] == 0 and r['fs_count'] == 0
        ]
        if missing:
            header = 'no match'
            print(f"\n{header}")
            print('-' * len(header))
            for m in missing:
                print(m)
            print('-' * len(header))
            print()

    # verbose output
    if args.verbose:
        print('\nDetailed summary:')
        rows = []
        for r in results:
            col = (
                Fore.GREEN if r['rb_count'] > 0
                else Fore.YELLOW if r['fs_count'] > 0
                else Fore.RED
            )
            rows.append([
                col + r['artist'] + Style.RESET_ALL,
                col + r['title']  + Style.RESET_ALL,
                col + str(r['rb_count']) + Style.RESET_ALL,
                col + str(r['fs_count']) + Style.RESET_ALL
            ])
        print(tabulate(rows, ['artist', 'title', 'rb_count', 'fs_count'], tablefmt='grid'))

        for r in results:
            term = f"{r['artist']} - {r['title']}`".strip(' - ')
            if r['rb_count'] > 0:
                print(f"\n[{term}] Rekordbox matches ({r['rb_count']}):")
                for h in r['rb_items']:
                    print(f"  - {h['item']} (score {h['score']})")
            if r['fs_count'] > 0:
                print(f"\n[{term}] Filesystem matches ({r['fs_count']}):")
                for h in r['fs_items']:
                    print(f"  - {h['item']} (score {h['score']}) at {h['path']}")

    # download-list CSV
    if args.dllist:
        dl = [
            {'fetched': False, 'artist': r['artist'], 'title': r['title']}
            for r in results
            if r['rb_count'] == 0 and r['fs_count'] == 0
        ]
        if dl:
            ts = datetime.now().strftime('%Y%m%d_%H%M%S')
            out = f"{ts}_download-list.csv"
            with open(out, 'w', newline='', encoding='utf-8') as f:
                writer = csv.DictWriter(f, fieldnames=['fetched', 'artist', 'title'])
                writer.writeheader()
                for row in dl:
                    writer.writerow(row)
            logger.info(Fore.GREEN + f"download-list: {out}")

    # JSON report
    if args.report:
        ts = datetime.now().strftime('%Y%m%d_%H%M%S')
        out = f"{ts}_report.json"
        with open(out, 'w', encoding='utf-8') as f:
            json.dump(results, f, indent=2)
        logger.info(Fore.GREEN + f"report: {out}")

    # cleanup
    if index_conn:
        index_conn.close()

    # pause so user can read output before terminal closes
    input("\nPress Enter to exit...")

if __name__ == '__main__':
    main()
