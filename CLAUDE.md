# DJ Library Sync (djsync)

Python CLI plus LaunchAgent: reads rekordbox 6 `master.db`, or a rekordbox XML export (rekordbox 5), and rewrites Traktor 4 `collection.nml` (cues, grids, playlists). One way, rekordbox to Traktor. Details: `README.md`.

No `Class:` line in the README yet (Jurek classifies).

## File map

- `djsync/cli.py`: commands (`status`, `restore`, `update`, `--dry-run`, `--force`), safety guards, logging.
- `djsync/rekordbox.py`: reads `master.db` snapshot and the ANLZ beatgrids (via pyrekordbox).
- `djsync/rekordbox_xml.py`: same interface as the snapshot, reads an XML export. Active only with `rekordbox_xml` or `--xml`.
- `djsync/traktor.py`: parses, merges and writes `collection.nml`, backups, atomic write.
- `djsync/config.py`: loads `config.toml`.
- `djsync/update.py`: daily release check, `djsync update`.
- `bin/djsync`: launcher, rebuilds a broken `.venv` itself.
- `config.toml`: settings. `com.jurekkrosta.djsync.plist`: LaunchAgent template. `install.sh`: venv, pyrekordbox, offers the agent.
- Runtime, gitignored: `backups/`, `logs/`, `state.json`, `.venv/`.

## Traps

- Never writes to rekordbox. Keep it that way: it reads a snapshot of `master.db`.
- Refuses to run while Traktor is open (it rewrites `collection.nml` on quit and loses the write) or while rekordbox is open; `--force` overrides both. Do not use `--force` casually.
- Traktor edits are overwritten on the next sync: rekordbox is the source of truth.
- Idempotent: two runs on unchanged data must give a byte-identical file; do not add timestamps or random ordering.
- `djsync` never writes the `FLAGS` attribute except via `analysis_lock`; analysis lock needs both `INFO FLAGS` bit 16 and `LOCK="1"`. Tracks without `AUDIO_ID` stay unlocked on purpose.
- "rekordbox database not found" after a rekordbox update: `.venv/bin/python -m pyrekordbox download-key`.
- A Homebrew Python upgrade breaks `.venv`; the launcher rebuilds it once.
- Running `djsync` for real touches the live Traktor collection: use `--dry-run` for tests.
- Energy: runs when rekordbox quits plus a 30 minute fallback; skips when the fingerprint is unchanged.

- XML source: stops when over half of the files are missing, otherwise wrong paths would empty the Traktor playlists.
- Hot cue numbers differ: the XML counts A-H as 0-7, `master.db` `Kind` skips 4 (A-C = 1-3, D-H = 5-9). `hotcue_index` handles the gap. Raise `MAPPING_VERSION` in `cli.py` when a fix changes what gets written.

## Verify

Unit tests (write only to temp folders): `.venv/bin/python -m unittest discover -s tests`. Live check: `~/Projects/apps/dj-library-sync/bin/djsync --dry-run` and `djsync status` (writes nothing; needs rekordbox and Traktor closed). Offline syntax check:

```
python3 -I -c "import ast,glob; [ast.parse(open(f).read()) for f in glob.glob('djsync/*.py')]"
```
