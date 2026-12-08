#!/usr/bin/env python3
"""Bepaalt of een /review-commando alleen de delta dekt (-i).

De fork leest een comment-body met `shlex` (posix, whitespace_split), haalt
daar de `--key=value`-argumenten uit en vergelijkt dan `args[0] == "-i"`. Deze detector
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
    # Pad 1: een losse -i als woord; dekt ook push_commands, die de fork met
    # parse_command (quote-aware) splitst.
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
    # De fork stript elk argument (algo/utils.py update_settings_from_args) en
    # haalt de --key=value-argumenten er EERST uit; pas daarna wordt args[0]
    # gelezen. "--pr_reviewer.x=2 -i" is daar dus een geldige vlag. Daarom niet
    # alleen het eerste token bekijken maar ALLE argumenten na het commando:
    # over-detecteren is veilig (niet opruimen), een gemiste -i niet (#20).
    return any(word.strip() == FLAG for word in words[1:])


EXIT_INCREMENTAL = 0
EXIT_FULL = 3


def main(argv: list[str]) -> int:
    """0 = incrementeel, 3 = volledig.

    Bewust 3, niet 1 of 2: python gebruikt 1 voor een onafgevangen exceptie en
    2 voor "kan het bestand niet openen". Beide mogen nooit als "volledig"
    gelden, dus de aanroeper leest ALLEEN 3 als volledig en al het andere als
    incrementeel (fail-closed).
    """
    body = argv[1] if len(argv) > 1 else os.environ.get("COMMENT_BODY", "")
    return EXIT_INCREMENTAL if is_incremental(body) else EXIT_FULL


if __name__ == "__main__":
    sys.exit(main(sys.argv))
