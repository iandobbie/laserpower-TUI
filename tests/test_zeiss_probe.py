"""Smoke tests for the read-only Zeiss probe (must run anywhere, even without ZEN)."""
import ast
from pathlib import Path

from laserpower.zeiss import probe


def test_probe_runs_without_zen(tmp_path, capsys):
    report = tmp_path / "report.txt"
    assert probe.main(["--report", str(report)]) == 0
    text = report.read_text()
    assert "1. System" in text
    assert "3. ZEN blue" in text
    assert "4. COM automation" in text


def test_probe_survives_a_failing_step(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(probe, "zen_black_com", boom)
    report = tmp_path / "r.txt"
    assert probe.main(["--report", str(report)]) == 0
    assert "boom" in report.read_text()


def test_blue_macros_are_python2_compatible_text():
    """The macros run in IronPython 2.7: no f-strings, and they must parse."""
    macros = sorted(Path(probe.__file__).parent.glob("zen_blue_*_macro.py"))
    assert len(macros) >= 2
    for path in macros:
        src = path.read_text()
        tree = ast.parse(src)  # valid syntax for the running Python (print_function future import)
        assert not any(isinstance(n, ast.JoinedStr) for n in ast.walk(tree)), path.name + ": f-string"
