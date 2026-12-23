"""HTTP session for spotipy that reports rate limits instead of sleeping."""

import requests
from requests.adapters import HTTPAdapter, Retry


def spotify_session(retries: int = 3) -> requests.Session:
    """Session for ``spotipy.Spotify(requests_session=...)``.

    spotipy's own session sleeps for as long as Spotify's Retry-After says,
    which can be hours, with the calling thread stuck. Here a 429 is raised at
    once as a SpotifyException carrying the headers, so the caller can wait.
    """
    session = requests.Session()
    adapter = HTTPAdapter(max_retries=Retry(
        total=retries,
        read=False,
        status=retries,
        backoff_factor=0.3,
        allowed_methods=frozenset(["GET", "POST", "PUT", "DELETE"]),
        status_forcelist=(500, 502, 503, 504),
        respect_retry_after_header=False,
    ))
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def retry_after_seconds(exc, default: float = 5.0) -> float:
    """Seconds Spotify asked to wait in a rate-limit (429) error."""
    try:
        return max(0.0, float((getattr(exc, "headers", None) or {})["Retry-After"]))
    except (KeyError, TypeError, ValueError):
        return default
