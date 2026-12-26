"""Arma los subtítulos (formato ASS) con la palabra que se está diciendo resaltada."""
from __future__ import annotations

import re
import textwrap

from app.prefs import DEFAULT, POSITIONS, SIZES

THIN = {"Verdana", "Comic Sans MS", "Georgia"}  # estas necesitan negrita para leerse sobre el video

HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Sub,{font},{size},{color},{color},&H00000000,&H80000000,{bold},0,0,0,100,100,0,0,1,7,2,5,90,90,0,1
Style: Titulo,Segoe UI Semibold,66,&H00FFFFFF,&H00FFFFFF,&H50000000,&H78000000,0,0,0,0,100,100,0,0,1,3,2,8,70,70,250,1
Style: Final,{font},92,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,{bold},0,0,0,100,100,0,0,1,6,2,5,90,90,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def stamp(seconds: float) -> str:
    cs = max(0, round(seconds * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def clean(text: str) -> str:
    return text.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ").strip()


def plain(text: str) -> str:
    """Como se ve en el video: en minúscula y sin puntuación, salvo "?". Quedan los asteriscos de las palabras
    censuradas, los signos como % o $ y los separadores de un número (10:30, 3,5)."""
    text = re.sub(r"(?<=\w)[-–—](?=\w)", " ", text.lower())
    return " ".join(re.sub(r"(?!(?<=\d)[.,:](?=\d))[^\w\s?*%$€&+@#/°]|_", "", text).split())


def group_words(words: list[dict], max_words: int = 4, max_chars: int = 20) -> list[list[dict]]:
    """Junta las palabras en grupos cortos, cortando en las pausas y al final de cada frase."""
    groups: list[list[dict]] = []
    for word in words:
        cur = groups[-1] if groups else None
        if (cur is None or word.get("first") or len(cur) >= max_words
                or sum(len(w["text"]) + 1 for w in cur) + len(word["text"]) > max_chars
                or word["start"] - cur[-1]["end"] > 0.6
                or cur[-1]["text"].endswith((".", "!", "?", ","))):
            groups.append([word])
        else:
            cur.append(word)
    return groups


def ass_color(value: str) -> str:
    """#rrggbb a formato ASS, que va azul-verde-rojo."""
    return f"&H00{value[5:7]}{value[3:5]}{value[1:3]}&".upper()


def build_ass(words: list[dict], title: str, duration: float, style: dict | None = None,
              end: tuple[str, float, float] | None = None, end_top: int | None = None) -> str:
    """`duration` es lo que dura el vlog en el short. `end` es (texto, desde, hasta) de la tarjeta final.
    Con `end_top`, ese texto empieza a esa altura y crece hacia abajo, para dejarle lugar a la foto."""
    style = DEFAULT | (style or {})
    size, y = SIZES[style["size"]], POSITIONS[style["position"]]
    bright, normal = ass_color(style["highlight"]), ass_color(style["color"])
    events = []
    if end:
        lines = r"\N".join(textwrap.wrap(clean(end[0]), 18)[:4])
        middle = 960 if end[1] >= duration or style["position"] != "centro" else 620
        place = f"\\pos(540,{middle})" if end_top is None else f"\\an8\\pos(540,{end_top})"
        events.append(f"Dialogue: 2,{stamp(end[1])},{stamp(end[2])},Final,,0,0,0,,{{{place}\\fad(200,0)}}{lines}")
    if title.strip():
        lines = r"\N".join(textwrap.wrap(clean(title), 28)[:2])
        events.append(f"Dialogue: 1,{stamp(0)},{stamp(min(3.5, duration))},Titulo,,0,0,0,,{{\\fad(250,350)}}{lines}")
    groups = group_words(words, max_chars=int(20 * 84 / size))
    for g, group in enumerate(groups):
        limit = groups[g + 1][0]["start"] if g + 1 < len(groups) else duration
        for i, word in enumerate(group):
            start = word["start"]
            end = group[i + 1]["start"] if i + 1 < len(group) else min(word["end"] + 0.35, limit)
            if end - start < 0.01:
                continue
            parts = []
            for j, other in enumerate(group):
                text = plain(other["text"])
                if not text:  # era solo un signo
                    continue
                parts.append(f"{{\\c{bright}\\fscx107\\fscy107}}{text}{{\\c{normal}\\fscx100\\fscy100}}" if i == j else text)

            if not parts:
                continue
            events.append(f"Dialogue: 0,{stamp(start)},{stamp(end)},Sub,,0,0,0,,{{\\pos(540,{y})}}{' '.join(parts)}")
    return HEADER.format(font=style["font"], size=size, color=normal.rstrip("&"),
                         bold=-1 if style["font"] in THIN else 0) + "\n".join(events) + "\n"


def retime(segment: dict, text: str) -> dict:
    """Cambia el texto de una frase. Si cambia la cantidad de palabras, reparte el tiempo según su largo."""
    new = text.split()
    old = segment["words"]
    if len(new) == len(old):
        words = [{**w, "text": t, "p": 1.0} for w, t in zip(old, new)]
    else:
        start = old[0]["start"] if old else segment["start"]
        end = old[-1]["end"] if old else segment["end"]
        total = sum(len(t) + 1 for t in new) or 1
        words, at = [], start
        for t in new:
            step = (end - start) * (len(t) + 1) / total
            words.append({"start": round(at, 3), "end": round(at + step, 3), "text": t})
            at += step
    return {**segment, "text": " ".join(new), "words": words}
