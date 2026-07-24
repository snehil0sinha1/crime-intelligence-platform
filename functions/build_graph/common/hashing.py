"""Privacy-preserving person resolution: normalize -> phonetic -> salted SHA-256.

The salt comes from the function's environment (Catalyst function config),
never from the Data Store, so hashes are irreversible without deploy access.
"""
from __future__ import annotations

import hashlib
import os
import re

_HONORIFICS = re.compile(r"\b(mr|mrs|ms|dr|smt|shri|sri|kum)\.?\s+", re.I)
_NONALPHA = re.compile(r"[^a-z ]")
_WS = re.compile(r"\s+")


def normalize_name(name: str) -> str:
    s = _HONORIFICS.sub(" ", str(name).lower())
    s = _NONALPHA.sub(" ", s)
    return _WS.sub(" ", s).strip()


def phonetic_key(name: str) -> str:
    """Phonetic normalization tuned for Indian-name spelling variants.

    Two passes: (1) digraph unification (sh->s, th->t, ph->f, long vowels),
    (2) consonant skeleton per word — keep the first letter, drop subsequent
    vowels, collapse repeated consonants (soundex-family trick). This merges
    Shivakumar/Shivkumar/Shivakumaar while age-band + gender in the hash key
    guard against over-merging distinct people.
    """
    s = normalize_name(name)
    for a, b in (("aa", "a"), ("ee", "i"), ("oo", "u"), ("th", "t"),
                 ("sh", "s"), ("ph", "f")):
        s = s.replace(a, b)
    words = []
    for w in s.split():
        skel = w[0]
        for ch in w[1:]:
            if ch in "aeiou":
                continue
            if skel[-1] != ch:                       # collapse repeats
                skel += ch
        words.append(skel)
    return " ".join(words)


def age_band(age, width: int = 5) -> str:
    try:
        a = int(age)
    except (TypeError, ValueError):
        return "NA"
    lo = (a // width) * width
    return f"{lo}-{lo + width - 1}"


def person_hash(name: str, age, gender: str, salt: str | None = None) -> str:
    salt = salt if salt is not None else os.environ.get("PERSON_SALT", "dev-salt")
    key = f"{phonetic_key(name)}|{age_band(age)}|{str(gender).strip().upper()[:1]}|{salt}"
    return hashlib.sha256(key.encode()).hexdigest()
