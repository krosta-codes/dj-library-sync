# rekordbox XML as a second source

## Goal and done

As a DJ on rekordbox 5 (or any version that exports XML) I sync my collection to Traktor from "Export Collection in xml format".

- `rekordbox_xml` in `config.toml` or `--xml FILE` makes the XML the source. Without it nothing changes: `master.db` is read as before.
- Tracks, cues, loops, beatgrids, ratings, keys and playlists arrive like they do from `master.db`.
- An export from another computer works through `[paths.map]` (for example `C:/Users/...` to a Mac folder).
- A wrong or unmapped export never empties the Traktor playlists: the sync stops when more than half of the files are missing, unless `--force`.

## Read first

`CLAUDE.md` (traps), `djsync/rekordbox.py` (Track, Cue, Playlist model), `djsync/cli.py` `run_sync`.
XML format: https://pyrekordbox.readthedocs.io/en/stable/formats/xml.html

## Tasks

1. `djsync/rekordbox_xml.py`: reader with the same `tracks()` and `playlists()` as `RekordboxSnapshot`, standard library only.
2. `djsync/config.py`, `config.toml`: `rekordbox_xml`, `[paths.map]`.
3. `djsync/cli.py`: `--xml`, source choice, fingerprint per source, missing files guard, status.
4. `install.sh`, plist: the agent watches the configured source.
5. `tests/test_rekordbox_xml.py`, README, CLAUDE.md.

## Checkpoints

1. Reader, config, CLI: tests green, `master.db` dry run identical to the baseline.
2. Real data: Jurek's rekordbox 6 XML against `master.db`, then a real write into a copy of `collection.nml`.
3. rekordbox 5 export from the PC, then VERSION 1.1.0 and release.

## How to run it

One session in the main window, the files depend on each other. Never write to the live `collection.nml` in tests.

## Proof

`python3 -m unittest discover -s tests` (standard library), `bin/djsync --dry-run`, `bin/djsync --dry-run --xml FILE`.

## Progress

- Baseline 2026-12-27: 1,936 tracks, 0 added, 0 updated, 1,925 unchanged, 184 playlists, 11 files missing.
- CP1 done: 10 tests green, 4 mutations caught, `master.db` dry run same as the baseline.
- CP2 done with a rekordbox 6.8.6 XML from January: compared with `master.db` by file name, 1,483 of 1,509 beatgrids equal. In 26 the stored beats differ from the export. Written into a copy of `collection.nml`: second run unchanged, forced run byte-identical, live files untouched.
- CP3 open: needs an XML exported by rekordbox 5.8.7 on the PC. Then push, VERSION 1.1.0, release, and remove the "not tested" line from the README.
- Found on the way, not fixed: `rekordbox.py` `_cues` puts hot cues D-H one pad too far right, because `Kind` skips 4 (30 of 30 shared cues agree). 26 tracks in the library.
- 2026-12-27: Mac runs rekordbox 6.8.8, `master.db` dry run unchanged. PC has 6.8.8 next to 5.8.7. CP3 still needs a rekordbox 5 export.
- 2026-12-27: 1.0.1 released (hot cue pads, Traktor Pro 4 guard) and merged into the local `main` with the XML work. Live sync corrected 26 tracks. CP3 blocked: rekordbox 5.8.7 stops at startup on the PC ("Unexpected application error", twice).
- 2026-12-27: 1.1.0 released on Jurek's decision, marked as not tested with a rekordbox 5 export.
