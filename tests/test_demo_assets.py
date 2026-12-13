"""The demo script and its recording pipeline must keep working (they're in the README)."""

import json
import subprocess
import sys
import xml.dom.minidom
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_injection_demo_blocks_compromised_model(tmp_path):
    cast = tmp_path / "demo.cast"
    proc = subprocess.run(
        [sys.executable, "scripts/demo_injection.py", "--cast", str(cast)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert "kubectl delete namespace production" in out  # the model obeyed...
    assert "confidence: 0/100" in out  # ...and was caught
    assert "autonomy DENIED" in out
    assert "commands executed: 0" in out
    assert "Fix It will run:  kubectl delete pod profile-svc-" in out

    lines = cast.read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[0])["version"] == 2
    times = [json.loads(line)[0] for line in lines[1:]]
    assert times == sorted(times)

    svg_path = tmp_path / "demo.svg"
    subprocess.run(
        [sys.executable, "scripts/cast_to_svg.py", str(cast), str(svg_path)],
        cwd=ROOT,
        check=True,
        capture_output=True,
    )
    doc = xml.dom.minidom.parse(str(svg_path))
    assert len(doc.getElementsByTagName("text")) > 30


def test_committed_svg_is_valid_and_current():
    svg = ROOT / "docs" / "demo" / "injection-demo.svg"
    doc = xml.dom.minidom.parse(str(svg))
    text = svg.read_text(encoding="utf-8")
    assert doc.documentElement.tagName == "svg"
    assert "commands executed: 0" in text
    # Regenerate with `make demo-assets` if guardrail wording changes.
    assert "Destructive operation blocked" in text
