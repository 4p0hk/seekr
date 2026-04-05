# matching explained

how seekr decides whether a track is a match, and how to tune it.

## normalization

before comparing anything, seekr normalizes both your input and library data:

1. **lowercase** everything
2. **strip "original mix"** — removes `(original mix)`, `original mix`, `(orig mix)`, `orig mix`
3. **strip features** — removes `ft.`, `feat.` annotations in all common formats: `(ft. X)`, `, feat. X`, etc.

so `"Track Name (Original Mix) ft. DJ X"` becomes `"track name"` for matching purposes.

## artist splitting

multi-artist strings are split on these delimiters: `,` `&` `/` `;` and the word `and`

each artist combination is scored independently — the best score wins. this means `"Artist A & Artist B"` in your playlist will still match `"Artist A"` in your library.

## two-tier search

seekr searches your music folder in two tiers:

**tier 1 — ID3 tags** (primary)
matches against the title, artist, and album stored in each file's ID3 metadata. this is the most accurate method.

**tier 2 — filename/folder** (fallback)
matches against the filename and folder names in the file path. only used when files lack ID3 tags. if all your files have ID3 tags, tier 2 is skipped entirely.

rekordbox is always searched separately using the same scoring logic as tier 1.

## how scores work

seekr uses `rapidfuzz.fuzz.token_set_ratio` which:
- splits strings into word tokens
- compares the overlap between token sets
- returns 0-100 (100 = exact match)

for title + artist matching, seekr combines them as `title::artist` and scores the combined string. when album data is available on both sides, the score becomes:

```
final = (title_artist_score * 2 + album_score) // 3
```

album acts as a tiebreaker, not a gate — it can boost or lower the score slightly but title + artist carry most of the weight.

## tuning --score

the `--score` threshold (default 80) filters which matches are kept. practical ranges:

| threshold | behavior |
|-----------|----------|
| 90+ | strict — only near-exact matches. risk: misses tracks with slight naming differences |
| **80** | **balanced (default)** — good match confidence with reasonable tolerance |
| 70 | loose — catches more but introduces some false positives |
| 60 | noisy — lots of results, many incorrect |

**tip:** run the same playlist at 80 and 70 with [`--verbose`](understanding-output.md) and compare. the difference shows you exactly what the lower threshold gains and what noise it adds.

## common mismatches

tracks that exist in your library but score below threshold:

| scenario | why it happens |
|----------|---------------|
| symbols in titles | `&`, `'`, special characters differ between sources |
| remix names | remix info in filename but not in ID3 tags (or vice versa) |
| "radio edit" vs "album version" | different version names lower the token overlap |
| transliterations | accented or non-latin characters rendered differently |
| multi-artist collabs | complex artist fields with many names fragment the score |

when in doubt, check [`--verbose`](understanding-output.md) output to see exactly what seekr compared and what score it got. borderline matches (scores in the 70-79 range at default threshold) are worth manually verifying.
