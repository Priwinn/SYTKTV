"""Remote preprocess cache role/settings and live apply logic."""


class RemoteCacheSettingsMixin:
    """Player mixin exposing remote cache role/URL/token to the Advanced UI."""

    def get_remote_cache_role(self):
        role = str(getattr(self, "_remote_cache_role", "off") or "off").strip().lower()
        return role if role in ("off", "server", "client") else "off"

    def get_remote_cache_url(self):
        return str(getattr(self, "_remote_cache_url", "") or "").strip()

    def get_remote_cache_token(self):
        return str(getattr(self, "_remote_cache_token", "") or "").strip()

    def _apply_remote_cache_role(self, role):
        role = str(role or "off").strip().lower()
        if role not in ("off", "server", "client"):
            role = "off"
        self._remote_cache_role = role
        if role == "server":
            if self._preprocess is not None:
                try:
                    self._preprocess.configure_remote_cache("", "")
                except Exception:
                    pass
            try:
                self._start_remote_cache_server()
            except Exception as e:
                print(f"[remote-cache] server failed to start: {e}", flush=True)
            self.set_preprocess_enabled(True)
        elif role == "client":
            self._stop_remote_cache_server()
            if self._preprocess is not None:
                try:
                    self._preprocess.configure_remote_cache(
                        self.get_remote_cache_url(), self.get_remote_cache_token()
                    )
                except Exception as e:
                    print(f"[remote-cache] client config failed: {e}", flush=True)
            self.set_preprocess_enabled(False)
        else:
            self._stop_remote_cache_server()
            if self._preprocess is not None:
                try:
                    self._preprocess.configure_remote_cache("", "")
                except Exception:
                    pass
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
        self._remote_cache_url = str(url or "").strip().rstrip("/")
        if self.get_remote_cache_role() == "client" and self._preprocess is not None:
            try:
                self._preprocess.configure_remote_cache(
                    self._remote_cache_url, self.get_remote_cache_token()
                )
            except Exception as e:
                print(f"[remote-cache] client config failed: {e}", flush=True)
        return self._remote_cache_url

    def set_remote_cache_token(self, token):
        self._remote_cache_token = str(token or "").strip()
        role = self.get_remote_cache_role()
        if role == "server":
            try:
                self._start_remote_cache_server()
            except Exception as e:
                print(f"[remote-cache] server failed to start: {e}", flush=True)
        elif role == "client" and self._preprocess is not None:
            try:
                self._preprocess.configure_remote_cache(
                    self.get_remote_cache_url(), self._remote_cache_token
                )
            except Exception as e:
                print(f"[remote-cache] client config failed: {e}", flush=True)
        return self._remote_cache_token
