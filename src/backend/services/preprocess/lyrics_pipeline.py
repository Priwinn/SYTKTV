"""Lyrics fetch pipeline: LLM parse cache, LRCLIB, CC, and language checks."""

import glob
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from . import common

_INSTRUMENTAL_TEXT = "\u266a Instrumental \u266a"


class LyricsPipelineMixin:
    """Lyrics-fetching methods mixed into PreprocessManager."""

    def _make_lrc_subs(self, track, tmp, llm, song_base, duration_override=None):
        """LRCLIB (extension fetchLrclib port) -> subs_lrc.ass.

        Returns the result dict {kind, low} or None. Synced results map
        to timed ASS events; plain-only results become proportional cues.
        """
        f = common.facade()
        try:
            result = self._fetch_lrclib(track, llm, song_base, duration_override=duration_override)
            if not result:
                return None
            duration = float(
                duration_override
                if duration_override is not None
                else (getattr(track, "duration", 0) or 0)
            )
            instrumental = bool(result.get("instrumental"))
            if instrumental:
                lines = [{"start": 0.0, "end": duration or 600.0,
                          "text": _INSTRUMENTAL_TEXT, "words": None}]
            elif result.get("lines"):
                lines = [dict(line) for line in result["lines"]]
            elif result["kind"] == "synced":
                lines = f._lrc_enhanced_lines(result["text"])
                if lines is None:
                    lines = [
                        {"start": s, "end": e, "text": t, "words": None}
                        for s, e, t in f._lrc_to_events(result["text"], duration)
                    ]
            else:
                texts = [l.strip() for l in result["text"].splitlines() if l.strip()]
                if not texts:
                    return None
                step = (duration / len(texts)) if duration else 4.0
                lines = [
                    {"start": i * step,
                     "end": (i + 1) * step if i + 1 < len(texts) else max(duration, (i + 1) * step),
                     "text": t, "words": None}
                    for i, t in enumerate(texts)
                ]
            if not lines:
                return None
            if common.infer_script_family(
                song_base or "",
                "\n".join(str(l.get("text") or "") for l in lines),
            ) == "zh":
                from backend.lyrics.render.lines import split_cjk_lrc_lines

                lines = split_cjk_lrc_lines(lines, "zh", max_chars=8)
            with open(os.path.join(tmp, "lines_lrc.json"), "w", encoding="utf-8") as fh:
                json.dump(lines, fh, ensure_ascii=False)
            f._write_ass(f._lines_to_ass_events(lines, 1), os.path.join(tmp, "subs_lrc.ass"))
            return result
        except Exception as e:
            print(f"[preprocess] LRCLIB subs unavailable for {track.title}: {e}", flush=True)
            return None

    def _llm_parse_cached(self, track):
        f = common.facade()
        vid = f.youtube_video_id(getattr(track, "url", "") or "") or (getattr(track, "title", "") or "")
        with self._mu:
            if vid in self._llm_cache:
                return self._llm_cache[vid]
        result = f._llm_parse(track, getattr(track, "_yt_description", "") or "")
        with self._mu:
            if len(self._llm_cache) >= 50:
                self._llm_cache.pop(next(iter(self._llm_cache)))
            self._llm_cache[vid] = result
        return result

    def _fetch_lrclib(self, track, llm, song_base, duration_override=None):
        """Extension fetchLrclib port: candidate pairs (<=4, 350ms spaced,
        429 retry once), duration-first acceptance with title/language
        mismatch guards, best-fallback ranking with lowConfidence flag.
        Returns {kind: synced|plain, text, low} or None."""
        f = common.facade()
        dur = duration_override if duration_override is not None else getattr(track, "duration", None)
        duration = round(float(dur)) if dur else None
        pairs = f._lrclib_pairs(track.title or "", track.artist or "", llm)
        best = None  # (key, result_dict)
        best_instrumental = None
        for pi, (t_name, a_name) in enumerate(pairs):
            if pi > 0:
                time.sleep(0.35)
            params = {"track_name": t_name, "artist_name": a_name}
            if duration:
                params["duration"] = str(duration)
            results = self._lrclib_search(params)
            if not results:
                continue
            ranked = []
            for rec in results:
                res = self._lrclib_record_result(rec)
                if not res:
                    continue
                if res.get("lines"):
                    texts = [line["text"] for line in res["lines"]]
                elif res["kind"] == "synced":
                    texts = [t for _s, _e, t in f._lrc_to_events(res["text"], 0)]
                else:
                    texts = [l.strip() for l in res["text"].splitlines() if l.strip()]
                diff = None
                if duration and rec.get("duration"):
                    try:
                        diff = abs(float(rec["duration"]) - duration)
                    except Exception:
                        diff = None
                miss = f._titles_mismatch(track.title or "", rec.get("trackName") or "") or f._lang_mismatch(song_base, texts)
                ranked.append({
                    "res": res, "diff": diff, "miss": miss,
                    "score": f._title_match_score(track.title or "", rec.get("trackName") or ""),
                })
            accepts = [
                x for x in ranked
                if x["res"]["kind"] == "synced" and not x["res"].get("instrumental")
                and not x["miss"] and (x["diff"] is None or x["diff"] <= 10)
            ]
            accepts.sort(key=lambda x: (-x["score"], x["diff"] if x["diff"] is not None else 1e18))
            if accepts:
                out = dict(accepts[0]["res"])
                out["low"] = False
                out["duration_diff"] = accepts[0]["diff"]
                return out
            for x in ranked:
                key = (0 if x["res"]["kind"] == "synced" else 1, 1 if x["miss"] else 0,
                       -x["score"], x["diff"] if x["diff"] is not None else 9999)
                instrumental = bool(x["res"].get("instrumental"))
                current = best_instrumental if instrumental else best
                if current is None or key < current[0]:
                    out = dict(x["res"])
                    out["low"] = bool(x["miss"])
                    out["duration_diff"] = x["diff"]
                    if instrumental:
                        best_instrumental = (key, out)
                    else:
                        best = (key, out)
        # An "instrumental" record only beats real lyrics when it matches
        # the title and those lyrics do not.
        if best_instrumental and (
            best is None or (best[1]["low"] and not best_instrumental[1]["low"])
        ):
            best = best_instrumental
        return best[1] if best else None

    def _lrclib_record_result(self, rec):
        f = common.facade()
        if rec.get("instrumental"):
            return {
                "kind": "synced", "text": _INSTRUMENTAL_TEXT, "instrumental": True,
                "word_sync": False,
                "lines": [{"start": 0.0, "end": 600.0,
                           "text": _INSTRUMENTAL_TEXT, "words": None}],
            }
        synced = (rec.get("syncedLyrics") or "").strip()
        # Word-synced records carry timings in lyricsfile (syncedLyrics is
        # plain line LRC there).
        if rec.get("hasWordSync") and rec.get("lyricsfile"):
            lines = f._parse_lyricsfile(rec["lyricsfile"])
            if lines:
                return {
                    "kind": "synced", "lines": lines,
                    "text": synced or "\n".join(line["text"] for line in lines),
                    "word_sync": any(line["words"] for line in lines),
                }
        if synced and f._lrc_to_events(synced, 0):
            return {
                "kind": "synced", "text": synced,
                "word_sync": bool(re.search(r"<\d+:\d+(?:\.\d+)?>", synced)),
            }
        plain = (rec.get("plainLyrics") or "").strip()
        if plain:
            return {"kind": "plain", "text": plain}
        return None

    def _lrclib_search(self, params):
        url = "https://lrclib.net/api/search?" + urllib.parse.urlencode(params)
        headers = {"User-Agent": "SYTKTV/1.0 (preprocess)", "Accept": "application/json"}
        for attempt in range(2):
            try:
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=20) as r:
                    data = json.loads(r.read().decode("utf-8"))
                return data if isinstance(data, list) else []
            except urllib.error.HTTPError as e:
                if e.code == 429 and attempt == 0:
                    ra = e.headers.get("Retry-After") if e.headers else None
                    try:
                        ra_ms = float(ra) * 1000 if ra else 1000.0
                    except Exception:
                        ra_ms = 1000.0
                    time.sleep(min(6000, max(1000, ra_ms * 1.3)) / 1000.0)
                    continue
                return []
            except Exception:
                return []
        return []

    def _make_cc_subs(self, track, tmp, song_prefs):
        """YouTube CC via yt-dlp timedtext, mirroring extension
        fetchYouTubeCC gating: manual pick must match the song-language
        prefs (base match) or it is rejected; auto-caption pick uses the
        same scoring over ASR tracks. Returns (has_manual, has_auto)."""
        f = common.facade()
        has_manual = has_auto = False
        cc_collected = {}
        try:
            import yt_dlp

            deno = f._find_deno()
            base = {
                "quiet": True,
                "no_warnings": True,
                "js_runtimes": {"deno": {"path": deno}} if deno else {"deno": {}},
                "remote_components": {"ejs:github"},
            }
            with yt_dlp.YoutubeDL({**base, "skip_download": True}) as ydl:
                info = ydl.extract_info(track.url, download=False)
            tracks = [
                {"languageCode": lang, "kind": "manual"}
                for lang in (info.get("subtitles") or {}).keys()
            ] + [
                {"languageCode": lang, "kind": "asr"}
                for lang in (info.get("automatic_captions") or {}).keys()
            ]
            manual_pick = f._pick_caption_track(tracks, song_prefs, "manual")
            if manual_pick and song_prefs:
                bases = [f._track_base(p) for p in song_prefs]
                if f._track_base(manual_pick.get("languageCode")) not in bases:
                    manual_pick = None  # wrong-language manual must not preempt
            asr_pick = f._pick_caption_track(tracks, song_prefs, "asr")
            for kind, pick, flag, outname in (
                ("manual", manual_pick, "writesubtitles", "subs_cc.ass"),
                ("auto", asr_pick, "writeautomaticsub", "subs_asrcc.ass"),
            ):
                if not pick:
                    continue
                lang = pick.get("languageCode")
                opts = {
                    **base,
                    "skip_download": True,
                    flag: True,
                    "subtitleslangs": [lang],
                    "subtitlesformat": "json3",
                    "outtmpl": os.path.join(tmp, f"cc_{kind}.%(ext)s"),
                }
                with yt_dlp.YoutubeDL(opts) as ydl:
                    ydl.download([track.url])
                # yt-dlp inserts the track language id before the extension;
                # auto-caption tracks may only offer vtt instead of json3.
                cands = sorted(
                    glob.glob(os.path.join(tmp, f"cc_{kind}*.json3"))
                    + glob.glob(os.path.join(tmp, f"cc_{kind}*.vtt")),
                    key=lambda p: os.path.getsize(p), reverse=True,
                )
                if not cands:
                    continue
                src = cands[0]
                if src.endswith(".json3"):
                    with open(src, encoding="utf-8") as fh:
                        data = json.load(fh)
                    cc_lines = f._cc_to_lines(data)
                else:
                    with open(src, encoding="utf-8") as fh:
                        cc_lines = f._vtt_to_lines(fh.read())
                if cc_lines:
                    f._write_ass(f._lines_to_ass_events(cc_lines, 1), os.path.join(tmp, outname))
                    cc_collected[kind] = cc_lines
                    if kind == "manual":
                        has_manual = True
                    else:
                        has_auto = True
                try:
                    os.remove(src)
                except Exception:
                    pass
            if cc_collected:
                with open(os.path.join(tmp, "lines_cc.json"), "w", encoding="utf-8") as fh:
                    json.dump(cc_collected, fh, ensure_ascii=False)
        except Exception as e:
            print(f"[preprocess] CC subs unavailable for {track.title}: {e}", flush=True)
        return has_manual, has_auto

    @staticmethod
    def _lrc_reference_text(lrc_result, tmp):
        """Extract clean newline-joined plain lyrics from an accepted LRCLIB result."""
        if not lrc_result or lrc_result.get("low") or lrc_result.get("instrumental"):
            return None
        try:
            lrc_path = os.path.join(tmp, "lines_lrc.json")
            if os.path.exists(lrc_path):
                with open(lrc_path, "r", encoding="utf-8") as f:
                    items = json.load(f)
                lines = [
                    str(it.get("text") or "").strip()
                    for it in (items or [])
                    if isinstance(it, dict) and str(it.get("text") or "").strip()
                ]
                if lines:
                    return "\n".join(lines)
        except Exception:
            pass
        raw_txt = str(lrc_result.get("text") or "")
        if not raw_txt.strip():
            return None
        cleaned = []
        for raw in raw_txt.splitlines():
            s = re.sub(r"\[\d+:\d+(?:\.\d+)?\]", "", raw)
            s = re.sub(r"<\d+:\d+(?:\.\d+)?>", "", s).strip()
            if s:
                cleaned.append(s)
        return "\n".join(cleaned) if cleaned else None

    @staticmethod
    def _cc_reference_text(tmp):
        """Extract plain lyric lines from language-matched manual YouTube CC
        (never auto-generated captions)."""
        if not tmp:
            return None
        try:
            cc_path = os.path.join(tmp, "lines_cc.json")
            if not os.path.exists(cc_path):
                return None
            with open(cc_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            manual = data.get("manual") if isinstance(data, dict) else None
            lines = [
                str(it.get("text") or "").strip()
                for it in (manual or [])
                if isinstance(it, dict) and str(it.get("text") or "").strip()
            ]
            return "\n".join(lines) if lines else None
        except Exception:
            return None

    def _reconcile_language_with_lrc(self, lrc_result, tmp_dir, song_prefs, llm):
        """Use accepted LRC text to refine/detect song_prefs with safeguards."""
        f = common.facade()
        if not lrc_result or lrc_result.get("low"):
            return list(song_prefs or []), False
        lrc_text = self._lrc_reference_text(lrc_result, tmp_dir) if tmp_dir else None
        if not lrc_text:
            return list(song_prefs or []), False
        llm_lang = (llm or {}).get("language") if isinstance(llm, dict) else None
        new_prefs, usable = f._reconcile_lrc_song_prefs(
            lrc_text, song_prefs, llm_lang=llm_lang
        )
        if not usable:
            try:
                lrc_result["low"] = True
            except Exception:
                pass
        return new_prefs, usable
