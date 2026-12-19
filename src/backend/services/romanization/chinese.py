"""Chinese han-run readings (space-separated pinyin from tables)."""


def _zh_han_run(run, han_map):
    """Resolve a contiguous han run.

    Returns ``((base, reading), None)`` when every character has a table
    reading (one grouped reading with spaces), otherwise ``(None, roms)``
    with per-character readings (``None`` for unmapped characters) to be
    pushed into the fallback buffer.
    """
    roms = [han_map.get(c) for c in run]
    if all(roms):
        return ("".join(run), " ".join(roms)), None
    return None, roms
