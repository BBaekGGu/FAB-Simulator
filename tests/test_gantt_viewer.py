import json
import subprocess
import sys
from pathlib import Path


def test_old_trace_renders_new_viewer_without_modifying_original(tmp_path):
    trace = tmp_path / "gantt_trace.json"
    original = {"time": 10, "equipment": [{"id": "M1", "x": 1, "y": 2}],
                "bars": [], "plan_history": [],
                "states": {"M1": [[0, 5, "PROCESSING"], [5, 10, "IDLE"]]},
                "lots": [[0, 5]]}
    trace.write_text(json.dumps(original), encoding="utf-8")
    (tmp_path / "layout.csv").write_text(
        "EQP_ID,WIDTH,HEIGHT,BAY\nM1,5.5,4,1\n", encoding="utf-8")
    script = Path(__file__).resolve().parents[1] / "scripts" / "render_v1_gantt.py"
    command = [sys.executable, str(script), str(trace)]
    subprocess.run(command, check=True, capture_output=True, text=True)
    html = (tmp_path / "gantt_v1.html").read_text(encoding="utf-8")
    assert '"width":5.5' in html
    assert '"width":500,"height":240' in html
    assert "FAB V1" in html and 'id="historyscroll"' in html
    assert 'id="vehiclelist"' not in html
    assert json.loads(trace.read_text(encoding="utf-8")) == original
    assert subprocess.run(command, capture_output=True).returncode != 0
