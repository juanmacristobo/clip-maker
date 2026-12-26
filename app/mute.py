"""Silencia un pedacito de las palabras que pueden traer problemas en TikTok y las tapa en los subtítulos.

TikTok no publica una lista oficial, así que esta es solo un punto de partida. Se edita desde la
pantalla de inicio. Cada línea es una palabra o una frase; con * al final vale cualquier terminación, y con # adelante no se usa.
"""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

DEFAULT = """puto
puta
putos
putas
trolo
trola
trolos
trolas
maricón
maricones
marica
maricas
travuco
travucos
mogólico
mogólica
mogólicos
mogólicas
sudaca
sudacas
negro de mierda
negra de mierda
negros de mierda
pija
pijas
concha
conchas
pete
petes
garchar
porno
matar
suicid*
muerte
muertes
secuestr*
narco*
balacera*
tiroteo*
tortur*
"""


@lru_cache(maxsize=50_000)
def normal(text: str) -> str:
    """Minúsculas, sin signos y sin acentos (la ñ se conserva)."""
    text = text.lower().replace("ñ", "\0")
    text = "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c))
    return re.sub(r"[^\w]", "", text.replace("\0", "ñ"))


def parse(text: str) -> list[list[tuple[str, bool]]]:
    """Cada línea se convierte en una serie de (palabra, vale_cualquier_terminación)."""
    rules = []
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            continue
        rule = [(normal(t), t.endswith("*")) for t in line.split() if normal(t)]
        if rule:
            rules.append(rule)
    return rules


def find(words: list[dict], rules: list[list[tuple[str, bool]]]) -> set[int]:
    """Posiciones de las palabras que hay que silenciar."""
    plain = [normal(w["text"]) for w in words]
    hits: set[int] = set()
    for i in range(len(plain)):
        for rule in rules:
            part = plain[i:i + len(rule)]
            if len(part) == len(rule) and all(p.startswith(r) if any_end else p == r for p, (r, any_end) in zip(part, rule)):
                # En una frase se tapan solo las palabras con peso ("negro de mierda": no el "de")
                hits.update(k for k in range(i, i + len(rule)) if len(rule) == 1 or len(plain[k]) > 3)
    return hits


def hide(text: str) -> str:
    """Tapa un pedacito del medio, para que se siga entendiendo: puto -> p*to"""
    letters = [i for i, c in enumerate(text) if c.isalnum()]
    if len(letters) < 2:
        return text
    covered = set(letters[1:1 + max(1, round(len(letters) * 0.35))])
    return "".join("*" if i in covered else c for i, c in enumerate(text))


def hide_in_text(text: str, rules: list[list[tuple[str, bool]]]) -> str:
    words = [{"text": t} for t in text.split()]
    hits = find(words, rules)
    return " ".join(hide(w["text"]) if i in hits else w["text"] for i, w in enumerate(words))
