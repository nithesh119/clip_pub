"""ASS captions in several looks (all built with ASS override tags, rendered by libass):

  classic  - 2-4 words per line, current word highlighted (the original look, default)
  mrbeast  - big bold outlined words, 1-2 at a time, pop-in (scale overshoot)
  hormozi  - word by word: the active word turns yellow/green with a scale bounce
  karaoke  - a full line with a left-to-right colour sweep (\\kf)

Malayalam / Hindi (Devanagari) text automatically uses the bundled Noto Sans fonts (fonts/ is passed
to libass as fontsdir), so the glyphs render correctly on any PC.
"""
from __future__ import annotations

import re

STYLE = {
    "font": "Poppins ExtraBold", "size": 92, "primary": "&H00FFFFFF", "highlight": "&H0000E5FF",  # BGR yellow
    "outline_col": "&H00000000", "back": "&H80000000", "outline": 7, "shadow": 3, "margin_v": 560,
}


def _ts(t: float) -> str:
    t = max(t, 0)
    h, r = divmod(t, 3600)
    m, s = divmod(r, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def _clean(word: str) -> str:
    w = re.sub(r"[{}\\]", "", word)
    return w.upper()


def group_words(words, max_words=3, max_chars=16, max_gap=0.45):
    groups, cur = [], []
    for i, w in enumerate(words):
        if cur:
            chars = sum(len(x["word"]) + 1 for x in cur) + len(w["word"])
            if len(cur) >= max_words or chars > max_chars or w["start"] - cur[-1]["end"] > max_gap:
                groups.append(cur)
                cur = []
        cur.append(w)
        if re.search(r"[.!?,;:]$", w["word"]):
            groups.append(cur)
            cur = []
    if cur:
        groups.append(cur)
    return groups


CAPTION_STYLES = ("classic", "mrbeast", "hormozi", "karaoke")
COLORS = {   # highlight colours, ASS &HBBGGRR
    "yellow": "&H0000E5FF", "green": "&H0033FF66", "red": "&H003838FF", "cyan": "&H00FFE600",
    "pink": "&H00B469FF", "orange": "&H00008CFF", "white": "&H00FFFFFF",
}
POSITIONS = {"bottom": 560, "lower": 300, "middle": 820}
FONTS = {"poppins": "Poppins ExtraBold", "poppins black": "Poppins Black"}
SCRIPT_FONTS = [(re.compile("[\u0D00-\u0D7F]"), "Noto Sans Malayalam"),
                (re.compile("[\u0900-\u097F]"), "Noto Sans Devanagari")]


def script_font(text: str) -> str | None:
    """Bundled Noto font for Malayalam / Devanagari text, else None."""
    for rx, font in SCRIPT_FONTS:
        if rx.search(text or ""):
            return font
    return None


def is_latin(text: str) -> bool:
    return not re.search(r"[^\x00-\u024F\s\d\W]", text or "")


def build_ass(words, clip_start: float, clip_end: float, style: dict | None = None, karaoke=True,
              uppercase=True, max_words=3, preset: str = "classic", font: str | None = None,
              color: str | None = None, position: str | None = None) -> str:
    """preset: classic | mrbeast | hormozi | karaoke. font/color/position: optional overrides."""
    preset = (preset or "classic").lower()
    if preset not in CAPTION_STYLES:
        preset = "classic"
    st = {**STYLE, **(style or {})}
    if position in POSITIONS and not (style or {}).get("margin_v"):
        st["margin_v"] = POSITIONS[position]
    if color in COLORS:
        st["highlight"] = COLORS[color]
    if font:
        st["font"] = FONTS.get(font.lower(), font)
    sample = " ".join(w["word"] for w in words if w["end"] > clip_start and w["start"] < clip_end)
    sf = script_font(sample)
    if sf:
        st["font"] = sf          # Malayalam / Hindi: Noto (Poppins has no such glyphs)
        uppercase = False
    if preset != "classic":
        return _build_styled(words, clip_start, clip_end, st, preset, uppercase, max_words, color, indic=bool(sf))
    ws = [{**w, "start": w["start"] - clip_start, "end": w["end"] - clip_start}
          for w in words if w["end"] > clip_start and w["start"] < clip_end]
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: {0 if sf else 2}
ScaledBorderAndShadow: yes

[V4+ Styles]
; Spacing must stay 0: any letter spacing disables libass shaping (breaks Hindi, Tamil, Arabic...)
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Caption,{st['font']},{st['size']},{st['primary']},{st['highlight']},{st['outline_col']},{st['back']},-1,0,0,0,100,100,0,0,1,{st['outline']},{st['shadow']},2,60,60,{st['margin_v']},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = []
    groups = group_words(ws, max_words=max_words)
    dur = clip_end - clip_start
    for gi, g in enumerate(groups):
        g_end = g[-1]["end"] + 0.25
        if gi + 1 < len(groups):
            g_end = min(g_end, groups[gi + 1][0]["start"])
        g_end = min(max(g_end, g[-1]["end"]), dur)
        toks = [_clean(w["word"]) if uppercase else re.sub(r"[{}\\]", "", w["word"]) for w in g]
        pop = r"{\fscx85\fscy85\t(0,90,\fscx100\fscy100)}"
        if not karaoke:
            lines.append(f"Dialogue: 0,{_ts(g[0]['start'])},{_ts(g_end)},Caption,,0,0,0,,{pop}{' '.join(toks)}")
            continue
        for wi, w in enumerate(g):
            s = g[0]["start"] if wi == 0 else w["start"]
            e = g[wi + 1]["start"] if wi + 1 < len(g) else g_end
            if e <= s:
                e = s + 0.05
            parts = []
            for k, t in enumerate(toks):
                if k == wi:
                    parts.append(r"{\c" + st["highlight"] + r"&\fscx112\fscy112}" + t + r"{\c" + st["primary"] + r"&\fscx100\fscy100}")
                else:
                    parts.append(t)
            prefix = pop if wi == 0 else ""
            lines.append(f"Dialogue: 0,{_ts(s)},{_ts(e)},Caption,,0,0,0,,{prefix}{' '.join(parts)}")
    return header + "\n".join(lines) + "\n"


def _header(st, secondary=None, wrap=2):
    """wrap 2 = never wrap (short groups); 0 = libass wraps a line that would not fit (long karaoke / Indic lines)."""
    sec = secondary or st["highlight"]
    return f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: {wrap}
ScaledBorderAndShadow: yes

[V4+ Styles]
; Spacing must stay 0: any letter spacing disables libass shaping (breaks Hindi, Tamil, Arabic...)
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Caption,{st['font']},{st['size']},{st['primary']},{sec},{st['outline_col']},{st['back']},-1,0,0,0,100,100,0,0,1,{st['outline']},{st['shadow']},2,60,60,{st['margin_v']},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def _rel_words(words, clip_start, clip_end):
    return [{**w, "start": w["start"] - clip_start, "end": w["end"] - clip_start}
            for w in words if w["end"] > clip_start and w["start"] < clip_end]


def _tok(w, uppercase):
    t = re.sub(r"[{}\\]", "", w["word"]).strip()
    return t.upper() if uppercase else t


def _group_end(groups, gi, dur, tail=0.25):
    g = groups[gi]
    e = g[-1]["end"] + tail
    if gi + 1 < len(groups):
        e = min(e, groups[gi + 1][0]["start"])
    return min(max(e, g[-1]["end"]), dur)


def _build_styled(words, clip_start, clip_end, st, preset, uppercase, max_words, color, indic=False):
    ws = _rel_words(words, clip_start, clip_end)
    k = 0.7 if indic else 1.0      # Malayalam / Devanagari glyphs are wider per character: shorter lines
    dur = clip_end - clip_start
    lines = []
    if preset == "mrbeast":
        st = {**st, "size": int(st["size"] * 1.35), "outline": 11, "shadow": 5}
        if st["font"].startswith("Poppins"):
            st["font"] = "Poppins Black"
        groups = group_words(ws, max_words=2, max_chars=int(12 * k), max_gap=0.35)
        alt = [st["primary"], st["highlight"]]
        for gi, g in enumerate(groups):
            e = _group_end(groups, gi, dur, 0.15)
            col = alt[gi % 2] if color != "white" else st["primary"]
            pop = r"{\c" + col + r"&\fscx40\fscy40\t(0,80,\fscx118\fscy118)\t(80,150,\fscx100\fscy100)}"
            lines.append(f"Dialogue: 0,{_ts(g[0]['start'])},{_ts(e)},Caption,,0,0,0,,{pop}"
                         + " ".join(_tok(w, uppercase) for w in g))
        return _header(st, wrap=0 if indic else 2) + "\n".join(lines) + "\n"
    if preset == "hormozi":
        st = {**st, "outline": 8, "shadow": 2}
        hl = [st["highlight"], COLORS["green"] if st["highlight"] != COLORS["green"] else COLORS["yellow"]]
        groups = group_words(ws, max_words=max(2, min(max_words, 3)), max_chars=int(16 * k))
        n = 0
        for gi, g in enumerate(groups):
            g_end = _group_end(groups, gi, dur)
            toks = [_tok(w, uppercase) for w in g]
            for wi, w in enumerate(g):
                s = g[0]["start"] if wi == 0 else w["start"]
                e = g[wi + 1]["start"] if wi + 1 < len(g) else g_end
                e = max(e, s + 0.05)
                c = hl[n % 2]
                n += 1
                parts = []
                for k, t in enumerate(toks):
                    if k == wi:
                        parts.append(r"{\c" + c + r"&\fscx100\fscy100\t(0,70,\fscx125\fscy125)\t(70,160,\fscx112\fscy112)}"
                                     + t + r"{\c" + st["primary"] + r"&\fscx100\fscy100}")
                    else:
                        parts.append(t)
                lines.append(f"Dialogue: 0,{_ts(s)},{_ts(e)},Caption,,0,0,0,,{' '.join(parts)}")
        return _header(st, wrap=0 if indic else 2) + "\n".join(lines) + "\n"
    # karaoke: whole line, colour sweep. With \kf text starts in SecondaryColour and fills to PrimaryColour.
    st = {**st, "size": int(st["size"] * 0.82), "outline": 6}
    groups = group_words(ws, max_words=6 if not indic else 4, max_chars=int(26 * k), max_gap=0.8)
    for gi, g in enumerate(groups):
        g_end = _group_end(groups, gi, dur, 0.4)
        parts, t = [], g[0]["start"]
        for wi, w in enumerate(g):
            nxt = g[wi + 1]["start"] if wi + 1 < len(g) else max(w["end"], t)
            cs = max(1, int(round((nxt - t) * 100)))
            parts.append(r"{\kf" + str(cs) + "}" + _tok(w, uppercase))
            t = nxt
        fade = r"{\fad(60,0)}" if g_end - g[0]["start"] >= 0.6 else ""   # no fade on very short lines (no dim flash)
        lines.append(f"Dialogue: 0,{_ts(g[0]['start'])},{_ts(g_end)},Caption,,0,0,0,," + fade + " ".join(parts))
    head = _header({**st, "primary": st["highlight"]}, secondary=st["primary"], wrap=0)
    return head + "\n".join(lines) + "\n"
