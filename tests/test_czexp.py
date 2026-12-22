"""Tests for the .czexp editor, using a real experiment exported from the IIC LSM 980 (ZEN 3.6)."""
import ast
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from laserpower.zeiss import czexp

FIXTURE = Path(__file__).parent / "fixtures" / "lsm980_4track_line.czexp"


@pytest.fixture
def exp():
    return czexp.Experiment.from_file(str(FIXTURE))


def intensities(e):
    return {t.name: dict(t.lines) for t in e.tracks()}


def test_reads_four_tracks_one_line_each(exp):
    trs = exp.tracks()
    assert [t.name for t in trs] == ["405", "488", "561", "639"]
    assert [t.enabled_lines for t in trs] == [[405], [488], [561], [639]]
    assert all(t.activated for t in trs)
    assert exp.track("488").lines[488] == (True, 0.2)


def test_find_track_for_line(exp):
    assert exp.find_track_for_line(561).name == "561"
    with pytest.raises(czexp.ExperimentError):
        exp.find_track_for_line(445)


def test_set_intensity_changes_only_that_value(exp):
    before = intensities(exp)
    old = exp.set_intensity("488", 488, 0.5)
    assert old == 0.2
    after = intensities(exp)
    assert after["488"][488] == (True, 0.5)
    after["488"][488] = before["488"][488]
    assert after == before


def test_set_intensity_validation(exp):
    with pytest.raises(czexp.ExperimentError):
        exp.set_intensity("488", 488, 101)
    with pytest.raises(czexp.ExperimentError):
        exp.set_intensity("488", 405, 1.0)  # no such enabled line in that track's enabled set
    with pytest.raises(czexp.ExperimentError):
        exp.set_intensity("nonexistent", 488, 1.0)


def test_activate_only(exp):
    exp.activate_only("561")
    assert [t.activated for t in exp.tracks()] == [False, False, True, False]
    assert any(c.get("IsActivated") == "true" for c in exp.track("561").channels)


def test_activate_only_turns_on_a_channel_if_none_active(exp):
    for c in exp.track("639").channels:
        c.set("IsActivated", "false")
    exp.activate_only("639")
    assert sum(c.get("IsActivated") == "true" for c in exp.track("639").channels) == 1


@pytest.mark.parametrize("pct, text", [(0.5, "0.5"), (1.5, "1.5"), (100, "100"), (0.0010001840297888, "0.00100018403")])
def test_value_formatting(exp, pct, text):
    exp.set_intensity("488", 488, pct)
    el = [pc for pc in exp.track("488").element.iter("ParameterCollection") if pc.get("Id").endswith("488")][0]
    assert el.find("Intensity").text == text


def test_roundtrip_is_structurally_identical(exp, tmp_path):
    out = tmp_path / "copy.czexp"
    exp.save(str(out))
    data = out.read_bytes()
    assert data.startswith(czexp.BOM + b"<?xml")
    assert b"\r\n" in data
    again = czexp.Experiment(data)

    def canon(root):
        return ET.tostring(root, encoding="utf-8")

    original = czexp.Experiment.from_file(str(FIXTURE))
    assert canon(again.root) == canon(original.root)


def test_edit_then_save_then_reload(exp, tmp_path):
    exp.activate_only("405")
    exp.set_intensity("405", 405, 12.5)
    out = tmp_path / "edited.czexp"
    exp.save(str(out))
    back = czexp.Experiment.from_file(str(out))
    assert back.track("405").lines[405] == (True, 12.5)
    assert [t.activated for t in back.tracks()] == [True, False, False, False]


def test_not_an_experiment():
    with pytest.raises(czexp.ExperimentError):
        czexp.Experiment(b"this is not xml")


def test_module_is_python2_compatible_text():
    """czexp.py also runs inside ZEN's IronPython 2.7: no f-strings / annotations / keyword-only args."""
    src = Path(czexp.__file__).read_text()
    tree = ast.parse(src)
    for n in ast.walk(tree):
        assert not isinstance(n, ast.JoinedStr), "f-string"
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            assert n.returns is None and not n.args.kwonlyargs, n.name
            assert all(a.annotation is None for a in n.args.args), n.name
        assert not isinstance(n, ast.AnnAssign), "annotation"
