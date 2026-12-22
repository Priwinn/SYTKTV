"""Remote preprocess cache role/settings and live apply logic."""


class RemoteCacheSettingsMixin:
    """Player mixin exposing remote cache role/URL/token to the Advanced UI."""

    def get_remote_cache_role(self):
        role = str(getattr(self, "_remote_cache_role", "off") or "off").strip().lower()
        return role if role in ("off", "server", "client") else "off"

    def get_remote_cache_url(self):
        return str(getattr(self, "_remote_cache_url", "") or "").strip()

    def _normalize_remote_cache_url(self, url):
        """Accept a bare host/IP (e.g. a Tailscale IP) and fill in
        http://<host>:<port>, or keep an explicit http(s) URL as-is."""
        text = str(url or "").strip().rstrip("/")
        if not text:
            return ""
        low = text.lower()
        if low.startswith("http://") or low.startswith("https://"):
            return text
        if text.count(":") == 1:
            _host, maybe_port = text.rsplit(":", 1)
            if maybe_port.isdigit():
                return "http://" + text
        try:
            port = int(getattr(self, "_remote_cache_port", 8790) or 8790)
        except Exception:
            port = 8790
        if text.startswith("[") and text.endswith("]"):
            return f"http://{text}:{port}"
        return f"http://{text}:{port}"

    def get_remote_cache_url_display(self):
        """Short display form for the Remote URL field: bare host/IP when
        the URL is the default http://<host>:<port>, otherwise full URL."""
        url = self.get_remote_cache_url()
        try:
            port = int(getattr(self, "_remote_cache_port", 8790) or 8790)
        except Exception:
            port = 8790
        prefix = "http://"
        suffix = f":{port}"
        if url.startswith(prefix) and url.endswith(suffix):
            host = url[len(prefix):-len(suffix)]
            if host and ":" not in host and "/" not in host:
                return host
        return url

    def get_remote_cache_token(self):
        return str(getattr(self, "_remote_cache_token", "") or "").strip()

    def _configure_remote_clients(self, url, token):
        if self._preprocess is not None:
            try:
                self._preprocess.configure_remote_cache(url, token)
            except Exception as e:
                print(f"[remote-cache] client config failed (preprocess): {e}", flush=True)
        sp = getattr(self, "_spotify_capture", None)
        if sp is not None:
            try:
                sp.configure_remote_cache(url, token)
            except Exception as e:
                print(f"[remote-cache] client config failed (spotify): {e}", flush=True)

    def _apply_remote_cache_role(self, role):
        role = str(role or "off").strip().lower()
        if role not in ("off", "server", "client"):
            role = "off"
        self._remote_cache_role = role
        if role == "server":
            self._configure_remote_clients("", "")
            try:
                self._start_remote_cache_server()
            except Exception as e:
                print(f"[remote-cache] server failed to start: {e}", flush=True)
            self.set_preprocess_enabled(True)
        elif role == "client":
            self._stop_remote_cache_server()
            self._configure_remote_clients(
                self.get_remote_cache_url(), self.get_remote_cache_token()
            )
            self.set_preprocess_enabled(False)
        else:
            self._stop_remote_cache_server()
            self._configure_remote_clients("", "")
            self.set_preprocess_enabled(True)

    def set_remote_cache_role(self, role):
        text = str(role or "").strip().lower()
        if text in ("server", "srv"):
            value = "server"
        elif text in ("client", "cli"):
            value = "client"
        else:
            value = "off"
        self._apply_remote_cache_role(value)
        return value

    def set_remote_cache_url(self, url):
        self._remote_cache_url = self._normalize_remote_cache_url(url)
        if self.get_remote_cache_role() == "client":
            self._configure_remote_clients(
                self._remote_cache_url, self.get_remote_cache_token()
            )
        return self.get_remote_cache_url_display()

    def set_remote_cache_token(self, token):
        self._remote_cache_token = str(token or "").strip()
        role = self.get_remote_cache_role()
        if role == "server":
            try:
                self._start_remote_cache_server()
            except Exception as e:
                print(f"[remote-cache] server failed to start: {e}", flush=True)
        elif role == "client":
            self._configure_remote_clients(
                self.get_remote_cache_url(), self._remote_cache_token
            )
        return self._remote_cache_token
