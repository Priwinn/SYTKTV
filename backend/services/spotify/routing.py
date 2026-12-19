"""Spotify per-app audio routing to/from the VB-CABLE input."""

from __future__ import annotations

from backend.services import app_audio


class RoutingMixin:
    """Route Spotify.exe to CABLE Input and restore its per-app output."""

    # ---------- routing ----------
    def _route_spotify_to_cable(self) -> None:
        svv = app_audio.find_soundvolumeview()
        if not svv:
            raise RuntimeError("SoundVolumeView.exe not found")
        cable = app_audio.find_cable_input_friendly_id(svv)
        if not cable:
            raise RuntimeError("CABLE Input render device not found")
        speaker = app_audio.find_default_output_friendly_id(svv)
        if speaker:
            self._speaker_friendly = speaker
        if not app_audio.set_app_default_output("Spotify.exe", cable, svv):
            raise RuntimeError("SoundVolumeView SetAppDefault failed")
        self._routed = True
        self.log(
            f"[spotify-capture] Spotify.exe -> {cable} "
            f"(per-app only; system default unchanged: {speaker or 'speakers'})"
        )

    def _restore_spotify(self) -> None:
        if not self._routed:
            return
        svv = app_audio.find_soundvolumeview()
        target = (
            self._speaker_friendly
            or app_audio.find_default_output_friendly_id(svv)
            or "DefaultRenderDevice"
        )
        if svv:
            app_audio.set_app_default_output("Spotify.exe", target, svv)
        self._routed = False
        self.log(f"[spotify-capture] Spotify.exe -> {target} (per-app restored)")
