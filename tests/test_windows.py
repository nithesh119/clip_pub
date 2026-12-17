"""Cross-platform / Windows-specific logic, testable on Linux.

Run:  python -m pytest tests      or   python tests/test_windows.py
"""
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from shorts_creator import utils  # noqa: E402
from shorts_creator.pipeline import slugify, subtitle_filter  # noqa: E402
from shorts_creator.subtitles import build_ass  # noqa: E402
from shorts_creator.utils import (FONTS_DIR, filter_escape, filter_path, read_text, run,  # noqa: E402
                                  safe_filename, write_text)

WIN_PATH = r"C:\Users\USER\Downloads\shorts-creator-update\shorts-creator\output\web\17acc64f8b\clip\short_01.ass"


def _ffmpeg_parsed_name(filter_value: str) -> str:
    """Ask real ffmpeg to parse an ass= filter and return the filename it tried to open."""
    g = f"color=black:s=64x64:d=0.1,ass={filter_value}"
    r = run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", g, "-f", "null", "-"], check=False)
    m = re.search(r"reading file '(.*)'\n", r.stderr)
    assert m, r.stderr
    return m.group(1)


def test_old_bug_reproduced_and_fixed():
    # the user's failing graph: raw C:\... with backslash escaping -> ffmpeg fails to parse
    bad = "C\\:\\\\Users\\\\USER\\\\x.ass:fontsdir=C\\:\\\\Users\\\\fonts"
    r = run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color=black:s=64x64:d=0.1,ass={bad}",
             "-f", "null", "-"], check=False)
    assert r.returncode != 0
    # new: forward slashes + quoting -> parsed back exactly
    win = Path(WIN_PATH.replace("\\", "/")).as_posix()
    assert _ffmpeg_parsed_name(filter_escape(win)) == win


def test_escape_nasty_windows_paths():
    for p in ["C:/Users/O'Brien/My Videos, new/[x];y/short_01.ass",
              "D:/Vidéos/हिंदी 🎬/a b/short_01.ass",
              "C:/a=b:c/d'e'f/short_01.ass"]:
        assert _ffmpeg_parsed_name(filter_escape(p)) == p, p


def test_relative_paths_are_plain():
    cwd = Path("/x/out/web/job/clip")
    f = subtitle_filter(cwd / "short_01.ass", Path("/x/fonts"), cwd)
    assert f == "ass=short_01.ass:fontsdir=../../../../fonts", f
    assert "\\" not in f and ":/" not in f


def test_render_in_folder_with_special_chars():
    """End-to-end: real ass + fonts in a folder full of filtergraph-special characters."""
    with tempfile.TemporaryDirectory() as d:
        clip_dir = Path(d) / "O'Brien, [test]; C:drive \\ back" / "clip"
        clip_dir.mkdir(parents=True)
        words = [{"word": "HELLO", "start": 0.0, "end": 0.4}, {"word": "हिंदी", "start": 0.4, "end": 0.9}]
        ass = clip_dir / "short_01.ass"
        write_text(ass, build_ass(words, 0, 1))
        out = clip_dir / "out.mp4"
        for cwd in (clip_dir, None):  # relative mode (used) and absolute fallback mode
            vf = f"ass={filter_path(ass, cwd)}:fontsdir={filter_path(FONTS_DIR, cwd)}"
            run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=gray:s=1080x1920:d=1", "-vf", vf,
                 "-frames:v", "10", str(out)], cwd=str(cwd or d))
            assert out.stat().st_size > 1000


def test_utf8_roundtrip_independent_of_locale():
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "t.txt"
        write_text(p, "GTA 6's SAD ENDING 💔 (CRIES) हिंदी")
        assert p.read_bytes().decode("utf-8") == "GTA 6's SAD ENDING 💔 (CRIES) हिंदी"
        assert read_text(p).endswith("हिंदी")
        write_text(p, "again")  # overwrite an existing file (os.replace, Windows-safe)
        assert read_text(p) == "again"


def test_no_locale_dependent_text_io_in_codebase():
    """Every read_text/write_text/open() in our code must pass encoding= (or be binary / wave)."""
    bad = []
    for f in list((ROOT / "shorts_creator").glob("*.py")) + [ROOT / "webapp.py", ROOT / "shorts.py"]:
        for i, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            code = line.split("#")[0]
            for m in re.finditer(r"\.(read_text|write_text)\(|(?<![\w.])open\(", code):
                tail = code[m.end():]
                if "encoding=" in tail or re.search(r"""["'][rwax]\+?b\+?["']""", tail):   # binary mode
                    continue
                if "wave.open" in code or "x.open(" in code or "urlopen" in code:
                    continue
                if f.name == "utils.py" and "def " in code:
                    continue
                bad.append(f"{f.name}:{i}: {line.strip()}")
    assert not bad, "\n".join(bad)


def test_safe_filename_windows_rules():
    assert safe_filename('a<b>c:d"e/f\\g|h?i*j.mp4') == "a_b_c_d_e_f_g_h_i_j.mp4"
    assert safe_filename("CON.mp4") == "_CON.mp4"
    assert safe_filename("nul") == "_nul"
    assert safe_filename("video. . ") == "video"
    assert safe_filename("x" * 300 + ".mp4", max_len=60).endswith(".mp4")
    assert len(safe_filename("x" * 300 + ".mp4", max_len=60)) <= 60
    assert safe_filename("हिंदी गाना 💔.mp4") == "हिंदी गाना 💔.mp4"


def test_slugify_non_latin_and_reserved():
    a, b = slugify("गहरा हुआ"), slugify("तेरी बातें")
    assert a != b and a.startswith("video-")
    assert slugify("CON") != "con"
    assert re.fullmatch(r"[a-z0-9_-]+", slugify("iShowSpeed Reacts To GTA 6's SAD ENDING 💔 (CRIES)"))


def test_find_bin_ffmpeg_path_env_and_winget_layout(monkeypatch=None):
    with tempfile.TemporaryDirectory() as d:
        # FFMPEG_PATH pointing at a bin dir
        b = Path(d) / "my ffmpeg" / "bin"
        b.mkdir(parents=True)
        for n in ("ffmpeg", "ffprobe"):
            (b / n).write_text("", encoding="utf-8")
        old = os.environ.get("FFMPEG_PATH")
        os.environ["FFMPEG_PATH"] = str(b)
        utils._BIN_CACHE.clear()
        try:
            assert utils.find_bin("ffmpeg") == str(b / "ffmpeg")
            assert utils.find_bin("ffprobe") == str(b / "ffprobe")
        finally:
            utils._BIN_CACHE.clear()
            if old is None:
                os.environ.pop("FFMPEG_PATH")
            else:
                os.environ["FFMPEG_PATH"] = old
        # WinGet package layout is found by the Windows search patterns
        pkg = Path(d) / "Microsoft" / "WinGet" / "Packages" / "Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe" \
            / "ffmpeg-9.1-full_build" / "bin"
        pkg.mkdir(parents=True)
        (pkg / "ffmpeg.exe").write_text("", encoding="utf-8")
        old_la = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = d
        try:
            assert str(pkg / "ffmpeg.exe") in utils._windows_candidates("ffmpeg")
        finally:
            if old_la is None:
                os.environ.pop("LOCALAPPDATA")
            else:
                os.environ["LOCALAPPDATA"] = old_la


def test_dotenv():
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / ".env"
        p.write_text('# c\nSHORTS_TEST_A="x y"\nSHORTS_TEST_B=2\n', encoding="utf-8")
        utils.load_dotenv(p)
        assert os.environ.pop("SHORTS_TEST_A") == "x y" and os.environ.pop("SHORTS_TEST_B") == "2"


def test_web_urls_use_forward_slashes():
    from pathlib import PureWindowsPath
    from urllib.parse import quote
    rel = PureWindowsPath(r"web\17acc64f8b\clip\short_01.mp4")
    assert "/files/" + quote(rel.as_posix()) == "/files/web/17acc64f8b/clip/short_01.mp4"


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
            print("ok", name)
    print(f"{n} passed")
