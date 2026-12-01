"""Reading playlists from YouTube Music via the unofficial ytmusicapi library."""
from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

LIKED_MUSIC = "LM"
EPISODES_FOR_LATER = "SE"

# videoType values ytmusicapi reports
OFFICIAL_AUDIO = "MUSIC_VIDEO_TYPE_ATV"     # clean "Topic" track: tidy title and artist
OFFICIAL_VIDEO = "MUSIC_VIDEO_TYPE_OMV"
USER_UPLOAD = "MUSIC_VIDEO_TYPE_UGC"
PODCAST = "MUSIC_VIDEO_TYPE_PODCAST_EPISODE"


@dataclass
class YTPlaylist:
    id: str
    title: str
    count: int | None = None

    @property
    def special(self) -> bool:
        return self.id in (LIKED_MUSIC, EPISODES_FOR_LATER)


@dataclass
class YTTrack:
    video_id: str
    title: str
    artists: list[str] = field(default_factory=list)
    album: str = ""
    duration_s: int | None = None
    video_type: str | None = None
    available: bool = True

    @property
    def artist(self) -> str:
        return ", ".join(self.artists)

    @property
    def is_clean(self) -> bool:
        """Official audio tracks already have a proper title and artist."""
        return self.video_type == OFFICIAL_AUDIO or bool(self.album)


VIDEO_PLAYLIST_SHARE = 0.6   # this share of plain videos makes a "video" playlist


def is_plain_video(track: YTTrack) -> bool:
    """An ordinary YouTube video (talk, tutorial, vlog) rather than music.

    YouTube Music tags songs, music videos and music uploads with a music
    video type; ordinary videos come back with none and no album.
    """
    return track.video_type is None and not track.album


def is_video_playlist(tracks: list[YTTrack]) -> bool:
    if not tracks:
        return False
    plain = sum(1 for t in tracks if is_plain_video(t))
    return plain / len(tracks) >= VIDEO_PLAYLIST_SHARE


def _to_int(value) -> int | None:
    if value is None:
        return None
    digits = re.sub(r"[^\d]", "", str(value))
    return int(digits) if digits else None


_HEADER_LINE = re.compile(r"^(:?[A-Za-z0-9-]+):[ \t]+(.*)$")
_HEADER_NAME = re.compile(r"^:?[A-Za-z0-9-]+:?$")


def parse_headers(text: str) -> dict[str, str]:
    """Turn request headers copied from a browser into a {name: value} dict.

    Copes with the "name: value" layout (Firefox, Chrome's raw view) and with
    Chrome's default layout, which puts each name and value on separate
    lines. HTTP/2 pseudo-headers (":authority" and so on), the request line
    and Chrome's multi-line "Decoded:" block are dropped. ytmusicapi's own
    parser mistakes some of these for headers, which breaks every request.
    """
    headers: dict[str, str] = {}
    pending: str | None = None
    in_decoded = False
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if in_decoded:
            in_decoded = line != "}"
            continue
        if line.lower() in ("decoded:", "decoded"):
            in_decoded, pending = True, None
            continue
        if pending is not None:
            if not pending.startswith(":"):
                headers[pending.lower()] = line
            pending = None
            continue
        match = _HEADER_LINE.match(line)
        if match:
            name, value = match.groups()
            if not name.startswith(":"):
                headers[name.lower()] = value.strip()
        elif _HEADER_NAME.match(line):
            pending = line.rstrip(":") if line != ":" else None
    return headers


def parse_playlist_ref(ref: str) -> str | None:
    """Pull a playlist ID out of a URL or a bare ID. Returns None for plain names."""
    ref = ref.strip()
    if "://" in ref or ref.startswith(("music.youtube.com", "www.youtube.com", "youtube.com")):
        if "://" not in ref:
            ref = "https://" + ref
        parsed = urllib.parse.urlparse(ref)
        query = dict(urllib.parse.parse_qsl(parsed.query))
        if "list" in query:
            return query["list"]
        match = re.search(r"/browse/VL([\w-]+)", parsed.path)
        if match:
            return match.group(1)
        return None
    if re.fullmatch(r"(PL|OLAK5uy_|RDCLAK|VL)[\w-]{10,}", ref) or ref in (LIKED_MUSIC,):
        return ref[2:] if ref.startswith("VL") else ref
    return None


def track_from_ytm(item: dict) -> YTTrack | None:
    video_id = item.get("videoId")
    title = (item.get("title") or "").strip()
    if not title:
        return None
    artists = [a.get("name", "") for a in item.get("artists") or [] if a and a.get("name")]
    album = (item.get("album") or {}).get("name", "") if item.get("album") else ""
    if not video_id:
        # Rare (some uploads). Build a stable key so caching still works.
        video_id = "noid:" + re.sub(r"\W+", "-", f"{artists[:1]}-{title}".lower())
    return YTTrack(
        video_id=video_id,
        title=title,
        artists=artists,
        album=album or "",
        duration_s=item.get("duration_seconds"),
        video_type=item.get("videoType"),
        available=item.get("isAvailable", True) is not False,
    )


class YouTubeMusic:
    def __init__(self, auth_path: Path, cfg: dict, client=None):
        self._cache: dict[str, tuple[YTPlaylist, list[YTTrack]]] = {}
        if client is not None:
            self.api = client
            return
        from ytmusicapi import YTMusic

        if not Path(auth_path).exists():
            raise FileNotFoundError(
                "Not logged in to YouTube Music. Run: ytm2spotify setup youtube"
            )
        if cfg.get("ytm_auth_type") == "oauth":
            from ytmusicapi import OAuthCredentials

            creds = OAuthCredentials(
                client_id=cfg["ytm_client_id"], client_secret=cfg["ytm_client_secret"]
            )
            self.api = YTMusic(str(auth_path), oauth_credentials=creds)
        else:
            self.api = YTMusic(str(auth_path))

    def playlists(self) -> list[YTPlaylist]:
        out = []
        for item in self.api.get_library_playlists(limit=None) or []:
            pid = item.get("playlistId")
            if not pid:
                continue
            if pid.startswith("VL"):
                pid = pid[2:]
            out.append(YTPlaylist(id=pid, title=item.get("title") or "(untitled)",
                                  count=_to_int(item.get("count"))))
        return out

    def playlist(self, playlist_id: str) -> tuple[YTPlaylist, list[YTTrack]]:
        if playlist_id in self._cache:
            return self._cache[playlist_id]
        data = self.api.get_playlist(playlist_id, limit=None)
        tracks = [t for t in (track_from_ytm(i) for i in data.get("tracks") or []) if t]
        info = YTPlaylist(id=playlist_id, title=data.get("title") or playlist_id,
                          count=len(tracks))
        self._cache[playlist_id] = (info, tracks)
        return info, tracks
