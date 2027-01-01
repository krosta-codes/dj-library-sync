import contextlib
import io
import os
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from djsync import cli, update
from djsync.config import Config
from tests.test_rekordbox_xml import TRACK, Sync, export

NML = b'<?xml version="1.0" encoding="UTF-8"?><NML VERSION="20"><COLLECTION ENTRIES="0" /></NML>'
OLD = NML.replace(b'"20"', b'"19"')


class Command(Sync):
    """The real command against invented files. Reuses the Sync setup only."""

    def setUp(self):
        super().setUp()
        self.notes = []
        patcher = mock.patch("djsync.cli.notify", lambda *a: self.notes.append(a))
        patcher.start()
        self.addCleanup(patcher.stop)

    def out(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(out):
            try:
                code = cli.main(list(args))
            except SystemExit as exc:
                code = exc.code
        self.tearDown()  # drop the log handlers bound to this buffer
        return code, out.getvalue()

    def good_export(self):
        (self.music / "a.mp3").write_bytes(b"x")
        location = f'"file://localhost{self.music}/a.mp3"'
        return str(self.write(export(TRACK.format(id=1, loc=location, inner=""))))

    def backup(self, data=OLD):
        self.cfg.backup_dir.mkdir(exist_ok=True)
        path = self.cfg.backup_dir / "collection-20260101-000000.nml"
        path.write_bytes(data)
        return path

    # the inherited Sync tests already run in their own class
    test_mapped_export_is_written_and_repeatable = None
    test_unmapped_export_writes_nothing = None
    test_broken_export_writes_nothing = None

    def test_unchanged_runs_keep_older_backups(self):
        xml = self.good_export()
        older = self.backup()
        self.cfg.backups = 2
        self.assertEqual(self.out("--xml", xml)[0], 0)
        first = self.nml.read_bytes()
        before = self.nml.stat().st_mtime_ns
        for _ in range(3):
            code, text = self.out("--xml", xml, "--force")
            self.assertEqual(code, 0)
            self.assertIn("Nothing changed", text)
        self.assertEqual((self.nml.read_bytes(), self.nml.stat().st_mtime_ns), (first, before))
        self.assertEqual(list(self.cfg.backup_dir.glob("collection-*.nml")), [older])
        self.assertEqual(list(self.dir.glob("*.djsync-tmp")), [])
        # a real change is still backed up
        self.nml.write_bytes(NML)
        self.assertEqual(self.out("--xml", xml, "--force")[0], 0)
        self.assertIn(NML, [p.read_bytes() for p in self.cfg.backup_dir.glob("collection-*.nml")])

    def test_restore_can_be_undone(self):
        self.nml.write_bytes(NML)
        self.backup()
        code, text = self.out("restore")
        self.assertEqual((code, self.nml.read_bytes()), (0, OLD))
        saved, = self.cfg.backup_dir.glob("before-restore-*.nml")
        self.assertIn(f"djsync restore --file {saved}", text)
        # a second plain restore does not silently swap back
        self.assertIn("Nothing changed", self.out("restore")[1])
        self.assertEqual(self.out("restore", "--file", str(saved))[0], 0)
        self.assertEqual(self.nml.read_bytes(), NML)

    def test_restore_dry_run_writes_nothing(self):
        self.nml.write_bytes(NML)
        self.backup()
        code, text = self.out("restore", "--dry-run")
        self.assertEqual((code, self.nml.read_bytes()), (0, NML))
        self.assertIn("nothing written", text)

    def test_restore_refuses_a_broken_file(self):
        self.nml.write_bytes(NML)
        for broken in (b"<NML", b"<DJ_PLAYLISTS />"):
            self.backup(broken)
            self.assertEqual(self.out("restore")[0], 2, broken)
            self.assertEqual(self.nml.read_bytes(), NML)

    def test_wrong_arguments(self):
        for args in (["--file", "x"], ["update", "--dry-run"], ["--config", str(self.dir / "no.toml")]):
            with mock.patch("djsync.update.run_update") as run:
                self.assertEqual(self.out(*args)[0], 2, args)
                run.assert_not_called()
        self.assertFalse(self.nml.exists())

    def test_dry_run_says_would(self):
        code, text = self.out("--xml", self.good_export(), "--dry-run")
        self.assertIn("a sync would report", text)
        self.assertNotIn("Result:", text)
        self.assertFalse(self.nml.exists())

    def test_second_run_says_nothing_changed(self):
        xml = self.good_export()
        self.assertIn("Wrote", self.out("--xml", xml)[1])
        self.assertIn("Nothing changed", self.out("--xml", xml, "--force")[1])

    def test_traktor_opened_while_reading(self):
        with mock.patch("djsync.cli.traktor_running", side_effect=[False, True]):
            code, text = self.out("--xml", self.good_export())
        self.assertIn("opened during the sync", text)
        self.assertFalse(self.nml.exists())

    def test_background_failure_notifies_once_and_again_after_success(self):
        missing = str(self.dir / "gone.xml")
        for _ in range(2):
            self.assertEqual(self.out("--xml", missing, "--notify")[0], 2)
        self.assertEqual(len(self.notes), 1)
        self.assertIn("Last problem", self.out("status", "--xml", missing)[1])
        self.assertEqual(self.out("--xml", self.good_export(), "--notify")[0], 0)
        self.notes.clear()
        self.out("--xml", missing, "--notify")
        self.assertEqual(len(self.notes), 1)

    def test_crash_notifies_and_says_unchanged(self):
        self.nml.write_bytes(b"<NML")
        code, text = self.out("--xml", self.good_export(), "--notify")
        self.assertEqual((code, len(self.notes)), (1, 1))
        self.assertIn("collection.nml was not changed", text)

    def test_status_does_not_guess(self):
        with mock.patch("djsync.cli.rekordbox_running", side_effect=RuntimeError):
            text = self.out("status", "--xml", str(self.dir / "gone.xml"))[1]
        self.assertIn("Changes pending: Not available", text)
        self.assertIn("rekordbox open : Not available", text)
        self.assertIn(f"{self.nml} (MISSING)", text)

    def test_ctrl_c_says_what_is_left(self):
        with mock.patch("djsync.cli.TraktorCollection.merge_tracks", side_effect=KeyboardInterrupt):
            code, text = self.out("--xml", self.good_export())
        self.assertEqual(code, 130)
        self.assertIn("Stopped. collection.nml was not changed.", text)
        self.assertFalse(self.nml.exists())

    def test_empty_export_is_not_a_path_problem(self):
        code, text = self.out("--xml", str(self.write(export(""))))
        self.assertEqual(code, 2)
        self.assertIn("has no tracks", text)

    def test_invalid_config(self):
        bad = self.dir / "bad.toml"
        bad.write_text("[sync")
        Config.load.side_effect = lambda *a: __import__("tomllib").loads(bad.read_text())
        with mock.patch.object(Config, "state_file", self.dir / "s.json"):
            code, text = self.out("--config", str(bad), "--notify")
        self.assertEqual((code, len(self.notes)), (2, 1))
        self.assertIn("Nothing written", text)


class Pgrep(unittest.TestCase):
    def test_error_is_not_closed(self):
        with mock.patch("djsync.cli.subprocess.run",
                        return_value=mock.Mock(returncode=3, stdout="")):
            with self.assertRaises(RuntimeError):
                cli.traktor_running()


class Update(unittest.TestCase):
    def run_update(self, latest, codes):
        results = [mock.Mock(returncode=c) for c in codes]
        with mock.patch.object(update, "fetch_latest", return_value=latest), \
                mock.patch.object(update, "current_version", return_value="1.0.0"), \
                mock.patch.object(update.subprocess, "run", side_effect=results), \
                mock.patch.object(update, "_save"), mock.patch.object(update, "_load", return_value={}), \
                mock.patch.object(Path, "exists", return_value=True), \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(out):
            return update.run_update(), out.getvalue()

    def test_no_false_success(self):
        code, text = self.run_update(None, [0, 0])
        self.assertEqual(code, 1)
        self.assertNotIn("updated:", text)

    def test_failed_pull_and_failed_pip(self):
        self.assertIn("Nothing changed", self.run_update("v2", [1])[1])
        self.assertIn("pyrekordbox was not updated", self.run_update("v2", [0, 1])[1])


class Launcher(Sync):
    """A copy of bin/djsync with a python3 that fails and a recording osascript."""

    test_mapped_export_is_written_and_repeatable = None
    test_unmapped_export_writes_nothing = None
    test_broken_export_writes_nothing = None

    def test_failed_rebuild_notifies_once(self):
        (self.dir / "bin").mkdir()
        script = shutil.copy(Path(__file__).parent.parent / "bin" / "djsync", self.dir / "bin")
        shim = self.dir / "shim"
        shim.mkdir()
        for name, body in (("python3", "exit 1"), ("osascript", f'echo x >> "{self.dir}/notes"')):
            (shim / name).write_text(f"#!/bin/sh\n{body}\n")
            (shim / name).chmod(0o755)
        env = {"PATH": f"{shim}:/usr/bin:/bin", "HOME": str(self.dir)}
        for _ in range(2):
            done = subprocess.run(["/bin/bash", script, "sync", "--notify"], env=env,
                                  capture_output=True, timeout=30)
            self.assertEqual(done.returncode, 1)
        self.assertEqual((self.dir / "notes").read_text(), "x\n")


del Sync

if __name__ == "__main__":
    unittest.main()
