"""HTTP session for spotipy that reports rate limits instead of sleeping."""

import requests
from requests.adapters import HTTPAdapter, Retry


class EtagSession(requests.Session):
    """Session that can ask "only if it changed", which spotipy cannot.

    Set ``if_none_match`` to an ETag for the next requests; ``etag`` and
    ``not_modified`` describe the last response. For one thread only.
    """

    def __init__(self):
        super().__init__()
        self.if_none_match = None
        self.etag = None
        self.not_modified = False

    def request(self, method, url, **kwargs):
        self.etag = None
        self.not_modified = False
        if self.if_none_match:
            headers = dict(kwargs.get("headers") or {})
            headers["If-None-Match"] = self.if_none_match
            kwargs["headers"] = headers
        response = super().request(method, url, **kwargs)
        self.etag = response.headers.get("ETag")
        self.not_modified = response.status_code == 304
        return response


def spotify_session(retries: int = 3, session=None) -> requests.Session:
    """Session for ``spotipy.Spotify(requests_session=...)``.

    spotipy's own session sleeps for as long as Spotify's Retry-After says,
    which can be hours, with the calling thread stuck. Here a 429 is raised at
    once as a SpotifyException carrying the headers, so the caller can wait.
    """
    session = requests.Session() if session is None else session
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
