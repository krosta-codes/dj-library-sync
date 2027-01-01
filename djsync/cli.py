"""djsync: one-way rekordbox to Traktor 4 library sync."""
from __future__ import annotations

import argparse
import filecmp
import hashlib
import json
import logging
import os
import shlex
import subprocess
import sys
import tomllib
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

from .config import DEFAULT_CONFIG, Config
from .rekordbox import RekordboxSnapshot
from .rekordbox_xml import RekordboxXmlExport
from .traktor import SyncReport, TraktorCollection
from . import update

log = logging.getLogger("djsync")

# Raise it when a fix changes what is written, so an unchanged library syncs once more.
MAPPING_VERSION = 2

# "Traktor.app" in older versions, "Traktor Pro 4.app" today.
TRAKTOR_PROCESS = r"/Traktor[^/]*\.app/Contents/MacOS/Traktor"


def _running(pattern: str) -> bool:
    """True if a process matching `pattern` is running (excluding this script)."""
    result = subprocess.run(["pgrep", "-f", pattern], capture_output=True, text=True)
    # 1 means no match. Anything above means we do not know, which is not "closed".
    if result.returncode > 1:
        raise RuntimeError("could not check whether Traktor or rekordbox is open (pgrep failed)")
    return bool(result.stdout.strip())


def traktor_running() -> bool:
    return _running(TRAKTOR_PROCESS)


def rekordbox_running() -> bool:
    return _running(r"/rekordbox\.app/Contents/MacOS/rekordbox")


def notify(title: str, message: str) -> None:
    """macOS notification, so a background sync is not invisible."""
    try:
        subprocess.run(
            ["osascript", "-e",
             f'display notification {json.dumps(message, ensure_ascii=False)} '
             f'with title {json.dumps(title, ensure_ascii=False)}'],
            capture_output=True, timeout=10)
    except Exception:
        pass


def setup_logging(log_file: Path, verbose: bool) -> None:
    log_file.parent.mkdir(parents=True, exist_ok=True)
    log.setLevel(logging.DEBUG if verbose else logging.INFO)
    fmt = logging.Formatter("%(asctime)s  %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S")
    stream = logging.StreamHandler(sys.stdout)
    stream.setFormatter(fmt)
    stream.setLevel(logging.DEBUG if verbose else logging.INFO)
    log.addHandler(stream)
    handler = logging.FileHandler(log_file)
    handler.setFormatter(fmt)
    log.addHandler(handler)
    logging.getLogger("pyrekordbox").setLevel(logging.ERROR)


def fingerprint(cfg: Config) -> str:
    """Cheap change detector: size and mtime of the rekordbox files."""
    digest = hashlib.sha256(f"mapping {MAPPING_VERSION}".encode())
    if cfg.rekordbox_xml:
        if cfg.rekordbox_xml.exists():
            stat = cfg.rekordbox_xml.stat()
            # The map belongs to it: a corrected path has to trigger a new sync.
            digest.update(f"{cfg.rekordbox_xml}:{stat.st_size}:{stat.st_mtime_ns}:"
                          f"{sorted(cfg.path_map.items())}".encode())
        return digest.hexdigest()
    for suffix in ("", "-wal"):
        path = Path(str(cfg.rekordbox_db) + suffix)
        if path.exists():
            stat = path.stat()
            digest.update(f"{path.name}:{stat.st_size}:{stat.st_mtime_ns}".encode())
    return digest.hexdigest()


def load_state(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except Exception:
        return {}


def save_state(path: Path, state: dict) -> None:
    path.write_text(json.dumps(state, indent=2))


def alert(args: argparse.Namespace, state_file: Path, key: str, text: str) -> None:
    """Tell Jurek about a failed background run, once until it changes or a run works."""
    if not args.notify or args.dry_run:
        return
    state = load_state(state_file)
    if state.get("failure") == key:
        return
    notify("djsync failed", text)
    try:
        save_state(state_file, {**state, "failure": key, "problem": text})
    except OSError:
        pass


def run_sync(args: argparse.Namespace, cfg: Config) -> int:
    if cfg.traktor_nml is None:
        log.error("No Traktor collection.nml found under ~/Documents/Native Instruments. "
                  "Nothing written. Open Traktor once, or set traktor_nml in config.toml.")
        alert(args, cfg.state_file, "no-collection",
              "No Traktor collection.nml found. Open Traktor once or set traktor_nml.")
        return 2
    if not cfg.source.exists():
        if cfg.rekordbox_xml:
            log.error("rekordbox XML not found at %s. Nothing written. Export it again "
                      "or correct rekordbox_xml in config.toml.", cfg.source)
        else:
            log.error("rekordbox database not found at %s. On rekordbox 5, export the "
                      "collection as XML and set rekordbox_xml in config.toml.", cfg.source)
        alert(args, cfg.state_file, "no-source",
              "The rekordbox library was not found. Run djsync status.")
        return 2

    if traktor_running() and not args.force:
        # Traktor holds the collection in memory and rewrites it on quit, so a
        # write now would be silently thrown away.
        log.info("Traktor is running, skipping. Nothing written. Quit Traktor and sync again.")
        return 0
    # An XML export is a finished file, rekordbox may stay open.
    if not cfg.rekordbox_xml and rekordbox_running() and not args.force:
        log.info("rekordbox is running, skipping so we never read a half-written database. "
                 "Nothing written. Quit rekordbox and sync again.")
        return 0

    state = load_state(cfg.state_file)
    current = fingerprint(cfg)
    if not args.dry_run and not args.force and state.get("fingerprint") == current:
        log.info("rekordbox library unchanged since %s, nothing to do.",
                 state.get("last_sync", "last run"))
        if state.pop("failure", None):
            state.pop("problem", None)
            save_state(cfg.state_file, state)
        return 0

    report = SyncReport()
    log.info("Reading rekordbox library from %s ...", cfg.source)
    library = RekordboxXmlExport(cfg.rekordbox_xml, cfg.path_map) if cfg.rekordbox_xml \
        else RekordboxSnapshot(cfg.rekordbox_db)
    with library as snapshot:
        tracks = snapshot.tracks(cfg.include_roots)
        playlists = snapshot.playlists(cfg.skip_playlists, cfg.skip_playlist_prefixes) \
            if cfg.sync_playlists else []
    log.info("  %d tracks, %d root playlist nodes", len(tracks), len(playlists))

    if cfg.rekordbox_xml:
        # Wrong paths would leave every playlist empty in Traktor, so stop first.
        missing = [t.path for t in tracks if not t.path.exists()]
        if not tracks:
            log.error("The XML has no tracks%s. Nothing written. Export the collection again.",
                      " under include_roots" if cfg.include_roots else "")
            alert(args, cfg.state_file, "xml-empty", "The rekordbox XML has no tracks.")
            return 2
        if len(missing) * 2 > len(tracks) and not args.force:
            log.error("%d of %d files in the XML are not on this Mac%s. Nothing written. "
                      "If the export comes from another computer, set [paths.map] in config.toml.",
                      len(missing), len(tracks), f", for example {missing[0]}")
            alert(args, cfg.state_file, "xml-paths",
                  "Most files in the rekordbox XML are not on this Mac. See djsync.log.")
            return 2

    collection = TraktorCollection(cfg.traktor_nml, cfg.volume)
    log.info("Traktor collection has %d entries before sync",
             len(collection.collection.findall("ENTRY")))

    collection.merge_tracks(tracks, cfg, report)
    if cfg.sync_playlists:
        collection.rebuild_playlists(playlists, report, cfg.playlist_renames)

    log.info("%s: %s", "Dry run, a sync would report" if args.dry_run else "Result",
             report.summary())
    if report.playlist_tracks_missing:
        log.info("  %d playlist entries skipped (track not in the Traktor collection)",
                 report.playlist_tracks_missing)

    if args.dry_run:
        log.info("Dry run, nothing written to %s", cfg.traktor_nml)
        return 0

    # Reading takes a while, so Traktor may have been opened in the meantime.
    if traktor_running() and not args.force:
        log.info("Traktor was opened during the sync, skipping. Nothing written. "
                 "Quit Traktor and sync again.")
        return 0

    backup = collection.save(cfg.backup_dir, cfg.backups)
    args.written = True
    if backup and filecmp.cmp(backup, cfg.traktor_nml, shallow=False):
        log.info("Nothing changed: %s is the same as before.", cfg.traktor_nml)
    else:
        log.info("Wrote %s", cfg.traktor_nml)
    if backup:
        log.info("Backup: %s", backup)
    if args.notify and (report.added or report.updated or report.removed):
        notify("rekordbox to Traktor",
               f"{report.added} added, {report.updated} updated, {report.playlists} playlists"
               + (f", {report.removed} removed" if report.removed else ""))

    save_state(cfg.state_file, {
        "fingerprint": current,
        "last_sync": datetime.now().isoformat(timespec="seconds"),
        "tracks": len(tracks),
        "report": report.__dict__,
    })
    return 0


def run_status(cfg: Config) -> int:
    def is_open(check) -> object:
        try:
            return check()
        except (OSError, RuntimeError):
            return "Not available"

    state = load_state(cfg.state_file)
    unreadable = not state and cfg.state_file.exists()
    nml = cfg.traktor_nml
    print(f"rekordbox {'xml' if cfg.rekordbox_xml else 'db '}  : {cfg.source} "
          f"({'found' if cfg.source.exists() else 'MISSING'})")
    traktor = "NOT FOUND" if nml is None else f"{nml} ({'found' if nml.exists() else 'MISSING'})"
    print(f"Traktor nml    : {traktor}")
    print(f"Boot volume    : {cfg.volume}")
    print(f"rekordbox open : {is_open(rekordbox_running)}")
    print(f"Traktor open   : {is_open(traktor_running)}")
    print(f"Last sync      : "
          f"{'Not available (state.json is unreadable)' if unreadable else state.get('last_sync', 'never')}")
    if state.get("report"):
        try:
            print(f"Last result    : {SyncReport(**state['report']).summary()}")
        except TypeError:
            print(f"Last result    : {state['report']}")
    if state.get("problem"):
        print(f"Last problem   : {state['problem']}")
    if unreadable or not cfg.source.exists():
        print("Changes pending: Not available")
    else:
        print(f"Changes pending: {state.get('fingerprint') != fingerprint(cfg)}")
    backups = sorted(cfg.backup_dir.glob("collection-*.nml"))
    print(f"Backups        : {len(backups)}"
          + (f" (newest {backups[-1].name})" if backups else ""))
    return 0


def run_restore(args: argparse.Namespace, cfg: Config) -> int:
    backups = sorted(cfg.backup_dir.glob("collection-*.nml"))
    if not args.file and not backups:
        print("No backups found, nothing restored.")
        return 2
    source = Path(args.file).expanduser() if args.file else backups[-1]
    if not source.is_file():
        print(f"No such backup: {source}. Nothing restored. Backups are in {cfg.backup_dir}")
        return 2
    target = cfg.traktor_nml
    if target is None:
        print("No Traktor collection.nml found, nothing restored. Set traktor_nml in config.toml.")
        return 2
    try:
        if ET.parse(source).getroot().tag != "NML":
            raise ET.ParseError("not a collection")
    except ET.ParseError:
        print(f"{source} is not a complete Traktor collection. Nothing restored.")
        return 2
    try:
        if traktor_running():
            print("Traktor is running. Nothing restored. Quit it first, or the restore is discarded.")
            return 1
        data = source.read_bytes()
        current = target.read_bytes() if target.exists() else None
        if data == current:
            print(f"Nothing changed: {target} is already the same as {source.name}. "
                  f"For an older one use --file, backups are in {cfg.backup_dir}")
            return 0
        if args.dry_run:
            print(f"Dry run, nothing written. Would replace {target} with {source}")
            return 0
        saved = None
        if current is not None:
            # Not "collection-*", so a second restore does not pick it as the newest backup.
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            saved = cfg.backup_dir / f"before-restore-{stamp}.nml"
            cfg.backup_dir.mkdir(parents=True, exist_ok=True)
            saved.write_bytes(current)
        tmp = target.with_suffix(".nml.djsync-tmp")
        tmp.write_bytes(data)
        os.replace(tmp, target)
        if target.read_bytes() != data:
            raise OSError("the file read back differs from the backup")
    except (OSError, RuntimeError) as exc:
        print(f"Restore failed: {exc}. Check {target} before you open Traktor.")
        return 1
    print(f"Restored {source.name} to {target}")
    if saved:
        print(f"The replaced file is kept. Undo: djsync restore --file {shlex.quote(str(saved))}")
    print("The next change in rekordbox syncs again and replaces the restored file.")
    return 0


def announce_update(args: argparse.Namespace) -> None:
    """Once a day at most: one stderr line in a terminal, one notification per version in the background."""
    tag = update.daily_check()
    if not tag:
        return
    if sys.stderr.isatty():
        print(f"djsync {tag} is out (you have {update.current_version()}). Run: djsync update", file=sys.stderr)
    elif args.notify and not update.already_notified(tag):
        notify("djsync update", f"{tag} is out. Run: djsync update")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="djsync", description="Sync the rekordbox library and playlists into Traktor 4.")
    parser.add_argument("command", nargs="?", default="sync",
                        choices=["sync", "status", "restore", "update"])
    parser.add_argument("--dry-run", action="store_true",
                        help="report what would change, write nothing")
    parser.add_argument("--force", action="store_true",
                        help="sync even if unchanged or an app is open (unsafe with Traktor open)")
    parser.add_argument("--xml", type=Path, metavar="FILE",
                        help="read this rekordbox XML export instead of the configured source")
    parser.add_argument("--file", help="restore: a specific backup file")
    parser.add_argument("--config", type=Path, help="path to config.toml")
    parser.add_argument("--notify", action="store_true",
                        help="post a macOS notification when something changed")
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument("--version", action="version", version=f"djsync {update.current_version()}")
    args = parser.parse_args(argv)
    args.written = False
    if args.file and args.command != "restore":
        parser.error("--file only works with restore, for example: djsync restore --file BACKUP")
    if args.dry_run and args.command == "update":
        parser.error("update has no dry run. Nothing was updated.")
    if args.config and not args.config.is_file():
        parser.error(f"config file not found: {args.config}")

    if args.command == "update":
        return update.run_update()

    try:
        cfg = Config.load(args.config)
    except tomllib.TOMLDecodeError as exc:
        path = args.config or DEFAULT_CONFIG
        text = f"{path.name} is not valid ({exc}). Nothing written."
        print(f"djsync: {text} Fix {path}", file=sys.stderr)
        alert(args, Config.state_file, "config", text)
        return 2
    if args.xml:
        cfg.rekordbox_xml = args.xml.expanduser().resolve()
    setup_logging(cfg.log_file, args.verbose)

    announce_update(args)
    if args.command == "status":
        return run_status(cfg)
    if args.command == "restore":
        return run_restore(args, cfg)
    def kept() -> str:
        return "collection.nml was written." if args.written else "collection.nml was not changed."

    try:
        return run_sync(args, cfg)
    except KeyboardInterrupt:
        log.info("Stopped. %s", kept())
        return 130
    except ET.ParseError as exc:
        log.error("Sync failed: cannot read %s (%s). %s djsync restore brings back the "
                  "newest backup.", cfg.traktor_nml, exc, kept())
        log.debug("details", exc_info=True)
        failed = exc
    except ValueError as exc:
        log.error("Sync failed: %s %s", exc, kept())
        log.debug("details", exc_info=True)
        failed = exc
    except Exception as exc:
        log.exception("Sync failed. %s", kept())
        failed = exc
    alert(args, cfg.state_file, type(failed).__name__,
          f"Sync failed, {kept()} Details in {cfg.log_file}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
