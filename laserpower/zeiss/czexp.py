# -*- coding: utf-8 -*-
"""Read and edit ZEN blue experiment files (.czexp) so a track's laser intensity can be set.

On an LSM (tested with the LSM 980, ZEN 3.6) each track of an experiment stores its laser settings as

    <Track IsActivated="true">
      ... <TrackLaserSettings>
            <ParameterCollection Id="MTBLKM980LaserLine488">
              <IsEnabled>true</IsEnabled><Intensity>0.2</Intensity>   <!-- Intensity is a percent -->
      ...
      <TrackName>488</TrackName>
      <Channels><Channel IsActivated="true" ...>

This module changes only those values (and which tracks/channels are active) and writes the file back.

It is written to run both under CPython 3 (laserpower) and under IronPython 2.7 (inside ZEN's macro
environment), so it avoids f-strings, annotations and other Python-3-only syntax.
"""
import io
import re
import xml.etree.ElementTree as ET

LINE_ID = re.compile(r"LaserLine(\d+)$")
BOM = b"\xef\xbb\xbf"


class ExperimentError(Exception):
    pass


def _fmt(pct):
    return "%.10g" % float(pct)


class Track(object):
    """A view of one <Track> element."""

    def __init__(self, element, index):
        self.element = element
        self.index = index

    @property
    def name(self):
        n = self.element.find("TrackName")
        return n.text if n is not None and n.text else ""

    @property
    def activated(self):
        return self.element.get("IsActivated", "true").lower() == "true"

    def _line_params(self):
        out = {}
        for pc in self.element.iter("ParameterCollection"):
            m = LINE_ID.search(pc.get("Id", ""))
            if m:
                out[int(m.group(1))] = pc
        return out

    @property
    def lines(self):
        """{wavelength_nm: (enabled, intensity_percent)} for every laser line stored in the track."""
        res = {}
        for nm, pc in self._line_params().items():
            en = pc.find("IsEnabled")
            inten = pc.find("Intensity")
            res[nm] = (
                en is not None and (en.text or "").strip().lower() == "true",
                float(inten.text) if inten is not None and inten.text else None,
            )
        return res

    @property
    def enabled_lines(self):
        return sorted(nm for nm, (en, _) in self.lines.items() if en)

    @property
    def channels(self):
        return list(self.element.iter("Channel"))

    def __repr__(self):
        return "Track(%d, %r, active=%s, lines=%s)" % (self.index, self.name, self.activated, self.enabled_lines)


class Experiment(object):
    def __init__(self, data):
        if isinstance(data, type(u"")):
            data = data.encode("utf-8")
        try:
            self.root = ET.fromstring(data)
        except ET.ParseError as e:
            raise ExperimentError("not a valid experiment XML file: %s" % e)

    @classmethod
    def from_file(cls, path):
        with io.open(path, "rb") as f:
            return cls(f.read())

    # -- reading -----------------------------------------------------------------

    def tracks(self):
        """All tracks that carry laser settings, in file order."""
        res = []
        for el in self.root.iter("Track"):
            tr = Track(el, len(res))
            if tr.lines:
                res.append(tr)
        return res

    def track(self, name_or_index):
        trs = self.tracks()
        if isinstance(name_or_index, int):
            if not 0 <= name_or_index < len(trs):
                raise ExperimentError("no track number %d (have %d)" % (name_or_index, len(trs)))
            return trs[name_or_index]
        for t in trs:
            if t.name == str(name_or_index):
                return t
        raise ExperimentError("no track named %r (have %s)" % (name_or_index, [t.name for t in trs]))

    def find_track_for_line(self, nm):
        """The first track that has laser line `nm` enabled (preferring activated tracks)."""
        hits = [t for t in self.tracks() if int(nm) in t.enabled_lines]
        if not hits:
            raise ExperimentError("no track uses laser line %s nm (tracks: %s)" % (nm, self.tracks()))
        for t in hits:
            if t.activated:
                return t
        return hits[0]

    # -- editing -----------------------------------------------------------------

    def set_intensity(self, track, nm, percent, enable=False):
        """Set the intensity (percent) of laser line `nm` in a track. Returns the previous value."""
        tr = track if isinstance(track, Track) else self.track(track)
        pcs = tr._line_params()
        if int(nm) not in pcs:
            raise ExperimentError("track %r has no laser line %s nm" % (tr.name, nm))
        if not 0 <= float(percent) <= 100:
            raise ExperimentError("intensity must be 0..100 percent, got %r" % (percent,))
        pc = pcs[int(nm)]
        en = pc.find("IsEnabled")
        if enable:
            en.text = "true"
        elif en is None or (en.text or "").strip().lower() != "true":
            raise ExperimentError("laser line %s nm is not enabled in track %r (pass enable=True to switch it on)"
                                  % (nm, tr.name))
        inten = pc.find("Intensity")
        if inten is None:
            inten = ET.SubElement(pc, "Intensity")
        old = float(inten.text) if inten.text else None
        inten.text = _fmt(percent)
        return old

    def activate_only(self, track):
        """Deactivate every other track so only this one scans; make sure it has an active channel."""
        tr = track if isinstance(track, Track) else self.track(track)
        for other in self.tracks():
            other.element.set("IsActivated", "true" if other.index == tr.index else "false")
        chans = tr.channels
        if chans and not any(c.get("IsActivated", "true").lower() == "true" for c in chans):
            chans[0].set("IsActivated", "true")
        return tr

    # -- writing -----------------------------------------------------------------

    def to_bytes(self):
        body = ET.tostring(self.root, encoding="utf-8")
        if body.startswith(b"<?xml"):  # some versions add a declaration of their own
            body = body.split(b"?>", 1)[1].lstrip()
        body = body.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        return BOM + b'<?xml version="1.0" encoding="utf-8"?>\r\n' + body

    def save(self, path):
        with io.open(path, "wb") as f:
            f.write(self.to_bytes())
