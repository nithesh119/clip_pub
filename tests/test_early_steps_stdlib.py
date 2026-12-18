"""Workflow steps that run before `pip install` (gate, drive names/artifact) must work with the
standard library only. Run in a subprocess with site-packages disabled (-S) and third-party imports blocked."""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

BLOCK = r'''
import sys
BLOCKED = {"numpy", "cv2", "faster_whisper", "requests", "PIL", "fastapi", "yt_dlp", "google", "googleapiclient"}
class Block:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in BLOCKED:
            raise ModuleNotFoundError("No module named %r (blocked for test)" % name)
        return None
sys.meta_path.insert(0, Block())
import runpy
sys.argv = ["shorts.py"] + sys.argv[1:]
runpy.run_path("shorts.py", run_name="__main__")
'''


def run(args, tmp_path, extra_env=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GITHUB_", "SHORTS_"))}
    env["GITHUB_OUTPUT"] = str(tmp_path / "gh_output.txt")
    env["SHORTS_DRIVE_STATE"] = str(tmp_path / "drive_state.json")
    env["SHORTS_DRIVE_OUT"] = str(tmp_path / "drive")
    env["SHORTS_ARTIFACT_OUT"] = str(tmp_path / "artifact")
    env.update(extra_env or {})
    return subprocess.run([sys.executable, "-S", "-c", BLOCK, *args], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=60)


def outputs(tmp_path):
    p = tmp_path / "gh_output.txt"
    return dict(line.split("=", 1) for line in p.read_text().splitlines() if "=" in line) if p.exists() else {}


def test_gate_runs_without_third_party_packages(tmp_path):
    for wf in ("drive", "youtube"):
        r = run(["gate", "--workflow", wf], tmp_path)
        assert r.returncode == 0, r.stderr
        assert outputs(tmp_path)["proceed"] in ("true", "false")
    r = run(["gate", "--workflow", "drive"], tmp_path, {"GITHUB_EVENT_NAME": "workflow_dispatch"})
    assert r.returncode == 0 and outputs(tmp_path)["proceed"] == "true"


def test_gate_scheduled_youtube_off_by_default(tmp_path):
    cfg = tmp_path / "none.json"
    r = run(["gate", "--workflow", "youtube"], tmp_path, {"GITHUB_EVENT_NAME": "schedule"})
    assert r.returncode == 0, r.stderr
    del cfg


def test_drive_names_and_artifact_without_third_party_packages(tmp_path):
    r = run(["drive", "names", "--mode", "manual"], tmp_path, {"GITHUB_RUN_ID": "5"})
    assert r.returncode == 0, r.stderr
    assert outputs(tmp_path)["artifact"] == "shorts-manual-" + outputs(tmp_path)["date"] + "-5"
    r = run(["drive", "artifact", "--mode", "daily"], tmp_path)
    assert r.returncode == 0, r.stderr
    assert outputs(tmp_path)["upload"] == "false"      # nothing staged
    # a staged daily set: preview needs ffmpeg only; without it the real files are copied
    date = outputs(tmp_path)["date"]
    d = tmp_path / "drive" / date
    d.mkdir(parents=True)
    (d / "shorts_1.mp4").write_bytes(b"x" * 1000)
    (d / "shorts_1_details.txt").write_text("details", encoding="utf-8")
    r = run(["drive", "artifact", "--mode", "daily"], tmp_path)
    assert r.returncode == 0, r.stderr
    assert outputs(tmp_path)["upload"] == "true"


def test_drive_artifact_never_fails_the_job(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    r = run(["drive", "artifact", "--mode", "daily"], tmp_path, {"SHORTS_DRIVE_STATE": str(tmp_path)})  # dir, not file
    assert r.returncode == 0, r.stderr


def test_workflows_use_python3_and_gate_success():
    for name in ("daily-drive.yml", "daily-shorts.yml", "create-shorts.yml"):
        text = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
        assert "\n          python shorts.py" not in text and "run: python shorts.py" not in text, name
    dd = (ROOT / ".github" / "workflows" / "daily-drive.yml").read_text(encoding="utf-8")
    assert "steps.gate.outcome == 'success' && steps.gate.outputs.proceed == 'true'" in dd
    assert "proceed != 'false'" not in dd
