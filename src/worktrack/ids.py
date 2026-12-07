"""Item ids: `<prefix>-<code>`, where code is at least 6 base32 characters taken from the random part
of a ULID. On a collision the code grows one character at a time, so ids stay short and unique."""
import os
import time

_B32 = "0123456789abcdefghjkmnpqrstvwxyz"  # Crockford base32, lower case
MIN_LEN = 6


def ulid():
    """A ULID string: 48-bit millisecond time + 80 random bits, 26 Crockford base32 characters."""
    n = (int(time.time() * 1000) << 80) | int.from_bytes(os.urandom(10), "big")
    out = []
    for _ in range(26):
        out.append(_B32[n & 31])
        n >>= 5
    return "".join(reversed(out)).upper()


def new_id(prefix, existing, min_len=MIN_LEN):
    """Return a fresh id that is not in `existing` (see new_ulid_and_id)."""
    return new_ulid_and_id(prefix, existing, min_len)[1]


def new_ulid_and_id(prefix, existing, min_len=MIN_LEN):
    """Return (ulid, id). The code is read from the end of the ULID (its random part); a collision
    extends it one character at a time, a full collision draws a new ULID."""
    for _ in range(100):
        u = ulid()
        rand = u[10:].lower()
        for n in range(min_len, len(rand) + 1):
            cand = f"{prefix}-{rand[-n:]}"
            if cand not in existing:
                return u, cand
    raise RuntimeError("could not draw a unique id")
