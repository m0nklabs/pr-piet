#!/usr/bin/env python3
"""Bepaalt of een /review-commando alleen de delta dekt (-i).

De fork leest een comment-body met `shlex` (posix, whitespace_split) en kijkt
naar `args[0] == "-i"`; push-commando's gaan via `str.split`. Deze detector
volgt BEIDE parsers en telt een treffer in een van beide als "incrementeel".

Over-detecteren is de veilige richting: dan wordt er niet opgeruimd.
Onder-detecteren is de fout die telt: dan geldt een delta-review als volledig
en sluit de thread-opruiming threads met een halve bevindingenset (pr-piet#20).

De body komt via de omgeving of argv en wordt alleen gesplitst, nooit
uitgevoerd.
"""

from __future__ import annotations

import os
import shlex
import sys

FLAG = "-i"


def is_incremental(body: str) -> bool:
    """True als de body een losse -i als review-argument draagt."""
    text = body or ""
    # Pad 1: push_commands in de fork splitsen met str.split.
    if FLAG in text.split():
        return True
    # Pad 2: een comment-body gaat door shlex, na dezelfde pre-escape die de
    # fork doet; args[0] is het eerste token NA het commando.
    escaped = text.replace("'", "\\'")
    try:
        # shlex.shlex, niet shlex.split: die laatste zet commenters='' terwijl
        # de fork '#' als commentaar kent. Met split zou "-i#x" een token
        # "-i#x" blijven, terwijl de fork "-i" leest en dus WEL incrementeel
        # draait -- onder-detectie, de gevaarlijke kant (#20).
        lexer = shlex.shlex(escaped, posix=True)
        lexer.whitespace_split = True
        words = list(lexer)
    except ValueError:
        return False
    return FLAG in words[1:2]


def main(argv: list[str]) -> int:
    body = argv[1] if len(argv) > 1 else os.environ.get("COMMENT_BODY", "")
    return 0 if is_incremental(body) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
