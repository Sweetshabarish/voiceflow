"""Instant, rule-based dictation polish that runs on this PC with no model.

It removes spoken fillers and stutters, applies spoken commands such as
"new line", applies the personal dictionary and snippets, and tidies spacing
and capitals. It never translates, summarizes or invents words, and it leaves
Hindi, Tamil and Telugu text untouched apart from dictionary/snippet matches.
"""
from __future__ import annotations

import re

MAX_PAIRS = 300
_FILLER = re.compile(
    r"(?<![\w'’-])(?:u+m+|u+h+m*|e+r+m+|h+m{2,}|m+h+m+|mm+)(?![\w'’-])[,.!?…]*", re.IGNORECASE)
_SAFE_DOUBLES = ("the", "a", "an", "i", "to", "and", "of", "in", "is", "it", "we", "you", "my", "for", "on", "so", "but")
_DOUBLE = re.compile(r"(?<![\w'’-])(" + "|".join(_SAFE_DOUBLES) + r")(?:[ ,]+\1)+(?![\w'’-])", re.IGNORECASE)
_TRIPLE = re.compile(r"(?<![\w'’-])([^\W\d_]+)(?:[ ,]+\1){2,}(?![\w'’-])", re.IGNORECASE | re.UNICODE)
_SCRATCH = re.compile(r"[^.!?\n]*[.!?]?\s*(?<!\w)scratch that(?!\w)[,.!?]*\s*", re.IGNORECASE)
_EDGE = r"[ \t,.;:!?]*"
_COMMANDS = (
    (re.compile(_EDGE + r"(?:(?<!\w)(?:new line|next line|newline)(?!\w)" + _EDGE + r")?(?<!\w)bullet point(?!\w)" + _EDGE, re.IGNORECASE), "\n• "),
    (re.compile(_EDGE + r"(?<!\w)new paragraph(?!\w)" + _EDGE, re.IGNORECASE), "\n\n"),
    (re.compile(_EDGE + r"(?<!\w)(?:new line|next line|newline)(?!\w)" + _EDGE, re.IGNORECASE), "\n"),
    (re.compile(r"[ \t,.]*(?<!\w)full stop(?!\w)[ \t,.]*", re.IGNORECASE), ". "),
    (re.compile(r"[ \t,.?]*(?<!\w)question mark(?!\w)[ \t,.?]*", re.IGNORECASE), "? "),
    (re.compile(r"[ \t,.!]*(?<!\w)exclamation (?:mark|point)(?!\w)[ \t,.!]*", re.IGNORECASE), "! "),
    (re.compile(r"[ \t,]*(?<!\w)comma(?!\w)[ \t,.]*", re.IGNORECASE), ", "),
)


def parse_pairs(text: object) -> list[tuple[str, str]]:
    """Parse "spoken => written" lines. Blank, malformed and # lines are skipped."""
    pairs: list[tuple[str, str]] = []
    if not isinstance(text, str):
        return pairs
    for line in text.replace("\x00", "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        for separator in ("=>", "->", "="):
            if separator in line:
                spoken, written = line.split(separator, 1)
                spoken, written = " ".join(spoken.split()), written.strip()
                if spoken and written:
                    pairs.append((spoken, written.replace("\\n", "\n").replace("\\t", "\t")))
                break
        if len(pairs) >= MAX_PAIRS:
            break
    # Longer phrases win over their own prefixes ("ener core plus" before "ener core").
    return sorted(pairs, key=lambda pair: -len(pair[0]))


def _phrase_pattern(spoken: str) -> re.Pattern:
    words = [re.escape(word) for word in re.split(r"[\s-]+", spoken) if word]
    return re.compile(r"(?<![\w])" + r"[\s-]*".join(words) + r"(?![\w])", re.IGNORECASE | re.UNICODE)


def apply_pairs(text: str, pairs: list[tuple[str, str]], snippets: bool = False) -> str:
    for spoken, written in pairs:
        pattern = _phrase_pattern(spoken)
        if snippets:
            # A snippet that already ends a sentence or line absorbs the
            # punctuation the recognizer added after the spoken trigger.
            tail = r"[.,!?]*" if written[-1:] in ".!?:\n" else ""
            text = re.sub(pattern.pattern + tail, lambda _match, value=written: value, text, flags=pattern.flags)
        else:
            text = pattern.sub(lambda _match, value=written: value, text)
    return text


def _capitalize(text: str) -> str:
    text = re.sub(r"(?<![\w'’])i(?=(?:['’](?:m|ll|ve|d))?(?![\w'’]))", "I", text)
    def upper(match):
        return match.group(1) + match.group(2).upper()
    text = re.sub(r"(^[\s•\"'“‘(\[]*|[.!?…][\"'”’)\]]*[ \t]+|\n[\s•]*)([^\W\d_])", upper, text, flags=re.UNICODE)
    return text


def _tidy(text: str) -> str:
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" +([,.;:!?])", r"\1", text)          # no space before punctuation
    text = re.sub(r",(?:\s*,)+", ",", text)               # ", ," left by a removed filler
    text = re.sub(r",\s*([.!?])", r"\1", text)            # ",." -> "."
    text = re.sub(r"([.!?])[ \t]*[,.](?!\.)(?=\s|$)", r"\1", text)  # ". ," or ".." -> "."
    text = re.sub(r"[ \t]*\n[ \t]*", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"^[ \t]*[,.;:]+[ \t]*", "", text)      # leading punctuation after a filler
    text = re.sub(r"(\n)[,.;:]+[ \t]*", r"\1", text)
    return text.strip(" \t")


def polish_live(text: str, settings: dict | None = None) -> str:
    """Tidy words that are still being spoken.

    Only changes that stay put as more words arrive are applied (fillers,
    capitals, dictionary). Spoken commands, snippets and line breaks wait for
    the closing correction, so the live text never jumps around.
    """
    options = dict(settings or {}, voice_commands=False, snippets="")
    result = polish(text, options, _closing=False)
    return result.replace("\n", " ")


def polish(text: str, settings: dict | None = None, _closing: bool = True) -> str:
    """Return polished dictation. On any internal doubt the input words are kept."""
    settings = settings or {}
    if not isinstance(text, str) or not text.strip():
        return ""
    original = " ".join(text.split())
    result = original
    if settings.get("smart_format", True):
        result = _FILLER.sub(" ", result)
        result = _TRIPLE.sub(lambda match: match.group(1), result)
        result = _DOUBLE.sub(lambda match: match.group(1), result)
        result = _tidy(result)
    if settings.get("voice_commands", True):
        previous = None
        while previous != result:  # "scratch that" may be said more than once
            previous = result
            result = _SCRATCH.sub(" ", result, count=1).strip()
        for pattern, replacement in _COMMANDS:
            result = pattern.sub(replacement, result)
    result = apply_pairs(result, parse_pairs(settings.get("replacements", "")))
    result = apply_pairs(result, parse_pairs(settings.get("snippets", "")), snippets=True)
    if settings.get("smart_format", True):
        result = _capitalize(_tidy(result))
        if _closing and result.endswith(","):
            result = result[:-1] + "."
    result = result.strip(" \t")
    # Everything was a filler or was scratched: that is a legitimate empty result.
    return result
