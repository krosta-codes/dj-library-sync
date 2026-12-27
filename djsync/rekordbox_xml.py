"""Read a rekordbox "Export Collection in xml format" file into the neutral model.

This is the way in for rekordbox 5, whose own database cannot be read, and for
collections that were exported on another computer.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import unquote

from .rekordbox import HOTCUE_LETTERS, Cue, Playlist, Track, _date_string

# Same colour names as master.db, so both sources give the same hashtags.
COLOURS = {
    "FF007F": "Pink", "FF0000": "Red", "FFA500": "Orange", "FFFF00": "Yellow",
    "00FF00": "Green", "25FDE9": "Aqua", "0000FF": "Blue", "660099": "Purple",
}
_DRIVE = re.compile(r"^/[A-Za-z]:/")
_FOLDER = "0"


def _number(value: str | None) -> float:
    try:
        return float(value or 0)
    except ValueError:
        return 0.0


def decode_location(url: str, path_map: dict[str, str] | None = None) -> Path | None:
    """'file://localhost/C:/My%20Music/a.mp3' to a path on this computer."""
    if not url:
        return None
    path = unquote(re.sub(r"^file://(localhost)?", "", url))
    if _DRIVE.match(path):
        path = path[1:]
    # Longest prefix first, so a subfolder can point somewhere else.
    for source, target in sorted((path_map or {}).items(), key=lambda i: -len(i[0])):
        prefix = source.replace("\\", "/").rstrip("/") + "/"
        if path.lower().startswith(prefix.lower()):
            path = str(Path(target).expanduser()) + "/" + path[len(prefix):]
            break
    return Path(path)


class RekordboxXmlExport:
    """Same interface as RekordboxSnapshot, backed by an XML export."""

    def __init__(self, xml_path: Path, path_map: dict[str, str] | None = None):
        self.xml_path = Path(xml_path)
        self.path_map = path_map or {}
        self.root: ET.Element | None = None

    def __enter__(self) -> "RekordboxXmlExport":
        try:
            self.root = ET.parse(self.xml_path).getroot()
        except ET.ParseError as exc:
            raise ValueError(f"{self.xml_path} is not complete XML ({exc}). "
                             "Export the collection again.") from exc
        if self.root.tag != "DJ_PLAYLISTS":
            raise ValueError(f"{self.xml_path} is not a rekordbox collection export.")
        return self

    def __exit__(self, *exc) -> None:
        self.root = None

    @property
    def product(self) -> str:
        product = self.root.find("PRODUCT")
        return "" if product is None else \
            f"{product.get('Name', '')} {product.get('Version', '')}".strip()

    # ---------------------------------------------------------------- tracks

    @staticmethod
    def _beatgrid(element: ET.Element) -> tuple[float | None, float | None]:
        """First downbeat in ms and its tempo.

        A TEMPO starts at any beat of the bar (Battito), so count forward to the
        next beat 1 and take it if it comes before the following TEMPO.
        """
        tempos = [t for t in element.findall("TEMPO") if _number(t.get("Bpm")) > 0]
        for index, tempo in enumerate(tempos):
            start, bpm = _number(tempo.get("Inizio")), _number(tempo.get("Bpm"))
            metro = int(_number((tempo.get("Metro") or "4/4").split("/")[0])) or 4
            beat = int(_number(tempo.get("Battito"))) or 1
            downbeat = start + ((1 - beat) % metro) * 60.0 / bpm
            following = _number(tempos[index + 1].get("Inizio")) \
                if index + 1 < len(tempos) else float("inf")
            if downbeat < following - 0.001:
                return round(downbeat * 1000.0, 3), bpm
        if tempos:
            return round(_number(tempos[0].get("Inizio")) * 1000.0, 3), _number(tempos[0].get("Bpm"))
        return None, None

    @staticmethod
    def _cues(element: ET.Element) -> list[Cue]:
        cues: list[Cue] = []
        for mark in sorted(element.findall("POSITION_MARK"), key=lambda m: _number(m.get("Start"))):
            start = round(_number(mark.get("Start")) * 1000.0, 3)
            end = round(_number(mark.get("End")) * 1000.0, 3)
            length = round(end - start, 3) if end > start else 0.0
            slot = int(_number(mark.get("Num", "-1")))
            if slot < 0:
                hotcue, overflow, default = -1, False, "Memory"
            else:
                letter = HOTCUE_LETTERS[slot] if slot < len(HOTCUE_LETTERS) else str(slot + 1)
                overflow = slot >= 8
                hotcue = -1 if overflow else slot
                default = f"{letter} (no Traktor slot)" if overflow else letter
            cues.append(Cue(start, length, hotcue, (mark.get("Name") or "").strip() or default, overflow))
        return cues

    def _elements(self) -> list[ET.Element]:
        return self.root.findall("COLLECTION/TRACK")

    def tracks(self, include_roots: list[str] | None = None) -> list[Track]:
        roots = [r.rstrip("/") for r in (include_roots or [])]
        out: list[Track] = []
        for element in self._elements():
            path = decode_location(element.get("Location", ""), self.path_map)
            if path is None:
                continue
            if roots and not any(str(path).startswith(r + "/") for r in roots):
                continue

            def text(name: str) -> str:
                return (element.get(name) or "").strip()

            colour = text("Colour").upper().removeprefix("0X").removeprefix("#")
            track = Track(
                path=path,
                title=text("Name") or path.stem,
                artist=text("Artist"),
                album=text("Album"),
                genre=text("Genre"),
                label=text("Label"),
                remixer=text("Remixer"),
                comment=text("Comments"),
                key=text("Tonality"),
                bpm=_number(element.get("AverageBpm")),
                length_s=_number(element.get("TotalTime")),
                bitrate=int(_number(element.get("BitRate"))) * 1000,
                filesize_kb=int(_number(element.get("Size")) / 1024),
                # The XML stores stars as 0, 51, 102 ... 255.
                rating=min(5, round(_number(element.get("Rating")) / 51)),
                playcount=int(_number(element.get("PlayCount"))),
                import_date=_date_string(text("DateAdded")),
                color=COLOURS.get(colour, ""),
            )
            track.cues = self._cues(element)
            if track.bpm:
                track.grid_start_ms, track.grid_bpm = self._beatgrid(element)
                if track.grid_bpm is None and track.cues:
                    track.grid_bpm = track.bpm
            out.append(track)
        return out

    # ------------------------------------------------------------- playlists

    def playlists(self, skip: list[str], skip_prefixes: list[str]) -> list[Playlist]:
        skip_lower = {s.lower() for s in skip}
        prefixes = tuple(p.lower() for p in skip_prefixes)
        by_id: dict[str, Path] = {}
        for element in self._elements():
            path = decode_location(element.get("Location", ""), self.path_map)
            if path is not None:
                by_id[element.get("TrackID", "")] = path

        def build(parent: ET.Element) -> list[Playlist]:
            result = []
            for seq, node in enumerate(parent.findall("NODE"), start=1):
                name = (node.get("Name") or "Unnamed").strip()
                if name.lower() in skip_lower or name.lower().startswith(prefixes):
                    continue
                playlist = Playlist(name=name, is_folder=node.get("Type") == _FOLDER, seq=seq)
                if playlist.is_folder:
                    playlist.children = build(node)
                else:
                    # KeyType 1 lists locations, everything else lists track ids.
                    by_location = node.get("KeyType") == "1"
                    paths = [decode_location(item.get("Key", ""), self.path_map) if by_location
                             else by_id.get(item.get("Key", "")) for item in node.findall("TRACK")]
                    playlist.tracks = [p for p in paths if p is not None]
                result.append(playlist)
            return result

        root = self.root.find("PLAYLISTS/NODE")
        return [] if root is None else build(root)
