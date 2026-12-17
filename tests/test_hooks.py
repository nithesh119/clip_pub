"""Local (no-AI) hook titles and clip selection.

Run:  python -m pytest tests      or   python tests/test_hooks.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from shorts_creator import hook, scoring  # noqa: E402
from shorts_creator.scoring import Candidate, Sentence  # noqa: E402


def clip(*texts):
    sents, t = [], 0.0
    for x in texts:
        sents.append(Sentence(t, t + 3, x, []))
        t += 3
    return Candidate(0, t, " ".join(texts), 0, len(texts) - 1), sents


def title(*texts):
    c, s = clip(*texts)
    return hook.heuristic_hook(c, s)


def test_punchiest_phrase_not_first_words():
    t = title("So today I want to talk a little bit about my morning routine.",
              "Nobody tells you this, but the secret is sleep.",
              "And that is basically it.")
    assert "secret is sleep" in t and not t.lower().startswith("so today"), t
    assert title("Okay so um, we went there.", "Why do most people fail at this?") == "Why do most people fail at this?"


def test_fillers_stutters_and_fragments():
    assert title("So, um, I lost a million dollars in one day.") == "I lost a million dollars in one day"
    t = title("Bro bro bro this is insane!")
    assert t.lower().startswith("bro this is insane"), t
    t = title("Is truly what motivates me to go out and do it every single morning of my life.",
              "You have the passion to affect change.")
    assert t == "You have the passion to affect change", t


def test_run_on_speech_finds_the_reaction():
    t = title("bro what was that bro what the hell was that bro you can't be caught out here like that no way")
    assert t.lower().startswith(("what the hell", "no way")), t
    assert not t.lower().endswith(("can't", "the", "like")), t


def test_never_one_word_and_short_clip_fallback():
    t = title("He's.", "gone what")
    assert len(t.split()) >= 2, t
    t = title("Wow.")
    assert t in ("", "Wow"), t       # nothing usable: empty (banner skipped) or the one word with emphasis


def test_long_phrase_cut_cleanly():
    t = title("The biggest mistake you will ever make in your entire career is thinking that talent alone "
              "is going to carry you all the way to the top of the mountain")
    assert len(t.rstrip("…").split()) <= 9 and t.endswith("…"), t
    assert t.rstrip("…").split()[-1].lower() not in hook.STOP_END


def test_repeats_are_skipped_but_distinct_passages_kept():
    a = Candidate(0, 30, "appreciation from others keeps me motivated every single morning when nothing else works", 0, 0, score=0.9)
    rep = Candidate(200, 230, "appreciation from others keeps me motivated every single morning when nothing else works today", 1, 1, score=0.85)
    other = Candidate(60, 90, "teachers give students boring paperwork although passion makes learning genuinely exciting", 2, 2, score=0.5)
    sel = scoring.select([a, rep, other], 2)
    assert [c.start for c in sel] == [0, 60]
    assert [c.start for c in scoring.select_all([a, rep, other], min_score=0)] == [0, 60]


def test_no_network_without_keys():
    import os
    import urllib.request
    from shorts_creator import llm
    saved = {k: os.environ.pop(k) for k in list(os.environ) if k.endswith(("_API_KEY", "_TOKEN")) or k == "LLM_ORDER"}
    orig = urllib.request.urlopen
    urllib.request.urlopen = lambda *a, **k: (_ for _ in ()).throw(AssertionError("network used"))
    try:
        c, s = clip("Nobody tells you this, but the secret is sleep.")
        assert llm.rerank([c], "t", log=lambda m: None) is None
    finally:
        urllib.request.urlopen = orig
        os.environ.update(saved)


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
            print("ok", name)
    print(f"{n} passed")
