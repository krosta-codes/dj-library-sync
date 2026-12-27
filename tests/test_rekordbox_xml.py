import contextlib
import io
import logging
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock
from xml.sax.saxutils import quoteattr

from djsync import cli
from djsync.config import Config
from djsync.rekordbox_xml import RekordboxXmlExport, decode_location

TRACK = """<TRACK TrackID="{id}" Name="T{id}" Artist="A" Size="2048" TotalTime="271"
 AverageBpm="120.00" DateAdded="2023-10-03" BitRate="320" PlayCount="9" Rating="204"
 Colour="0xFF0000" Location={loc} Tonality="8A">{inner}</TRACK>"""


def export(tracks, nodes=""):
    return (f'<?xml version="1.0" encoding="UTF-8"?><DJ_PLAYLISTS Version="1.0.0">'
            f'<PRODUCT Name="rekordbox" Version="5.8.7"/><COLLECTION>{tracks}</COLLECTION>'
            f'<PLAYLISTS><NODE Type="0" Name="ROOT">{nodes}</NODE></PLAYLISTS></DJ_PLAYLISTS>')


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()

    def write(self, text):
        path = self.dir / "rb.xml"
        path.write_text(text, encoding="utf-8")
        return path

    def track(self, inner="", loc="file://localhost/m/a.mp3"):
        with RekordboxXmlExport(self.write(export(
                TRACK.format(id=1, loc=quoteattr(loc), inner=inner)))) as lib:
            return lib.tracks()[0]


class Location(unittest.TestCase):
    def test_mac_path(self):
        self.assertEqual(str(decode_location("file://localhost/Users/j/a%20%26%20b%23.mp3")), "/Users/j/a & b#.mp3")

    def test_windows_path_mapped_longest_first(self):
        paths = {"C:\\Users\\J": "/x", "c:/users/j/Music": "/y"}
        self.assertEqual(str(decode_location("file://localhost/C:/Users/J/Music/a.mp3", paths)), "/y/a.mp3")
        self.assertEqual(str(decode_location("file://localhost/C:/Users/Jo/a.mp3", paths)), "C:/Users/Jo/a.mp3")


class Tracks(Base):
    def test_fields(self):
        t = self.track()
        self.assertEqual((t.rating, t.bitrate, t.filesize_kb, t.color, t.import_date, t.key),
                         (4, 320000, 2, "Red", "2023/10/3", "8A"))

    def test_cues(self):
        t = self.track('<POSITION_MARK Name="" Type="4" Start="4.5" End="6.5" Num="0"/>'
                       '<POSITION_MARK Name="Drop" Type="0" Start="9" Num="-1"/>'
                       '<POSITION_MARK Name="" Type="0" Start="12" Num="8"/>')
        self.assertEqual([(c.start_ms, c.length_ms, c.hotcue, c.name, c.overflow) for c in t.cues],
                         [(4500, 2000, 0, "A", False), (9000, 0, -1, "Drop", False),
                          (12000, 0, -1, "I (no Traktor slot)", True)])

    def test_grid_counts_to_the_downbeat(self):
        t = self.track('<TEMPO Inizio="0.1" Bpm="120.00" Metro="4/4" Battito="4"/>')
        self.assertEqual((t.grid_start_ms, t.grid_bpm), (600.0, 120.0))

    def test_grid_uses_next_tempo_when_it_comes_first(self):
        t = self.track('<TEMPO Inizio="0.1" Bpm="120.00" Metro="4/4" Battito="3"/>'
                       '<TEMPO Inizio="0.6" Bpm="100.00" Metro="4/4" Battito="1"/>')
        self.assertEqual((t.grid_start_ms, t.grid_bpm), (600.0, 100.0))


class Playlists(Base):
    def test_tree_order_and_key_types(self):
        tracks = "".join(TRACK.format(id=i, loc=f'"file://localhost/m/{i}.mp3"', inner="") for i in (1, 2))
        nodes = ('<NODE Type="0" Name="Sets"><NODE Type="1" Name="P" KeyType="0">'
                 '<TRACK Key="2"/><TRACK Key="1"/><TRACK Key="99"/></NODE></NODE>'
                 '<NODE Type="1" Name="L" KeyType="1"><TRACK Key="file://localhost/m/1.mp3"/></NODE>'
                 '<NODE Type="1" Name="HISTORY 2025" KeyType="0"/>')
        with RekordboxXmlExport(self.write(export(tracks, nodes))) as lib:
            sets, by_location = lib.playlists(["History"], ["HISTORY "])
        self.assertEqual([str(p) for p in sets.children[0].tracks], ["/m/2.mp3", "/m/1.mp3"])
        self.assertEqual([str(p) for p in by_location.tracks], ["/m/1.mp3"])


class Sync(Base):
    """Runs the real command against a throwaway collection."""

    def setUp(self):
        super().setUp()
        self.music = self.dir / "music"
        self.music.mkdir()
        self.nml = self.dir / "collection.nml"
        self.cfg = Config(volume="Macintosh HD", traktor_nml=self.nml, backup_dir=self.dir / "b",
                          state_file=self.dir / "state.json", log_file=self.dir / "log")
        for target, value in (("Config.load", self.cfg), ("traktor_running", False),
                              ("announce_update", None)):
            patcher = mock.patch(f"djsync.cli.{target}", return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        log = logging.getLogger("djsync")
        for handler in list(log.handlers):
            handler.close()
            log.removeHandler(handler)

    def run_cli(self, *args):
        with contextlib.redirect_stdout(io.StringIO()):
            return cli.main(list(args))

    def windows_export(self):
        (self.music / "a.mp3").write_bytes(b"x")
        return self.write(export(
            TRACK.format(id=1, loc='"file://localhost/C:/Music/a.mp3"', inner=""),
            '<NODE Type="1" Name="P" KeyType="0"><TRACK Key="1"/></NODE>'))

    def test_mapped_export_is_written_and_repeatable(self):
        xml = self.windows_export()
        self.cfg.path_map = {"C:/Music": str(self.music)}
        self.assertEqual(self.run_cli("--xml", str(xml)), 0)
        first = self.nml.read_bytes()
        root = ET.fromstring(first)
        self.assertEqual(len(root.findall("COLLECTION/ENTRY")), 1)
        self.assertEqual(len(root.findall(".//PLAYLIST/ENTRY")), 1)
        self.assertEqual(self.run_cli("--xml", str(xml), "--force"), 0)
        self.assertEqual(self.nml.read_bytes(), first)

    def test_unmapped_export_writes_nothing(self):
        self.assertEqual(self.run_cli("--xml", str(self.windows_export())), 2)
        self.assertFalse(self.nml.exists())

    def test_broken_export_writes_nothing(self):
        self.assertEqual(self.run_cli("--xml", str(self.write("<DJ_PLAYLISTS><COLL"))), 1)
        self.assertFalse(self.nml.exists())


if __name__ == "__main__":
    unittest.main()
