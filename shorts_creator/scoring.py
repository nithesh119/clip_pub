"""Find the most engaging ("viral") segments of a transcript.

1. Words -> sentences (punctuation / long pauses).
2. Candidate windows = runs of whole sentences whose duration is in [min, max],
   so every clip starts and ends on a sentence boundary.
3. Each window gets a heuristic score from text + audio features.
4. Optionally an LLM re-ranks the top candidates (see llm.py).
5. Greedy non-overlapping selection of the best N.
"""
from __future__ import annotations

import math
import re
import wave
from dataclasses import dataclass, field, asdict

import numpy as np

HOOK_PATTERNS = [
    r"^(what|why|how|who|when|where|is|are|do|does|did|can|could|would|should|have you)\b",
    r"\b(imagine|picture this|here'?s (the|what|why|how)|the (secret|truth|problem|reason|key|trick) (is|to|was))\b",
    r"\b(nobody|no one|everyone|most people|the biggest|the worst|the best|the only|never|always)\b",
    r"\b(i (was|had|never|realized|learned|discovered)|let me tell you|story)\b",
    r"\b(you (need|should|have to|won'?t|can'?t|don'?t)|stop|don'?t)\b",
    r"\b(mistake|wrong|lie|myth|actually|surprising|shocking|crazy|insane|changed my life)\b",
    r"\d",
]
POWER_WORDS = set("""
amazing incredible insane crazy shocking secret truth love hate fear afraid scared happy sad angry
powerful success fail failure failed mistake mistakes money rich poor million billion free best worst
never always everyone nobody biggest huge massive dream dreams life death die died kill change changed
believe impossible proven proof simple easy hard hardest difficult problem solution hack trick wrong
right important remember forget dangerous risk win won lose lost beautiful terrible horrible brilliant
genius stupid wow unbelievable literally honestly seriously exactly finally first last only ever
""".split())
FILLERS = {"um", "uh", "er", "ah", "like", "hmm", "mm"}
WEAK_STARTS = {"and", "but", "so", "because", "or", "which", "that", "then", "also"}


@dataclass
class Sentence:
    start: float
    end: float
    text: str
    words: list = field(default_factory=list)


@dataclass
class Candidate:
    start: float
    end: float
    text: str
    s_idx: int
    e_idx: int
    score: float = 0.0
    features: dict = field(default_factory=dict)
    llm_score: float | None = None
    title: str = ""
    reason: str = ""
    quality: float | None = None   # 0-1 rating compared with --min-score
    virality: int | None = None    # 0-100 shown on the clip cards
    virality_reason: str = ""

    @property
    def duration(self):
        return self.end - self.start

    def to_dict(self):
        d = asdict(self)
        d["duration"] = round(self.duration, 2)
        return d


def build_sentences(words: list[dict], max_len: float = 18.0, gap: float = 1.0) -> list[Sentence]:
    sents, cur = [], []
    for i, w in enumerate(words):
        cur.append(w)
        nxt = words[i + 1] if i + 1 < len(words) else None
        end_punct = bool(re.search(r"[.!?…]['\"”)]?$", w["word"]))
        long_gap = nxt is not None and nxt["start"] - w["end"] > gap
        too_long = cur[-1]["end"] - cur[0]["start"] > max_len and re.search(r"[,;:]$", w["word"])
        if end_punct or long_gap or too_long or nxt is None:
            sents.append(Sentence(cur[0]["start"], cur[-1]["end"], " ".join(x["word"] for x in cur), cur))
            cur = []
    return sents


def loudness_profile(wav_path: str, hop: float = 0.25):
    """Return (rms_db array, hop seconds) for a mono 16-bit wav. Reads in blocks (3 h audio = ~43k values,
    not a 700 MB float array)."""
    out = []
    with wave.open(str(wav_path), "rb") as wf:
        sr = wf.getframerate()
        n = int(sr * hop)
        if n == 0:
            return np.zeros(1), hop
        block = n * 240                                  # 60 s per read
        while True:
            raw = wf.readframes(block)
            if not raw:
                break
            data = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
            k = len(data) // n
            if k == 0:
                break
            frames = data[: k * n].reshape(-1, n)
            out.append(np.sqrt((frames ** 2).mean(axis=1) + 1e-10))
    if not out:
        return np.zeros(1), hop
    rms = np.concatenate(out)
    return 20 * np.log10(rms + 1e-10), hop


def _tokens(text):
    return re.findall(r"[a-z0-9']+", text.lower())


def heuristic_features(c: Candidate, sents: list[Sentence], db, hop, stats) -> dict:
    text = c.text
    toks = _tokens(text)
    n = max(len(toks), 1)
    first = " ".join(_tokens(sents[c.s_idx].text)[:14])
    hook = sum(1 for p in HOOK_PATTERNS if re.search(p, first)) / 3.0
    power = sum(1 for t in toks if t in POWER_WORDS) / n * 12
    qe = (text.count("?") + text.count("!")) / max(c.e_idx - c.s_idx + 1, 1)
    numbers = min(len(re.findall(r"\b\d[\d,.%]*\b|\b(hundred|thousand|million|billion|percent)\b", text.lower())) / 3, 1)
    you = sum(1 for t in toks if t in ("you", "your", "you're", "yourself")) / n * 15
    fillers = sum(1 for t in toks if t in FILLERS) / n * 10
    pace = n / max(c.duration, 1e-3)
    pace_rel = (pace - stats["pace_med"]) / (stats["pace_std"] + 1e-6)
    seg = db[int(c.start / hop): max(int(c.end / hop), int(c.start / hop) + 1)]
    voiced = seg[seg > stats["db_floor"]] if len(seg) else seg
    loud = ((voiced.mean() if len(voiced) else stats["db_med"]) - stats["db_med"]) / (stats["db_std"] + 1e-6)
    dynamics = (voiced.std() / (stats["db_std"] + 1e-6)) if len(voiced) > 2 else 0
    first_tok = (_tokens(sents[c.s_idx].text) or [""])[0]
    weak_start = 1.0 if first_tok in WEAK_STARTS else 0.0
    ends_clean = 1.0 if re.search(r"[.!?]['\"”]?$", text.strip()) else 0.0
    target = stats["target"]
    dur_pref = math.exp(-((c.duration - target) / (target * 0.6)) ** 2)
    return {
        "hook": min(hook, 1), "power": min(power, 1), "q_excl": min(qe, 1), "numbers": numbers,
        "you": min(you, 1), "fillers": min(fillers, 1), "pace": float(np.clip(pace_rel / 2, -1, 1)),
        "loudness": float(np.clip(loud / 2, -1, 1)), "dynamics": float(np.clip(dynamics - 0.5, -1, 1)),
        "weak_start": weak_start, "ends_clean": ends_clean, "duration_pref": dur_pref,
    }


WEIGHTS = {"hook": 0.24, "power": 0.14, "q_excl": 0.08, "numbers": 0.07, "you": 0.07, "fillers": -0.10,
           "pace": 0.07, "loudness": 0.12, "dynamics": 0.05, "weak_start": -0.12, "ends_clean": 0.05,
           "duration_pref": 0.08}


def generate_candidates(sents: list[Sentence], min_len: float, max_len: float) -> list[Candidate]:
    cands = []
    for i in range(len(sents)):
        for j in range(i, len(sents)):
            dur = sents[j].end - sents[i].start
            if dur > max_len:
                break
            if dur >= min_len:
                cands.append(Candidate(sents[i].start, sents[j].end,
                                       " ".join(s.text for s in sents[i:j + 1]), i, j))
    return cands


def score_candidates(cands, sents, words, wav_path, min_len, max_len):
    db, hop = loudness_profile(wav_path)
    floor = np.percentile(db, 20) if len(db) > 5 else -60
    voiced = db[db > floor] if len(db) > 5 else db
    paces = [len(_tokens(s.text)) / max(s.end - s.start, 0.3) for s in sents if s.end - s.start > 1]
    stats = {"db_med": float(np.median(voiced)), "db_std": float(np.std(voiced) or 1), "db_floor": float(floor),
             "pace_med": float(np.median(paces) if paces else 2.5), "pace_std": float(np.std(paces) if paces else 1),
             "target": min(max((min_len + max_len) / 2, min_len), 45)}
    for c in cands:
        c.features = heuristic_features(c, sents, db, hop, stats)
        c.score = sum(WEIGHTS[k] * v for k, v in c.features.items())
    return cands


def _bag(c):
    b = getattr(c, "_bag", None)
    if b is None:
        b = {w for w in _tokens(c.text) if len(w) > 3}      # content words only (no "the", "and", "you")
        try:
            c._bag = b
        except AttributeError:
            pass
    return b


def is_repeat(c, chosen, thresh=0.7):
    """Mostly the same words as a clip already picked (replays, repeated intros, looped segments) -> skip.
    Containment of content words: real distinct passages measured <= 0.67, replays ~1.0."""
    a = _bag(c)
    if len(a) < 8:
        return False
    for o in chosen:
        b = _bag(o)
        if len(b) >= 8 and len(a & b) / min(len(a), len(b)) >= thresh:
            return True
    return False


def select(cands: list[Candidate], n: int, min_gap: float = 1.0) -> list[Candidate]:
    chosen = []
    for c in sorted(cands, key=lambda x: x.score, reverse=True):
        if all(c.end + min_gap <= o.start or c.start >= o.end + min_gap for o in chosen) and not is_repeat(c, chosen):
            chosen.append(c)
        if len(chosen) >= n:
            break
    return sorted(chosen, key=lambda x: x.start)


def top_unique(cands, k):
    """Top-k candidates with limited overlap, used as the LLM shortlist."""
    out = []
    for c in sorted(cands, key=lambda x: x.score, reverse=True):
        if all(min(c.end, o.end) - max(c.start, o.start) < 0.5 * min(c.duration, o.duration) for o in out) \
                and not is_repeat(c, out, 0.85):
            out.append(c)
        if len(out) >= k:
            break
    return out


def normalise_quality(cands):
    """Heuristic-only quality: min-max of the heuristic score across all candidates (0-1)."""
    if not cands:
        return
    hs = [c.score for c in cands]
    lo, hi = min(hs), max(hs)
    for c in cands:
        if c.quality is None:
            c.quality = (c.score - lo) / (hi - lo + 1e-9)


def select_all(cands, min_score=0.55, cap=50, min_gap=1.0):
    """"All good moments": every non-overlapping window whose quality >= min_score, best first,
    at most `cap`. Always returns at least the single best window."""
    chosen = []
    for c in sorted(cands, key=lambda x: x.score, reverse=True):
        if len(chosen) >= cap:
            break
        q = c.quality if c.quality is not None else 0.0
        if q < min_score and chosen:
            continue
        if all(c.end + min_gap <= o.start or c.start >= o.end + min_gap for o in chosen) and not is_repeat(c, chosen):
            chosen.append(c)
    return sorted(chosen, key=lambda x: -x.score)
