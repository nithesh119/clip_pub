"""Most-viral highlight selection: heatmap, audio, sponsor/intro penalties, sentence boundaries."""
import wave

import numpy as np

from shorts_creator import highlights as hl, scoring


def _sents(n=12, step=10.0):
    words = []
    for i in range(n):
        for k in range(5):
            t = i * step + k * 1.8
            words.append({"word": ("Why" if k == 0 else f"word{i}{k}") + ("." if k == 4 else ""), "start": t, "end": t + 1.5})
    return scoring.build_sentences(words), words


def _wav(path, seconds=120, loud_from=50, loud_to=70, sr=16000):
    t = np.arange(int(seconds * sr)) / sr
    amp = np.where((t >= loud_from) & (t < loud_to), 0.6, 0.08)
    rng = np.random.default_rng(0)
    data = (amp * rng.standard_normal(len(t)) * 32767 * 0.5).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr); w.writeframes(data.tobytes())


def _cands():
    sents, words = _sents()
    c = scoring.generate_candidates(sents, 15, 40)
    for x in c:
        x.score = 0.5
        x.features = {"hook": 0.5, "weak_start": 0.0}
    return c, sents, words


def test_heatmap_most_replayed_wins():
    c, sents, words = _cands()
    heat = [{"start_time": i * 2.0, "end_time": i * 2.0 + 2.0, "value": 1.0 if 60 <= i * 2 < 90 else 0.1} for i in range(60)]
    used = hl.rescore(c, sents, heatmap=heat, duration=120, log=lambda m: None, use_scenes=False)
    assert used["heatmap"]
    best = max(c, key=lambda x: x.score)
    assert best.end > 55 and best.start < 95 and (best.start + best.end) / 2 > 50
    top = scoring.select(c, 1)[0]
    assert 50 <= (top.start + top.end) / 2 <= 95


def test_audio_bursts_raise_score(tmp_path):
    wav = tmp_path / "a.wav"
    _wav(wav)
    c, sents, _ = _cands()
    hl.rescore(c, sents, wav=str(wav), duration=120, log=lambda m: None, use_scenes=False)
    inside = [x.score for x in c if x.start >= 50 and x.end <= 70]
    outside = [x.score for x in c if x.end <= 45 or x.start >= 75]
    assert inside and outside and np.mean(inside) > np.mean(outside)


def test_sponsor_and_intro_penalty_and_boundaries():
    c, sents, _ = _cands()
    hl.rescore(c, sents, duration=120, segments=[(0, 30, "intro"), (40, 60, "sponsor")], log=lambda m: None,
               use_scenes=False)
    clean = [x.score for x in c if x.start >= 62]
    sponsored = [x.score for x in c if x.start >= 40 and x.end <= 60]
    assert np.mean(clean) > np.mean(sponsored)
    starts = {round(s.start, 3) for s in sents}
    ends = {round(s.end, 3) for s in sents}
    for x in scoring.select(c, 3):
        assert round(x.start, 3) in starts and round(x.end, 3) in ends   # snapped to sentence ends


def test_sponsor_phrase_in_text():
    c, sents, _ = _cands()
    c[0].text = "This video is sponsored by Acme. Try it now."
    before = c[0].score
    hl.rescore(c, sents, duration=120, log=lambda m: None, use_scenes=False)
    others = [x for x in c[1:] if not (x.start < 30 or x.end > 100)]
    assert c[0].features["highlight_penalty"] >= 0.35
    assert others


def test_overlapping_segments_deduped():
    c, sents, _ = _cands()
    heat = [{"start_time": i * 2.0, "end_time": i * 2.0 + 2.0, "value": 1.0 if 60 <= i * 2 < 90 else 0.2} for i in range(60)]
    hl.rescore(c, sents, heatmap=heat, duration=120, log=lambda m: None, use_scenes=False)
    picked = scoring.select(c, 4)
    for i, a in enumerate(picked):
        for b in picked[i + 1:]:
            assert a.end <= b.start or b.end <= a.start


def test_heatmap_track_ignores_bad_data():
    assert hl.heatmap_track(None) is None
    assert hl.heatmap_track([{"start_time": 0}]) is None


def test_chapter_intro_outro():
    segs = hl.chapter_segments([{"start_time": 0, "end_time": 20, "title": "Intro"},
                                {"start_time": 20, "end_time": 100, "title": "The story"},
                                {"start_time": 100, "end_time": 120, "title": "Outro"}])
    assert [(a, b) for a, b, _ in segs] == [(0, 20), (100, 120)]
