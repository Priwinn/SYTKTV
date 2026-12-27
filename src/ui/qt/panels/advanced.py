"""Advanced settings card builder for the Next Up window."""

from __future__ import annotations

from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QVBoxLayout, QWidget

from backend.services.cohere_config import (
    ASR_MODEL_DEFAULT,
    COHERE_MODEL_OPTIONS,
    cohere_model_label,
    normalize_cohere_model,
)
from backend.services.separator_config import (
    SEPARATOR_PRESETS,
    normalize_separator_preset,
    separator_preset_label,
)
from ui.qt.effects import apply_shadow
from ui.qt.theme import _s


def build_advanced_card(menu) -> QFrame:
    """Build Card 3 (Advanced) and populate menu attributes."""
    card3 = QFrame()
    card3.setObjectName("card")
    card3.setProperty("collapsed", True)
    menu._adv_card = card3
    c3 = QVBoxLayout(card3)
    # Keep the collapsed card as a slim pill: the rounded corners meet when
    # there is no vertical padding around the header.
    c3.setContentsMargins(_s(16), 0, _s(16), 0)
    c3.setSpacing(_s(2))
    menu._adv_header = menu._make_button("▸  Advanced", "advHeader", width=160, height=16)
    menu._adv_header.setStyleSheet("")
    menu._adv_header.clicked.connect(menu._toggle_advanced)
    menu._bind_tip(menu._adv_header, "Show or hide advanced settings.")
    hrow = QHBoxLayout()
    hrow.setContentsMargins(0, 0, 0, 0)
    hrow.addWidget(menu._adv_header)
    hrow.addStretch(1)
    c3.addLayout(hrow)
    menu._adv_body = QWidget()
    adv_lay = QVBoxLayout(menu._adv_body)
    adv_lay.setContentsMargins(0, 0, 0, 0)
    adv_lay.setSpacing(_s(4))
    grid = QGridLayout()
    grid.setContentsMargins(0, 0, 0, 0)
    grid.setHorizontalSpacing(_s(10))
    grid.setVerticalSpacing(_s(4))

    try:
        pre_h = int(menu.player.get_preprocess_height())
    except Exception:
        pre_h = 720
    q_vals = ["360p", "480p", "720p", "1080p"]
    q_init = f"{pre_h}p"
    if q_init not in q_vals:
        q_init = "720p"
    w_qual, cap_qual = menu._make_field(
        grid, 0, 0, "Quality", "combo", values=q_vals
    )
    w_qual.setCurrentText(q_init)
    menu._bind_tip(cap_qual, "Video quality for downloaded YouTube songs.")
    menu._pre_q_combo = w_qual
    w_qual.currentTextChanged.connect(menu._on_pre_quality)

    try:
        cache_init = int(menu.player.get_preprocess_cache_mb())
    except Exception:
        cache_init = 2048
    menu._cache_entry, cap_cache = menu._make_field(
        grid, 0, 1, "Cache MB", "entry", str(cache_init)
    )
    menu._bind_tip(
        cap_cache,
        "Storage limit for saved songs; songs played longest ago are removed first.",
    )
    menu._cache_entry.editingFinished.connect(menu._apply_cache_mb)

    try:
        sep_init = bool(menu.player.get_preprocess_sep_parallel())
    except Exception:
        sep_init = True
    menu._sep_combo, cap_sep = menu._make_field(
        grid, 0, 2, "Separator", "combo",
        values=["Parallel", "Sequential"],
    )
    menu._sep_combo.setCurrentText("Parallel" if sep_init else "Sequential")
    menu._bind_tip(
        cap_sep,
        "Vocal-removal mode: Parallel is faster; Sequential uses less memory.",
    )
    menu._sep_combo.currentTextChanged.connect(menu._on_sep_mode)

    try:
        batch_init = int(menu.player.get_preprocess_sep_batch())
    except Exception:
        batch_init = 1
    menu._batch_entry, cap_batch = menu._make_field(
        grid, 0, 3, "Batch", "entry", str(batch_init)
    )
    menu._bind_tip(
        cap_batch,
        "Parts processed at once; higher is faster but uses more memory.",
    )
    menu._batch_entry.editingFinished.connect(menu._apply_sep_batch)

    try:
        sp_cap_init = bool(menu.player.get_spotify_capture_enabled())
    except Exception:
        sp_cap_init = False
    menu._sp_cap_combo, cap_sp = menu._make_field(
        grid, 1, 0, "Spotify", "combo", values=["Off", "On"],
    )
    menu._sp_cap_combo.setCurrentText("On" if sp_cap_init else "Off")
    menu._bind_tip(
        cap_sp,
        "Save Spotify songs automatically for lyrics and vocal removal.",
    )
    menu._sp_cap_combo.currentTextChanged.connect(menu._on_sp_cap)
    try:
        pre_enabled_init = bool(menu.player.get_preprocess_enabled())
    except Exception:
        pre_enabled_init = True
    menu._sp_cap_combo.setEnabled(pre_enabled_init)

    try:
        llm_fix_init = bool(menu.player.get_preprocess_llm_asr_correct())
    except Exception:
        llm_fix_init = True
    menu._llm_fix_combo, cap_llm = menu._make_field(
        grid, 1, 1, "LLM ASR", "combo", values=["Off", "On"],
    )
    menu._llm_fix_combo.setCurrentText("On" if llm_fix_init else "Off")
    menu._bind_tip(cap_llm, "Use AI to fix automatic lyrics before saving.")
    menu._llm_fix_combo.currentTextChanged.connect(menu._on_llm_fix)

    cohere_labels = [label for label, _mid in COHERE_MODEL_OPTIONS]
    try:
        cohere_init = normalize_cohere_model(menu.player.get_cohere_model())
    except Exception:
        cohere_init = ASR_MODEL_DEFAULT
    menu._cohere_combo, cap_cohere = menu._make_field(
        grid, 3, 0, "ASR Model", "combo", values=cohere_labels,
    )
    cur_cohere = cohere_model_label(cohere_init)
    if cur_cohere not in cohere_labels:
        cur_cohere = cohere_labels[0]
    menu._cohere_combo.setCurrentText(cur_cohere)
    menu._bind_tip(
        cap_cohere,
        "Speech-recognition model used for lyrics: Cohere 2, Cohere 2 Nano, "
        "or Gemini Transcribe 1. If Gemini hears too few words in a song, "
        "Cohere 2 is used instead when it is already downloaded.",
    )
    menu._cohere_combo.currentTextChanged.connect(menu._on_cohere_model)

    sep_preset_labels = [label for _key, label, _w in SEPARATOR_PRESETS]
    try:
        sep_preset_init = normalize_separator_preset(
            menu.player.get_separator_preset()
        )
    except Exception:
        sep_preset_init = normalize_separator_preset("")
    menu._sep_preset_combo, cap_sep_preset = menu._make_field(
        grid, 3, 1, "Separator Model", "combo", values=sep_preset_labels,
    )
    cur_sep_preset = separator_preset_label(sep_preset_init)
    if cur_sep_preset not in sep_preset_labels:
        cur_sep_preset = sep_preset_labels[0]
    menu._sep_preset_combo.setCurrentText(cur_sep_preset)
    menu._bind_tip(
        cap_sep_preset,
        "Choose the voice-removal model. The options run from highest "
        "performance (heaviest load) to lightest load: best 3-model "
        "ensemble, best 2-model ensemble, second-best 2-model ensemble, "
        "then the best single model.",
    )
    menu._sep_preset_combo.currentTextChanged.connect(
        menu._on_separator_preset
    )

    try:
        script_init = str(menu.player.get_chinese_script()).capitalize()
    except Exception:
        script_init = "Original"
    menu._script_combo, cap_script = menu._make_field(
        grid, 1, 2, "Chinese", "combo", values=["Original", "Simplified"],
    )
    menu._script_combo.setCurrentText(
        "Simplified" if script_init == "Simplified" else "Original"
    )
    menu._bind_tip(
        cap_script,
        "Characters used for Chinese lyrics, titles and artists: Original "
        "keeps them as they were published; Simplified converts traditional characters.",
    )
    menu._script_combo.currentTextChanged.connect(menu._on_chinese_script)

    try:
        sp_id_init = str(menu.player.get_spotify_client_id() or "")
    except Exception:
        sp_id_init = ""
    menu._sp_id_entry, cap_spid = menu._make_field(
        grid, 1, 3, "Spotify ID", "entry", sp_id_init,
    )
    menu._bind_tip(cap_spid, "Spotify app client ID used to connect to Spotify.")
    menu._bind_text_apply(
        menu._sp_id_entry,
        menu.player.get_spotify_client_id,
        menu.player.set_spotify_client_id,
        "Spotify client ID updated.",
        "Spotify ID",
    )

    try:
        sp_secret_init = str(menu.player.get_spotify_client_secret() or "")
    except Exception:
        sp_secret_init = ""
    menu._sp_secret_entry, cap_sps = menu._make_field(
        grid, 2, 0, "Spotify Secret", "entry", sp_secret_init, password=True,
    )
    menu._bind_tip(cap_sps, "Spotify app client secret used to connect to Spotify.")
    menu._bind_text_apply(
        menu._sp_secret_entry,
        menu.player.get_spotify_client_secret,
        menu.player.set_spotify_client_secret,
        "Spotify client secret updated.",
        "Spotify Secret",
    )

    try:
        gemini_init = str(menu.player.get_gemini_api_key() or "")
    except Exception:
        gemini_init = ""
    menu._gemini_entry, cap_gem = menu._make_field(
        grid, 2, 1, "Gemini Key", "entry", gemini_init, password=True,
    )
    menu._bind_tip(cap_gem, "Google Gemini API key used for AI lyrics features.")
    menu._bind_text_apply(
        menu._gemini_entry,
        menu.player.get_gemini_api_key,
        menu.player.set_gemini_api_key,
        "Gemini API key updated.",
        "Gemini Key",
    )

    try:
        yt_url_init = str(menu.player.get_youtube_playlist_url() or "")
    except Exception:
        yt_url_init = ""
    menu._yt_link_entry, cap_ytl = menu._make_field(
        grid, 2, 2, "YouTube Link", "entry", yt_url_init,
    )
    menu._bind_tip(cap_ytl, "YouTube playlist link to load.")
    menu._bind_text_apply(
        menu._yt_link_entry,
        menu.player.get_youtube_playlist_url,
        menu.player.set_youtube_playlist_url,
        "YouTube playlist link updated.",
        "YouTube Link",
    )

    try:
        sp_url_init = str(menu.player.get_spotify_playlist_url() or "")
    except Exception:
        sp_url_init = ""
    menu._sp_link_entry, cap_spl = menu._make_field(
        grid, 2, 3, "Spotify Link", "entry", sp_url_init,
    )
    menu._bind_tip(cap_spl, "Spotify playlist link to load.")
    menu._bind_text_apply(
        menu._sp_link_entry,
        menu.player.get_spotify_playlist_url,
        menu.player.set_spotify_playlist_url,
        "Spotify playlist link updated.",
        "Spotify Link",
    )

    for col in range(4):
        grid.setColumnStretch(col, 1)

    menu._pre_enabled_combo, cap_pre_en = menu._make_field(
        grid, 4, 0, "Preprocess", "combo", values=["Off", "On"],
    )
    menu._pre_enabled_combo.setCurrentText("On" if pre_enabled_init else "Off")
    menu._bind_tip(
        cap_pre_en,
        "Master switch for new background preprocessing (YouTube download/"
        "ASR/separation and Spotify capture/prefetch). Off still plays "
        "already-cached processed songs.",
    )
    menu._pre_enabled_combo.currentTextChanged.connect(menu._on_preprocess)

    try:
        remote_role_init = str(menu.player.get_remote_cache_role() or "off").lower()
    except Exception:
        remote_role_init = "off"
    remote_labels = {"off": "Off", "server": "Server", "client": "Client"}
    menu._remote_role_combo, cap_remote_role = menu._make_field(
        grid, 4, 1, "Remote Cache", "combo", values=["Off", "Server", "Client"],
    )
    menu._remote_role_combo.setCurrentText(remote_labels.get(remote_role_init, "Off"))
    menu._bind_tip(
        cap_remote_role,
        "Remote preprocess cache role: Off, Server (host the cache for other "
        "machines and evict centrally), or Client (cache-only mirror of a "
        "remote server). Server/Client also switch Preprocess On/Off.",
    )
    try:
        remote_url_init = str(menu.player.get_remote_cache_url_display() or "")
    except Exception:
        try:
            remote_url_init = str(menu.player.get_remote_cache_url() or "")
        except Exception:
            remote_url_init = ""
    menu._remote_url_entry, cap_remote_url = menu._make_field(
        grid, 4, 2, "Remote URL", "entry", remote_url_init,
    )
    try:
        menu._remote_url_entry.setPlaceholderText("100.x.y.z or prep-host")
    except Exception:
        pass
    menu._bind_tip(
        cap_remote_url,
        "Server IP or hostname used when Remote Cache is Client (e.g. the "
        "Tailscale IP). http:// and :8790 are added automatically; a full "
        "URL is also accepted.",
    )
    try:
        remote_token_init = str(menu.player.get_remote_cache_token() or "")
    except Exception:
        remote_token_init = ""
    menu._remote_token_entry, cap_remote_token = menu._make_field(
        grid, 4, 3, "Remote Token", "entry", remote_token_init, password=True,
    )
    menu._bind_tip(
        cap_remote_token,
        "Shared bearer token for the remote cache server/client. Required for "
        "non-loopback server bind addresses.",
    )
    menu._remote_url_entry.setEnabled(remote_role_init == "client")
    menu._remote_token_entry.setEnabled(remote_role_init in ("server", "client"))
    menu._remote_role_combo.currentTextChanged.connect(menu._on_remote_role)
    menu._bind_text_apply(
        menu._remote_url_entry,
        menu.player.get_remote_cache_url_display,
        menu.player.set_remote_cache_url,
        "Remote cache URL updated.",
        "Remote cache URL",
    )
    menu._bind_text_apply(
        menu._remote_token_entry,
        menu.player.get_remote_cache_token,
        menu.player.set_remote_cache_token,
        "Remote cache token updated.",
        "Remote cache token",
    )

    adv_btns = QHBoxLayout()
    # Align with the input row (caption height + caption/input gap).
    adv_btns.setContentsMargins(0, _s(15), 0, 0)
    adv_btns.setSpacing(_s(6))
    adv_btns.addStretch(1)
    b_reset_counts = menu._make_button("Reset Counts", "mini", 96, 24, radius=5, size=12)
    b_adder = menu._make_button("Adder", "mini", 64, 24, radius=5, size=12)
    b_qr = menu._make_button("QR", "mini", 48, 24, radius=5, size=12)
    b_reset_cache = menu._make_button("Reset Cache", "mini", 96, 24, radius=5, size=12)
    b_reset_counts.clicked.connect(menu._reset_counts)
    b_adder.clicked.connect(menu._toggle_adder)
    b_qr.clicked.connect(menu._toggle_qr_display)
    b_reset_cache.clicked.connect(menu._reset_cache)
    menu._bind_tip(b_reset_counts, "Set every song's play count to zero.")
    menu._bind_tip(b_adder, "Show or hide who added each song.")
    menu._bind_tip(b_qr, "Show or hide scannable codes for the playlists.")
    menu._bind_tip(b_reset_cache, "Delete all saved YouTube and Spotify songs and lyrics.")
    for b in (b_reset_counts, b_adder, b_qr, b_reset_cache):
        adv_btns.addWidget(b)
    adv_btns.addStretch(1)
    # Share the last field row with the action buttons to save vertical space.
    grid.addLayout(adv_btns, 3, 2, 1, 2)
    adv_lay.addLayout(grid)
    menu._adv_body.setVisible(False)
    c3.addWidget(menu._adv_body)
    apply_shadow(card3, blur=20, y_offset=6, alpha=115)
    return card3
