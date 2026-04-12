# rekordbox import

how to get seekr's playlist XML into rekordbox.

## generate the playlist

run seekr with `--playlist`:
```
python seekr.py -i tracks.json -d Z:\media\audio\music --score 80 --playlist
```

optionally name it:
```
python seekr.py -i tracks.json -d Z:\media\audio\music --score 80 --playlist "my set"
```

the XML is saved to `OUTPUT/` next to seekr.py — this folder is in your seekr install directory (`~/seekr` default).

## import into rekordbox

> if you don't see "rekordbox xml" in the sidebar: Preferences > View > Layout > check "rekordbox xml"

1. open rekordbox > **Preferences** > **Advanced** > **Database**
2. under "rekordbox xml", click **Browse** next to "Imported Library"
3. select the generated `*_playlist.xml` file
4. in the sidebar, expand **rekordbox xml** — your playlist appears here

<p align="center">
  <img src="../img/rekordbox-import.png" alt="rekordbox sidebar showing imported seekr playlist" width="500"/>
</p>

5. right-click the playlist > **Import To Collection**
6. tracks appear in your collection with full metadata (BPM, key, duration, etc.)

## what gets exported

- only tracks that matched in your rekordbox library are included
- tracks need a valid local file path — cloud-synced tracks are resolved automatically if rekordbox uses Dropbox for cloud storage
- tracks with no local path (streaming-only, other devices) are skipped with a console warning

## limitations

- rekordbox's "xml view" shows tracks without metadata — this is normal. metadata populates after importing to collection.
- if a track already exists in your collection, rekordbox won't update its metadata from the XML (known rekordbox behavior since v5.6.1)
- seekr sets only the file Location — rekordbox reads BPM, key, waveform, etc. from the actual file on import
