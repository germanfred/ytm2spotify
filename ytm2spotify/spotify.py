"""A small Spotify Web API client.

Written by hand rather than using a library, because Spotify changed its
Development Mode endpoints in February 2026 (playlists are now created with
POST /me/playlists and filled with POST /playlists/{id}/items, and search
returns at most 10 results). Login uses the PKCE flow, so no client secret
is needed.
"""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
import threading
import time
import urllib.parse
import webbrowser
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Callable

import requests

AUTH_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"
API = "https://api.spotify.com/v1"
REDIRECT_HOST = "127.0.0.1"
REDIRECT_PORT = 8888
REDIRECT_URI = f"http://{REDIRECT_HOST}:{REDIRECT_PORT}/callback"
SCOPES = " ".join([
    "playlist-read-private",
    "playlist-modify-private",
    "playlist-modify-public",
    "user-library-read",
    "user-library-modify",
])
SEARCH_LIMIT = 10          # Development Mode maximum
ADD_BATCH = 100
DEFAULT_PACE = 1.0      # seconds between Spotify requests (change with --pace)
LIBRARY_BATCH = 40


class SpotifyError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"Spotify returned {status}: {message}")
        self.status = status


class RateLimited(Exception):
    """Spotify wants us to wait longer than is sensible to sit through."""

    def __init__(self, retry_after: int):
        super().__init__(f"Rate limited for {retry_after} seconds")
        self.retry_after = retry_after


class NotLoggedIn(Exception):
    pass


@dataclass
class SpotifyTrack:
    uri: str
    name: str
    artists: list[str] = field(default_factory=list)
    album: str = ""
    duration_s: int | None = None

    @property
    def artist(self) -> str:
        return ", ".join(self.artists)


def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:128]
    digest = hashlib.sha256(verifier.encode()).digest()
    challenge = base64.urlsafe_b64encode(digest).decode().rstrip("=")
    return verifier, challenge


class _CallbackHandler(BaseHTTPRequestHandler):
    result: dict = {}

    def do_GET(self):  # noqa: N802 (http.server naming)
        query = urllib.parse.urlparse(self.path).query
        params = dict(urllib.parse.parse_qsl(query))
        if not urllib.parse.urlparse(self.path).path.startswith("/callback"):
            self.send_response(404)
            self.end_headers()
            return
        _CallbackHandler.result = params
        ok = "code" in params
        body = (
            "<h2>All done.</h2><p>You can close this tab and go back to Terminal.</p>"
            if ok else
            f"<h2>Login didn't work.</h2><p>{params.get('error', 'Unknown error')}</p>"
        )
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *args):  # keep Terminal quiet
        pass


class SpotifyClient:
    def __init__(self, client_id: str, token_path: Path,
                 session: requests.Session | None = None,
                 sleep: Callable[[float], None] = time.sleep,
                 max_wait: int = 90,
                 pause_between: float = DEFAULT_PACE,
                 clock: Callable[[], float] = time.monotonic):
        self.client_id = client_id
        self.token_path = Path(token_path)
        self.http = session or requests.Session()
        self.sleep = sleep
        self.max_wait = max_wait
        self.pause_between = pause_between   # minimum seconds between requests
        self.clock = clock
        self._last_request: float | None = None
        self._token: dict | None = None
        self.requests_made = 0

    # Login -------------------------------------------------------------

    def login(self, open_browser: bool = True, timeout: int = 300) -> None:
        verifier, challenge = _pkce_pair()
        state = secrets.token_urlsafe(16)
        params = {
            "client_id": self.client_id,
            "response_type": "code",
            "redirect_uri": REDIRECT_URI,
            "code_challenge_method": "S256",
            "code_challenge": challenge,
            "scope": SCOPES,
            "state": state,
        }
        url = f"{AUTH_URL}?{urllib.parse.urlencode(params)}"

        _CallbackHandler.result = {}
        server = HTTPServer((REDIRECT_HOST, REDIRECT_PORT), _CallbackHandler)
        server.timeout = 1
        print("Opening Spotify in your browser to log in...")
        print(f"If nothing opens, paste this link into your browser:\n\n  {url}\n")
        if open_browser:
            threading.Timer(0.5, lambda: webbrowser.open(url)).start()

        deadline = time.time() + timeout
        try:
            while not _CallbackHandler.result and time.time() < deadline:
                server.handle_request()
        finally:
            server.server_close()

        result = _CallbackHandler.result
        if not result:
            raise NotLoggedIn("Timed out waiting for the Spotify login.")
        if result.get("state") != state:
            raise NotLoggedIn("Login response didn't match (state mismatch). Try again.")
        if "code" not in result:
            raise NotLoggedIn(f"Spotify login failed: {result.get('error', 'unknown error')}")

        resp = self.http.post(TOKEN_URL, data={
            "grant_type": "authorization_code",
            "code": result["code"],
            "redirect_uri": REDIRECT_URI,
            "client_id": self.client_id,
            "code_verifier": verifier,
        }, timeout=30)
        if resp.status_code != 200:
            raise NotLoggedIn(f"Couldn't get a Spotify token: {resp.text}")
        self._save_token(resp.json())

    def _save_token(self, data: dict) -> None:
        token = dict(self._token or {})
        token.update(data)
        token["expires_at"] = time.time() + int(data.get("expires_in", 3600)) - 60
        self._token = token
        self.token_path.write_text(json.dumps(token, indent=2))
        try:
            self.token_path.chmod(0o600)
        except OSError:
            pass

    def _load_token(self) -> dict:
        if self._token is None:
            if not self.token_path.exists():
                raise NotLoggedIn("Not logged in to Spotify. Run: ytm2spotify setup spotify")
            self._token = json.loads(self.token_path.read_text())
        return self._token

    def _refresh(self) -> None:
        token = self._load_token()
        if "refresh_token" not in token:
            raise NotLoggedIn("Spotify login has expired. Run: ytm2spotify setup spotify")
        resp = self.http.post(TOKEN_URL, data={
            "grant_type": "refresh_token",
            "refresh_token": token["refresh_token"],
            "client_id": self.client_id,
        }, timeout=30)
        if resp.status_code != 200:
            raise NotLoggedIn("Spotify login has expired. Run: ytm2spotify setup spotify")
        self._save_token(resp.json())

    def _access_token(self) -> str:
        token = self._load_token()
        if time.time() >= token.get("expires_at", 0):
            self._refresh()
            token = self._load_token()
        return token["access_token"]

    def is_logged_in(self) -> bool:
        return self.token_path.exists()

    # Requests ----------------------------------------------------------

    def _request(self, method: str, path: str, **kwargs) -> dict:
        url = path if path.startswith("http") else f"{API}{path}"
        refreshed = False
        server_errors = 0
        while True:
            headers = {"Authorization": f"Bearer {self._access_token()}"}
            self._keep_pace()
            resp = self.http.request(method, url, headers=headers, timeout=30, **kwargs)
            self.requests_made += 1

            if resp.status_code == 429:
                wait = int(resp.headers.get("Retry-After", "5") or 5)
                if wait > self.max_wait:
                    raise RateLimited(wait)
                print(f"  Spotify asked for a breather - waiting {wait}s...")
                self.sleep(wait + 1)
                continue
            if resp.status_code == 401 and not refreshed:
                self._refresh()
                refreshed = True
                continue
            if resp.status_code >= 500 and server_errors < 4:
                server_errors += 1
                self.sleep(2 ** server_errors)
                continue
            if resp.status_code >= 400:
                try:
                    message = resp.json().get("error", {}).get("message", resp.text)
                except ValueError:
                    message = resp.text
                raise SpotifyError(resp.status_code, message)

            if not resp.content:
                return {}
            try:
                return resp.json()
            except ValueError:
                return {}

    def _keep_pace(self) -> None:
        """Space requests out evenly. Spotify answers bursts with a 429 and, if
        they keep coming, a ban that can last a day."""
        if self.pause_between and self._last_request is not None:
            wait = self._last_request + self.pause_between - self.clock()
            if wait > 0:
                self.sleep(wait)
        self._last_request = self.clock()

    # API calls ---------------------------------------------------------

    def me(self) -> dict:
        return self._request("GET", "/me")

    def search_tracks(self, query: str, limit: int = SEARCH_LIMIT) -> list[SpotifyTrack]:
        data = self._request("GET", "/search", params={
            "q": query, "type": "track", "limit": min(limit, SEARCH_LIMIT),
        })
        out = []
        for item in (data.get("tracks") or {}).get("items") or []:
            if not item or not item.get("uri"):
                continue
            out.append(SpotifyTrack(
                uri=item["uri"],
                name=item.get("name", ""),
                artists=[a.get("name", "") for a in item.get("artists") or []],
                album=(item.get("album") or {}).get("name", ""),
                duration_s=round(item["duration_ms"] / 1000) if item.get("duration_ms") else None,
            ))
        return out

    def my_playlist_ids(self) -> set[str]:
        ids: set[str] = set()
        url: str | None = "/me/playlists?limit=50"
        while url:
            data = self._request("GET", url)
            for item in data.get("items") or []:
                if item and item.get("id"):
                    ids.add(item["id"])
            url = data.get("next")
        return ids

    def create_playlist(self, name: str, description: str = "", public: bool = False) -> str:
        data = self._request("POST", "/me/playlists", json={
            "name": name[:100],
            "description": description[:300],
            "public": public,
        })
        return data["id"]

    def add_to_playlist(self, playlist_id: str, uris: list[str],
                        on_batch: Callable[[list[str]], None] | None = None) -> None:
        for i in range(0, len(uris), ADD_BATCH):
            batch = uris[i:i + ADD_BATCH]
            self._request("POST", f"/playlists/{playlist_id}/items", json={"uris": batch})
            if on_batch:
                on_batch(batch)

    def replace_playlist(self, playlist_id: str, uris: list[str],
                         on_batch: Callable[[list[str]], None] | None = None) -> None:
        """Swap a playlist's contents for these songs, keeping its name and link."""
        first, rest = uris[:ADD_BATCH], uris[ADD_BATCH:]
        self._request("PUT", f"/playlists/{playlist_id}/items", json={"uris": first})
        if on_batch and first:
            on_batch(first)
        self.add_to_playlist(playlist_id, rest, on_batch=on_batch)

    def save_to_library(self, uris: list[str],
                        on_batch: Callable[[list[str]], None] | None = None) -> None:
        for i in range(0, len(uris), LIBRARY_BATCH):
            batch = uris[i:i + LIBRARY_BATCH]
            self._request("PUT", "/me/library", json={"uris": batch})
            if on_batch:
                on_batch(batch)
