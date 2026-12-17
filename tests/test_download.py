"""Offline tests: python -m pytest tests  (or: python tests/test_download.py)"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from shorts_creator.download import classify, extract_url  # noqa: E402


def test_429_subtitles():
    e = classify("ERROR: Unable to download video subtitles for 'en': HTTP Error 429: Too Many Requests")
    assert "rate-limiting" in e.message and any("cookies" in h for h in e.hints)


def test_bot_check():
    assert "bot" in classify("ERROR: [youtube] x: Sign in to confirm you're not a bot.").message


def test_private_and_unavailable():
    assert classify("ERROR: [youtube] x: Private video. Sign in").message.startswith("This video is private")
    assert classify("ERROR: [youtube] x: Video unavailable").message.startswith("This video is unavailable")
    assert classify("ERROR: [youtube] xxxxxxxxxxx: This video is unavailable").message.startswith("This video is unavailable")


def test_extract_url_from_share_text():
    assert extract_url("Check this out https://youtu.be/GX9x62kFsVU?si=abc ") == "https://youtu.be/GX9x62kFsVU?si=abc"
    assert extract_url(" https://www.youtube.com/watch?v=GX9x62kFsVU ") == "https://www.youtube.com/watch?v=GX9x62kFsVU"
    assert extract_url("/tmp/a.mp4") == "/tmp/a.mp4"


def test_no_subtitle_options():
    from shorts_creator.download import ytdlp_args
    a = ytdlp_args("https://youtu.be/x", "b", "/tmp/source.%(ext)s", False, None, ["tv", "web"])
    assert "--no-write-subs" in a and "--no-write-auto-subs" in a and "--write-subs" not in a
    assert a[-2:] == ["--", "https://youtu.be/x"]                      # a link can never be read as an option
    assert "youtube:player_client=tv,web" in a and "--merge-output-format" in a


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
