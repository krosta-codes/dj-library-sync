import re
import unittest
from types import SimpleNamespace

from djsync.cli import TRAKTOR_PROCESS
from djsync.rekordbox import RekordboxSnapshot


class HotCuePads(unittest.TestCase):
    def cues(self, *kinds):
        raw = [SimpleNamespace(Kind=k, InMsec=i * 1000, OutMsec=-1, Comment="") for i, k in enumerate(kinds)]
        return [(c.hotcue, c.name, c.overflow)
                for c in RekordboxSnapshot("unused")._cues(SimpleNamespace(Cues=raw))]

    def test_a_to_h_fill_the_eight_pads(self):
        self.assertEqual(self.cues(1, 2, 3, 5, 6, 7, 8, 9),
                         [(i, "ABCDEFGH"[i], False) for i in range(8)])

    def test_memory_cue_and_slot_i(self):
        self.assertEqual(self.cues(0, 10), [(-1, "Memory", False), (-1, "I (no Traktor slot)", True)])


class TraktorGuard(unittest.TestCase):
    def test_old_and_new_app_names(self):
        for app in ("Traktor", "Traktor Pro 4"):
            path = f"/Applications/Native Instruments/{app}/{app}.app/Contents/MacOS/{app}"
            self.assertTrue(re.search(TRAKTOR_PROCESS, path), app)


if __name__ == "__main__":
    unittest.main()
