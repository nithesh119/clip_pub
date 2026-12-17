"""Virality score 0-100 and a one-line reason for each clip.

Heuristic parts (from scoring.heuristic_features): hook strength, emotion, surprise, completeness and
pacing. When an AI rated the clip (llm_score 0-1) the score is 60% AI + 40% heuristic and the AI's
reason is used.
"""
from __future__ import annotations

PARTS = {"hook": 0.28, "emotion": 0.22, "surprise": 0.15, "completeness": 0.18, "pacing": 0.17}
GOOD = {"hook": "strong hook", "emotion": "high emotion", "surprise": "surprising moment",
        "completeness": "complete story", "pacing": "fast pacing"}
WEAK = {"hook": "weak opening", "emotion": "low energy", "surprise": "few surprises",
        "completeness": "ends abruptly", "pacing": "slow pacing"}


def _c(x):
    return max(0.0, min(1.0, float(x)))


def components(f: dict) -> dict:
    f = f or {}
    g = lambda k, d=0.0: float(f.get(k, d) or 0.0)  # noqa: E731
    return {
        "hook": _c(0.55 * g("hook") + 0.25 * (1 - g("weak_start")) + 0.2 * g("you")),
        "emotion": _c(0.4 * g("power") + 0.35 * (g("loudness") + 1) / 2 + 0.25 * g("q_excl")),
        "surprise": _c(0.4 * g("numbers") + 0.3 * g("q_excl") + 0.3 * (g("dynamics") + 1) / 2),
        "completeness": _c(0.6 * g("ends_clean") + 0.4 * (1 - g("weak_start"))),
        "pacing": _c(0.45 * (g("pace") + 1) / 2 + 0.35 * g("duration_pref", 0.5) + 0.2 * (1 - g("fillers"))),
    }


def heuristic_score(f: dict) -> tuple[int, str]:
    comp = components(f)
    raw = sum(PARTS[k] * v for k, v in comp.items())
    score = int(round(100 * _c(0.15 + raw * 1.1)))
    top = sorted(comp, key=lambda k: -comp[k])
    good = [GOOD[k] for k in top[:2] if comp[k] >= 0.45]
    weak = [WEAK[k] for k in top[::-1][:1] if comp[k] < 0.3]
    reason = (" + ".join(good) or "steady talking moment").capitalize()
    if weak:
        reason += f"; {weak[0]}"
    return score, reason


def score(c) -> tuple[int, str]:
    """(0-100, reason) for a scoring.Candidate or a dict with features/llm_score/reason."""
    get = (lambda k, d=None: c.get(k, d)) if isinstance(c, dict) else (lambda k, d=None: getattr(c, k, d))
    h, reason = heuristic_score(get("features") or {})
    llm_score = get("llm_score")
    if llm_score is not None:
        v = int(round(0.6 * 100 * _c(llm_score) + 0.4 * h))
        ai_reason = (get("reason") or "").strip()
        return v, (ai_reason[:140] if ai_reason else reason)
    return h, reason
