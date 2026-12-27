"""Chinese han-run readings (space-separated pinyin from tables)."""


def _particle_reading(run, k, phrases):
    """Reading of 了/着/著 at run[k]; mirrors the extension's
    zhParticleReading. The longest phrase around the character wins."""
    longest = max((len(p) for p in phrases), default=0)
    for length in range(min(longest, len(run)), 1, -1):
        for start in range(max(0, k - length + 1), min(k, len(run) - length) + 1):
            part = "".join(run[start:start + length])
            reading = phrases.get(part) or phrases.get(part.replace("著", "着"))
            if reading:
                return reading
    # 忘不了, 忘得了, 睡不着, 找得着: the "can / can't" complement.
    before = run[k - 1] if k else ""
    complement = before == "不" or (before == "得" and k > 1)
    if run[k] == "了":
        return "liǎo" if complement else "le"
    return "zháo" if complement else "zhe"


def _zh_han_run(run, han_map, phrases):
    """Resolve a contiguous han run.

    Returns ``((base, reading), None)`` when every character has a table
    reading (one grouped reading with spaces), otherwise ``(None, roms)``
    with per-character readings (``None`` for unmapped characters) to be
    pushed into the fallback buffer.
    """
    roms = [
        _particle_reading(run, k, phrases) if c in "了着著" else han_map.get(c)
        for k, c in enumerate(run)
    ]
    if all(roms):
        return ("".join(run), " ".join(roms)), None
    return None, roms
