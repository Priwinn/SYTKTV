"""Karaoke separator presets (weights tuned on the MT8 5-track benchmark).

Benchmark sums are lead SDR + instrumental SDR (mean over five tracks):
- best3:        3-model weighted ensemble (anvuew + mel + bs)   sum 36.44
- best2:        best 2-model ensemble by combined SDR (anvuew + mel)  sum 36.20
- best2_second: second-best 2-model ensemble (anvuew + gabox)  sum 35.44
- single:       best single model (anvuew)                     sum 34.57
"""

SEP_PRESET_BEST3 = "best3"
SEP_PRESET_BEST2 = "best2"
SEP_PRESET_BEST2_SECOND = "best2_second"
SEP_PRESET_SINGLE = "single"
SEP_PRESET_DEFAULT = SEP_PRESET_BEST3

# (key, display label, ((model_name, weight), ...))
SEPARATOR_PRESETS = (
    (
        SEP_PRESET_BEST3,
        "3-model (best)",
        (("anvuew", 0.625), ("mel", 0.25), ("bs", 0.125)),
    ),
    (
        SEP_PRESET_BEST2,
        "2-model (best)",
        (("anvuew", 0.625), ("mel", 0.375)),
    ),
    (
        SEP_PRESET_BEST2_SECOND,
        "2-model (2nd)",
        (("anvuew", 0.625), ("gabox", 0.375)),
    ),
    (
        SEP_PRESET_SINGLE,
        "Single (best)",
        (("anvuew", 1.0),),
    ),
)

_ALIASES = {
    "best3": SEP_PRESET_BEST3,
    "best_3": SEP_PRESET_BEST3,
    "3": SEP_PRESET_BEST3,
    "3model": SEP_PRESET_BEST3,
    "3-model": SEP_PRESET_BEST3,
    "ensemble": SEP_PRESET_BEST3,
    "ensemble3": SEP_PRESET_BEST3,
    "3-model ensemble": SEP_PRESET_BEST3,
    "best 3-model ensemble": SEP_PRESET_BEST3,
    "3-model (best)": SEP_PRESET_BEST3,
    "best2": SEP_PRESET_BEST2,
    "best_2": SEP_PRESET_BEST2,
    "2": SEP_PRESET_BEST2,
    "2model": SEP_PRESET_BEST2,
    "2-model": SEP_PRESET_BEST2,
    "ensemble2": SEP_PRESET_BEST2,
    "2-model ensemble": SEP_PRESET_BEST2,
    "best 2-model ensemble": SEP_PRESET_BEST2,
    "2-model (best)": SEP_PRESET_BEST2,
    "best2_second": SEP_PRESET_BEST2_SECOND,
    "best2_2nd": SEP_PRESET_BEST2_SECOND,
    "best2_alt": SEP_PRESET_BEST2_SECOND,
    "second2": SEP_PRESET_BEST2_SECOND,
    "2nd2": SEP_PRESET_BEST2_SECOND,
    "2nd 2-model": SEP_PRESET_BEST2_SECOND,
    "2-model (2nd)": SEP_PRESET_BEST2_SECOND,
    "2nd 2-model ensemble": SEP_PRESET_BEST2_SECOND,
    "second 2-model ensemble": SEP_PRESET_BEST2_SECOND,
    "second-best 2-model ensemble": SEP_PRESET_BEST2_SECOND,
    "anvuew+gabox": SEP_PRESET_BEST2_SECOND,
    "gabox+anvuew": SEP_PRESET_BEST2_SECOND,
    "single": SEP_PRESET_SINGLE,
    "best_single": SEP_PRESET_SINGLE,
    "best single": SEP_PRESET_SINGLE,
    "1": SEP_PRESET_SINGLE,
    "1model": SEP_PRESET_SINGLE,
    "1-model": SEP_PRESET_SINGLE,
    "single model": SEP_PRESET_SINGLE,
    "best single model": SEP_PRESET_SINGLE,
    "single (best)": SEP_PRESET_SINGLE,
    "anvuew": SEP_PRESET_SINGLE,
}


def normalize_separator_preset(value) -> str:
    text = str(value or "").strip().lower()
    if not text:
        return SEP_PRESET_DEFAULT
    return _ALIASES.get(text, SEP_PRESET_DEFAULT)


def separator_preset_label(value) -> str:
    key = normalize_separator_preset(value)
    for preset_key, label, _weights in SEPARATOR_PRESETS:
        if preset_key == key:
            return label
    return SEPARATOR_PRESETS[0][1]


def separator_preset_weights(value):
    key = normalize_separator_preset(value)
    for preset_key, _label, weights in SEPARATOR_PRESETS:
        if preset_key == key:
            return tuple(weights)
    return tuple(SEPARATOR_PRESETS[0][2])


def separator_preset_models(value):
    return tuple(name for name, _weight in separator_preset_weights(value))
