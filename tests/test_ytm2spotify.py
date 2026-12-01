"""Tests with fake YouTube Music, Spotify and AI - no network needed.

Run with:  python -m pytest
"""
from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest

from ytm2spotify import cli, config
from ytm2spotify.ai import AIHelper, CleanTitle, extract_json
from ytm2spotify.matcher import Matcher, norm, rules_clean, score
from ytm2spotify.spotify import RateLimited, SpotifyClient, SpotifyTrack
from ytm2spotify.store import Store
from ytm2spotify.youtube import (LIKED_MUSIC, OFFICIAL_AUDIO, OFFICIAL_VIDEO, YTPlaylist,
                                 YTTrack, parse_playlist_ref, track_from_ytm)


# Small pieces -------------------------------------------------------------

def test_parse_playlist_ref():
    assert parse_playlist_ref("https://music.youtube.com/playlist?list=PLabc123def456ghi") == "PLabc123def456ghi"
    assert parse_playlist_ref("music.youtube.com/playlist?list=PLabc123def456ghi&si=x") == "PLabc123def456ghi"
    assert parse_playlist_ref("https://music.youtube.com/browse/VLPLabc123def456ghi") == "PLabc123def456ghi"
    assert parse_playlist_ref("PLabc123def456ghi") == "PLabc123def456ghi"
    assert parse_playlist_ref("LM") == LIKED_MUSIC
    assert parse_playlist_ref("Sunday Drive") is None


def test_parse_selection():
    assert cli.parse_selection("all", 4) == [0, 1, 2, 3]
    assert cli.parse_selection("1,3-4", 4) == [0, 2, 3]
    assert cli.parse_selection("none", 4) == []
    with pytest.raises(ValueError):
        cli.parse_selection("9", 4)


def test_resolve_playlist_by_name():
    lib = [YTPlaylist("PL1aaaaaaaaaaaa", "Sunday Drive"), YTPlaylist("PL2aaaaaaaaaaaa", "Gym"),
           YTPlaylist("PL3aaaaaaaaaaaa", "Gym Extra")]
    assert cli.resolve_playlist("sunday", lib).id == "PL1aaaaaaaaaaaa"
    assert cli.resolve_playlist("Gym", lib).id == "PL2aaaaaaaaaaaa"     # exact beats partial
    with pytest.raises(cli.UserError):
        cli.resolve_playlist("nothing like it", lib)
    lib.append(YTPlaylist("PL4aaaaaaaaaaaa", "Gym"))
    with pytest.raises(cli.UserError):
        cli.resolve_playlist("Gym", lib)


def test_track_from_ytm():
    t = track_from_ytm({"videoId": "abc", "title": "Yellow", "artists": [{"name": "Coldplay"}],
                        "album": {"name": "Parachutes"}, "duration_seconds": 269,
                        "videoType": OFFICIAL_AUDIO})
    assert t.artist == "Coldplay" and t.is_clean and t.duration_s == 269


def test_norm_keeps_real_words():
    assert norm("With or Without You") == "with or without you"
    assert norm("Video Killed the Radio Star") == "video killed the radio star"
    assert norm("Lose Control (feat. Missy)") .startswith("lose control")


def test_rules_clean_music_video():
    t = YTTrack("v1", "Coldplay - Yellow (Official Video) [4K]", ["ColdplayVEVO"],
                duration_s=280, video_type=OFFICIAL_VIDEO)
    c = rules_clean(t)
    assert c.artist == "Coldplay" and c.title == "Yellow" and c.version == "original"


def test_rules_clean_keeps_live():
    t = YTTrack("v2", "Oasis - Wonderwall (Live at Knebworth)", ["Oasis"], video_type=OFFICIAL_VIDEO)
    c = rules_clean(t)
    assert "live" in c.title.lower() and c.version == "live"


def test_score_prefers_studio_over_live():
    yt = YTTrack("v", "Wonderwall", ["Oasis"], album="(What's the Story)", duration_s=258,
                 video_type=OFFICIAL_AUDIO)
    clean = rules_clean(yt)
    studio = SpotifyTrack("spotify:track:1", "Wonderwall - Remastered", ["Oasis"], "Morning Glory", 258)
    live = SpotifyTrack("spotify:track:2", "Wonderwall - Live", ["Oasis"], "Live", 270)
    cover = SpotifyTrack("spotify:track:3", "Wonderwall", ["Ryan Adams"], "Love Is Hell", 230)
    s_studio, s_live, s_cover = (score(clean, yt, x) for x in (studio, live, cover))
    assert s_studio >= 0.9
    assert s_studio > s_live and s_studio > s_cover


def test_extract_json():
    assert extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json('Sure! [{"i": 0}] hope that helps') == [{"i": 0}]


# Fakes --------------------------------------------------------------------

CATALOGUE = [
    SpotifyTrack("spotify:track:yellow", "Yellow", ["Coldplay"], "Parachutes", 269),
    SpotifyTrack("spotify:track:yellow-live", "Yellow - Live in Buenos Aires", ["Coldplay"], "Live", 300),
    SpotifyTrack("spotify:track:wonderwall", "Wonderwall - Remastered", ["Oasis"], "Morning Glory", 258),
    SpotifyTrack("spotify:track:hey", "Hey Jude - Remastered 2015", ["The Beatles"], "1", 431),
    SpotifyTrack("spotify:track:mrb", "Mr. Brightside", ["The Killers"], "Hot Fuss", 222),
    SpotifyTrack("spotify:track:new", "Dancing Queen", ["ABBA"], "Arrival", 231),
]


class FakeSpotify:
    def __init__(self, rate_limit_after: int | None = None):
        self.playlists: dict[str, list[str]] = {}
        self.library: list[str] = []
        self.searches = 0
        self.rate_limit_after = rate_limit_after
        self.adds = 0

    def search_tracks(self, query, limit=10):
        self.searches += 1
        words = [w for w in norm(query.replace("track:", " ").replace("artist:", " ")).split() if len(w) > 2]
        hits = [t for t in CATALOGUE
                if sum(w in norm(f"{t.name} {t.artist}") for w in words) >= max(1, len(words) // 2)]
        return hits[:limit]

    def create_playlist(self, name, description="", public=False):
        pid = f"sp{len(self.playlists) + 1}"
        self.playlists[pid] = []
        self.names = getattr(self, "names", {})
        self.names[pid] = name
        return pid

    def my_playlist_ids(self):
        return set(self.playlists)

    def add_to_playlist(self, pid, uris, on_batch=None):
        for i in range(0, len(uris), 2):          # tiny batches to exercise resume
            if self.rate_limit_after is not None and self.adds >= self.rate_limit_after:
                raise RateLimited(600)
            batch = uris[i:i + 2]
            self.playlists[pid].extend(batch)
            self.adds += 1
            if on_batch:
                on_batch(batch)

    def replace_playlist(self, pid, uris, on_batch=None):
        self.playlists[pid] = []
        self.add_to_playlist(pid, uris, on_batch=on_batch)

    def save_to_library(self, uris, on_batch=None):
        self.library.extend(uris)
        if on_batch:
            on_batch(uris)


class FakeYT:
    def __init__(self, playlists: dict[str, tuple[str, list[YTTrack]]]):
        self.data = playlists

    def playlists(self):
        return [YTPlaylist(pid, title, len(tracks)) for pid, (title, tracks) in self.data.items()]

    def playlist(self, pid):
        title, tracks = self.data[pid]
        return YTPlaylist(pid, title, len(tracks)), list(tracks)


class FakeAnthropic:
    """Pretends to be the Anthropic client. Cleans titles and judges candidates."""

    def __init__(self):
        self.messages = self
        self.models_used = []

    def create(self, model, max_tokens, system, messages, **extra):
        self.models_used.append(model)
        self.extra = extra
        payload = json.loads(messages[0]["content"])
        if isinstance(payload, list):                       # title clean-up
            out = []
            for item in payload:
                title = item["title"]
                if "Podcast" in title:
                    out.append({"i": item["i"], "artist": "", "title": title,
                                "version": "other", "is_music": False})
                    continue
                if "Medley" in title:
                    out.append({"i": item["i"], "artist": "Various", "title": title,
                                "version": "original", "is_music": True,
                                "parts": [{"artist": "Coldplay", "title": "Yellow"},
                                          {"artist": "The Killers", "title": "Mr. Brightside"}]})
                    continue
                artist, _, song = title.partition(" - ")
                song = song.split(" (")[0].split(" [")[0]
                out.append({"i": item["i"], "artist": artist, "title": song,
                            "version": "original", "is_music": True})
            text = json.dumps(out)
        else:                                               # judge
            want = payload["youtube_track"]["cleaned"]["title"].lower()
            artist = payload["youtube_track"]["cleaned"]["artist"].lower()
            choice = None
            for c in payload["spotify_candidates"]:
                if (c["name"].lower().startswith(want) and "live" not in c["name"].lower()
                        and artist in c["artists"].lower()):
                    choice = c["number"]
                    break
            conf = 0.9 if choice else 0.2
            text = json.dumps({"choice": choice, "confidence": conf, "reason": "test"})
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)],
                               usage=SimpleNamespace(input_tokens=10, output_tokens=5))


def make_tracks():
    return [
        YTTrack("y1", "Yellow", ["Coldplay"], "Parachutes", 269, OFFICIAL_AUDIO),
        YTTrack("y2", "Oasis - Wonderwall (Official Video)", ["OasisVEVO"], "", 290, OFFICIAL_VIDEO),
        YTTrack("y3", "The Beatles - Hey Jude [HD]", ["Some Fan"], "", 431, "MUSIC_VIDEO_TYPE_UGC"),
        YTTrack("y4", "Mystery Band - Song Nobody Has", ["Mystery Band"], "", 200, "MUSIC_VIDEO_TYPE_UGC"),
        YTTrack("y5", "Weekly Podcast Ep 4", ["Pod People"], "", 3600, "MUSIC_VIDEO_TYPE_UGC"),
        YTTrack("y1", "Yellow", ["Coldplay"], "Parachutes", 269, OFFICIAL_AUDIO),   # duplicate
    ]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("YTM2SPOTIFY_HOME", str(tmp_path))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    config.save({"spotify_client_id": "x"})
    sp = FakeSpotify()
    yt = FakeYT({
        "PLroad000000000": ("Road Trip", make_tracks()),
        "PLgym0000000000": ("Gym", [YTTrack("g1", "Mr. Brightside", ["The Killers"], "Hot Fuss", 222, OFFICIAL_AUDIO),
                                    YTTrack("y1", "Yellow", ["Coldplay"], "Parachutes", 269, OFFICIAL_AUDIO)]),
        LIKED_MUSIC: ("Liked Music", [YTTrack("l1", "Yellow", ["Coldplay"], "Parachutes", 269, OFFICIAL_AUDIO)]),
    })
    fake_ai_client = FakeAnthropic()
    state = SimpleNamespace(sp=sp, yt=yt, ai_client=fake_ai_client, use_ai=True)

    monkeypatch.setattr(cli, "get_spotify", lambda cfg, required=True: state.sp)
    monkeypatch.setattr(cli, "get_youtube", lambda cfg: state.yt)

    def fake_get_ai(cfg, args):
        if args.no_ai or not state.use_ai:
            return None
        return AIHelper(client=state.ai_client, model="claude-haiku-5-5",
                        escalation_model="claude-sonnet-5-5" if args.escalate else None)
    monkeypatch.setattr(cli, "get_ai", fake_get_ai)
    return state


# End to end -----------------------------------------------------------------

def test_convert_single_with_ai(env, capsys):
    assert cli.main(["convert", "road"]) == 0
    out = capsys.readouterr().out
    (pid, uris), = env.sp.playlists.items()
    assert env.sp.names[pid] == "Road Trip"
    assert uris == ["spotify:track:yellow", "spotify:track:wonderwall", "spotify:track:hey"]
    assert "4 matched, 1 need attention, 1 skipped" in out   # the duplicate counts twice
    assert "ytm2spotify report" in out


def test_rerun_adds_only_new_songs_and_reuses_cache(env, capsys):
    cli.main(["convert", "Road Trip"])
    searches = env.sp.searches
    env.yt.data["PLroad000000000"][1].append(
        YTTrack("y9", "Dancing Queen", ["ABBA"], "Arrival", 231, OFFICIAL_AUDIO))
    cli.main(["convert", "Road Trip"])
    out = capsys.readouterr().out
    assert len(env.sp.playlists) == 1
    assert list(env.sp.playlists.values())[0][-1] == "spotify:track:new"
    assert "Adding 1 new songs" in out
    assert env.sp.searches - searches <= 2           # only the new song was searched


def test_deleted_spotify_playlist_is_recreated(env, capsys):
    cli.main(["convert", "Gym"])
    env.sp.playlists.clear()
    cli.main(["convert", "Gym"])
    assert "deleted - creating a new one" in capsys.readouterr().out
    assert len(env.sp.playlists) == 1


def test_all_with_picker(env, monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda prompt="": "2")
    cli.main(["convert", "--all"])
    out = capsys.readouterr().out
    assert "Liked Music" not in out.split("Which ones?")[0]     # excluded without --include-liked
    assert len(env.sp.playlists) == 1 and "Gym" in env.sp.names.values()


def test_all_yes_include_liked_to_library(env):
    assert cli.main(["convert", "--all", "--yes", "--include-liked", "--liked-to-library"]) == 0
    assert env.sp.library == ["spotify:track:yellow"]
    assert len(env.sp.playlists) == 2


def test_dry_run_changes_nothing(env, capsys):
    cli.main(["convert", "Road Trip", "--dry-run"])
    assert env.sp.playlists == {}
    assert "Dry run" in capsys.readouterr().out


def test_rate_limit_then_resume(env, capsys):
    env.sp.rate_limit_after = 1                      # first batch of 2 lands, then 429
    assert cli.main(["convert", "Road Trip"]) == cli.EXIT_RATE_LIMITED
    assert "carry on where it stopped" in capsys.readouterr().out
    (pid, uris), = env.sp.playlists.items()
    assert len(uris) == 2
    env.sp.rate_limit_after = None
    assert cli.main(["convert", "Road Trip"]) == 0
    assert env.sp.playlists[pid] == ["spotify:track:yellow", "spotify:track:wonderwall",
                                     "spotify:track:hey"]


def test_no_ai_mode(env, capsys):
    assert cli.main(["convert", "Road Trip", "--no-ai"]) == 0
    out = capsys.readouterr().out
    assert "AI matching is off" in out
    assert env.ai_client.models_used == []


def test_retry_unmatched_and_escalate(env, capsys):
    env.yt.data["PLroad000000000"][1].append(
        YTTrack("y8", "Ghost Act - Wonderwall (Cover)", ["Ghost Act"], "", 240, "MUSIC_VIDEO_TYPE_UGC"))
    cli.main(["convert", "Road Trip"])
    assert env.sp.playlists["sp1"].count("spotify:track:wonderwall") == 1   # cover not matched
    env.ai_client.models_used.clear()
    cli.main(["convert", "Road Trip", "--retry-unmatched", "--escalate"])
    assert "claude-sonnet-5-5" in env.ai_client.models_used


def test_report_and_csv(env, tmp_path, capsys):
    cli.main(["convert", "Road Trip"])
    csv_path = tmp_path / "r.csv"
    assert cli.main(["report", "--csv", str(csv_path)]) == 0
    out = capsys.readouterr().out
    assert "MISS" in out and "SKIP" in out
    assert "Song Nobody Has" in csv_path.read_text()


def test_usage_errors(env, capsys):
    assert cli.main(["convert"]) == 1
    assert "--all" in capsys.readouterr().err
    assert cli.main(["convert", "Nope Not Here"]) == 1


def test_status_runs(env, capsys):
    assert cli.main(["status"]) == 0
    assert "Spotify:" in capsys.readouterr().out


# Spotify client ---------------------------------------------------------------

class FakeResponse:
    def __init__(self, status, data=None, headers=None):
        self.status_code = status
        self._data = data
        self.headers = headers or {}
        self.content = b"" if data is None else json.dumps(data).encode()
        self.text = self.content.decode()

    def json(self):
        if self._data is None:
            raise ValueError
        return self._data


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        return self.responses.pop(0)

    def post(self, url, data=None, timeout=None):
        self.calls.append(("POST", url, {"data": data}))
        return FakeResponse(200, {"access_token": "new", "expires_in": 3600})


def _client(tmp_path, responses):
    token = tmp_path / "t.json"
    token.write_text(json.dumps({"access_token": "a", "refresh_token": "r",
                                 "expires_at": time.time() + 999}))
    session = FakeSession(responses)
    waits = []
    return SpotifyClient("cid", token, session=session, sleep=waits.append, pause_between=0), session, waits


def test_spotify_short_429_waits_and_retries(tmp_path):
    item = {"uri": "spotify:track:x", "name": "X", "artists": [{"name": "A"}],
            "album": {"name": "B"}, "duration_ms": 200000}
    client, session, waits = _client(tmp_path, [
        FakeResponse(429, {}, {"Retry-After": "3"}),
        FakeResponse(200, {"tracks": {"items": [item]}}),
    ])
    tracks = client.search_tracks("x", limit=50)
    assert tracks[0].duration_s == 200 and waits == [4]
    assert session.calls[-1][2]["params"]["limit"] == 10     # capped for Development Mode


def test_spotify_long_429_raises(tmp_path):
    client, _, _ = _client(tmp_path, [FakeResponse(429, {}, {"Retry-After": "3600"})])
    with pytest.raises(RateLimited):
        client.search_tracks("x")


def test_spotify_401_refreshes_token(tmp_path):
    client, session, _ = _client(tmp_path, [FakeResponse(401, {}), FakeResponse(200, {"id": "me"})])
    assert client.me() == {"id": "me"}
    assert any(c[0] == "POST" and "token" in c[1] for c in session.calls)


def test_spotify_uses_new_endpoints(tmp_path):
    client, session, _ = _client(tmp_path, [FakeResponse(201, {"id": "pl1"})] +
                                 [FakeResponse(201, {"snapshot_id": "s"})] * 3)
    pid = client.create_playlist("Test")
    batches = []
    client.add_to_playlist(pid, [f"spotify:track:{i}" for i in range(250)], on_batch=batches.append)
    urls = [c[1] for c in session.calls]
    assert urls[0].endswith("/me/playlists")
    assert all(u.endswith("/playlists/pl1/items") for u in urls[1:])
    assert [len(b) for b in batches] == [100, 100, 50]



def test_spotify_replace_playlist(tmp_path):
    client, session, _ = _client(tmp_path, [FakeResponse(200, {"snapshot_id": "s"})] * 3)
    batches = []
    client.replace_playlist("pl1", [f"spotify:track:{i}" for i in range(150)], on_batch=batches.append)
    methods = [c[0] for c in session.calls]
    urls = [c[1] for c in session.calls]
    assert methods == ["PUT", "POST"]
    assert all(u.endswith("/playlists/pl1/items") for u in urls)
    assert [len(b) for b in batches] == [100, 50]

def test_store_roundtrip(tmp_path):
    from ytm2spotify.store import Match
    s = Store(tmp_path / "db.sqlite")
    s.save_match(Match("v", "T", "A", "matched", "exact", 0.95, "spotify:track:1", "T", "A"))
    assert s.get_match("v").spotify_uri == "spotify:track:1"
    s.save_conversion("PL", "Title", "sp1", "playlist")
    s.mark_added("PL", ["u1", "u2"])
    assert s.added_uris("PL") == {"u1", "u2"}


# Reading YouTube Music headers ---------------------------------------------

LONG_HEADERS = "accept: */*\ncookie: " + "SID=" + "x" * 3000 + "\nuser-agent: test\n"


def _tty(monkeypatch, answer):
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda prompt="": answer)


def test_headers_read_from_clipboard(monkeypatch, capsys):
    _tty(monkeypatch, "")
    monkeypatch.setattr(cli, "_read_clipboard", lambda: LONG_HEADERS)
    assert cli._read_headers() == LONG_HEADERS


def test_headers_read_from_file(monkeypatch, tmp_path, capsys):
    f = tmp_path / "my headers.txt"
    f.write_text(LONG_HEADERS)
    _tty(monkeypatch, f"'{f}'")  # Finder drag-and-drop adds quotes
    assert cli._read_headers() == LONG_HEADERS


def test_headers_empty_clipboard_explains_fix(monkeypatch, capsys):
    _tty(monkeypatch, "")
    monkeypatch.setattr(cli, "_read_clipboard", lambda: "")
    with pytest.raises(cli.UserError, match="ytm2spotify setup youtube"):
        cli._read_headers()


def test_headers_file_path_with_escaped_spaces(monkeypatch, tmp_path, capsys):
    f = tmp_path / "my headers.txt"
    f.write_text(LONG_HEADERS)
    _tty(monkeypatch, str(f).replace(" ", "\\ "))
    assert cli._read_headers() == LONG_HEADERS


CHROME_SEPARATE_LINES = """:authority
music.youtube.com
:method
POST
:path
/youtubei/v1/browse?prettyPrint=false
:scheme
https
accept
*/*
authorization
SAPISIDHASH 123_abc
cookie
SID=fake; HSID=fake
x-client-data
CJa2yQEIo7bJAQ==
Decoded:
message ClientVariations {
  // Active Google-visible variation IDs on this client.
  repeated int32 variation_id = [3300111, 3300134];
}
x-goog-authuser
3
"""

FIREFOX_RAW = """POST /youtubei/v1/browse?prettyPrint=false HTTP/2
Host: music.youtube.com
Accept: */*
Authorization: SAPISIDHASH 123_abc
Cookie: SID=fake; HSID=fake
X-Goog-AuthUser: 0
"""


def test_parse_headers_chrome_separate_lines():
    from ytm2spotify.youtube import parse_headers
    h = parse_headers(CHROME_SEPARATE_LINES)
    assert h == {"accept": "*/*", "authorization": "SAPISIDHASH 123_abc",
                 "cookie": "SID=fake; HSID=fake", "x-client-data": "CJa2yQEIo7bJAQ==",
                 "x-goog-authuser": "3"}


def test_parse_headers_name_value_lines():
    from ytm2spotify.youtube import parse_headers
    h = parse_headers(FIREFOX_RAW)
    assert h["cookie"] == "SID=fake; HSID=fake"
    assert h["x-goog-authuser"] == "0"
    assert h["host"] == "music.youtube.com"
    assert not any(k.startswith(("/", ":", "post")) for k in h)


def test_parse_headers_chrome_with_colons():
    from ytm2spotify.youtube import parse_headers
    h = parse_headers(":method:\nPOST\ncookie:\nSID=fake\nx-goog-authuser:\n1\n")
    assert h == {"cookie": "SID=fake", "x-goog-authuser": "1"}


# Featured artists in titles --------------------------------------------------

def test_search_title_drops_featuring():
    from ytm2spotify.matcher import search_title
    assert search_title("Pariah (feat. Ninet Tayeb)") == "Pariah"
    assert search_title("Behind the Veil (feat. Terry Bozzio & Tony Hymas)") == "Behind the Veil"
    assert search_title("Song [with Someone]") == "Song"
    assert search_title("Song ft. Someone Else") == "Song"
    assert search_title("Live Forever (Live)") == "Live Forever (Live)"
    assert search_title("Without You") == "Without You"


class StrictSpotify:
    """Behaves like real Spotify: track:"..." must match the name exactly, and
    a loose query that's too long returns ten unrelated songs."""

    def __init__(self):
        self.queries = []
        self.real = SpotifyTrack(uri="spotify:track:pariah", name="Pariah",
                                 artists=["Steven Wilson", "Ninet Tayeb"],
                                 album="To the Bone", duration_s=283)
        self.junk = [SpotifyTrack(uri=f"spotify:track:junk{i}", name=f"Other Song {i}",
                                  artists=[f"Someone {i}"], album="X", duration_s=200)
                     for i in range(10)]

    def search_tracks(self, query, limit=10):
        self.queries.append(query)
        if query.startswith("track:"):
            return [self.real] if query.startswith('track:"Pariah"') else []
        return self.junk[:limit]


def test_featuring_title_still_matches():
    sp = StrictSpotify()
    yt = YTTrack(video_id="v1", title="Pariah (feat. Ninet Tayeb)", artists=["Steven Wilson"],
                 album="To the Bone", duration_s=283, video_type=OFFICIAL_AUDIO)
    clean = rules_clean(yt)
    result = Matcher(sp, None).match(yt, clean)
    assert result.status == "matched"
    assert result.spotify_uri == "spotify:track:pariah"
    assert len(sp.queries) == 2      # stops as soon as there's a clear winner


def test_search_helpers_strip_extras():
    from ytm2spotify.matcher import artist_names, base_title
    assert base_title("Here Comes the Sun - Remastered 2019") == "Here Comes the Sun"
    assert base_title("Yellow (Official Video) [HD]") == "Yellow"
    assert base_title("Wish You Were Here (Live at Wembley) (feat. X)") == "Wish You Were Here"
    assert artist_names("Steven Wilson feat. Ninet Tayeb") == ["Steven Wilson"]
    assert artist_names("Calvin Harris x Dua Lipa") == ["Calvin Harris x Dua Lipa", "Calvin Harris", "Dua Lipa"]
    assert artist_names("Simon & Garfunkel")[0] == "Simon & Garfunkel"
    assert artist_names("") == []


def test_rerun_hints_at_misses_and_fresh_retries_them(env, capsys):
    env.yt.data["PLroad000000000"][1].append(
        YTTrack("y8", "Ghost Act - Wonderwall (Cover)", ["Ghost Act"], "", 240, "MUSIC_VIDEO_TYPE_UGC"))
    cli.main(["convert", "Road Trip"])
    capsys.readouterr()
    cli.main(["convert", "Road Trip"])
    assert "--retry-unmatched" in capsys.readouterr().out
    env.ai_client.models_used.clear()
    cli.main(["convert", "Road Trip", "--fresh"])
    out = capsys.readouterr().out
    assert env.ai_client.models_used          # the miss was looked at again
    assert "--retry-unmatched" not in out


def test_fresh_rebuilds_same_playlist_in_order(env, capsys):
    cli.main(["convert", "Road Trip"])
    first = list(env.sp.playlists["sp1"])
    env.sp.playlists["sp1"].reverse()                       # scramble the Spotify copy
    cli.main(["convert", "Road Trip", "--fresh"])
    assert list(env.sp.playlists) == ["sp1"]               # no duplicate playlist
    assert env.sp.playlists["sp1"] == first                # original order restored
    assert "Rebuilding" in capsys.readouterr().out
    cli.main(["convert", "Road Trip"])
    assert env.sp.playlists["sp1"] == first                # nothing added twice afterwards


def test_recreated_playlist_gets_every_song_on_later_runs(env):
    cli.main(["convert", "Road Trip"])
    full = list(env.sp.playlists["sp1"])
    del env.sp.playlists["sp1"]                              # user deletes the copy
    env.sp.playlists["gone"] = []                            # so the new id differs
    cli.main(["convert", "Road Trip"])
    new_id = [p for p in env.sp.playlists if p != "gone"][0]
    assert env.sp.playlists[new_id] == full
    env.sp.playlists[new_id].clear()
    cli.main(["convert", "Road Trip", "--fresh"])
    assert env.sp.playlists[new_id] == full


# Video playlists and --exclude ------------------------------------------------

def _talks():
    return [YTTrack(f"v{i}", f"How to Grow Your Business, Part {i}", ["Some Channel"], "", 900, None)
            for i in range(5)]


def test_video_playlist_detection():
    from ytm2spotify.youtube import is_video_playlist
    assert is_video_playlist(_talks())
    assert not is_video_playlist(make_tracks())
    assert not is_video_playlist(make_tracks() + _talks()[:3])   # some talks in a music list
    assert not is_video_playlist([])


def test_all_leaves_out_video_playlists(env, capsys):
    env.yt.data["PLtalks00000000"] = ("Business Talks", _talks())
    cli.main(["convert", "--all", "--yes"])
    out = capsys.readouterr().out
    assert "Business Talks" in out and "--include-videos" in out
    assert "Business Talks" not in env.sp.names.values()
    assert len(env.sp.playlists) == 2


def test_list_marks_video_playlists(env, capsys):
    env.yt.data["PLtalks00000000"] = ("Business Talks", _talks())
    cli.main(["list"])
    line = [l for l in capsys.readouterr().out.splitlines() if "Business Talks" in l][0]
    assert "videos" in line


def test_all_with_exclude(env, capsys):
    cli.main(["convert", "--all", "--yes", "--exclude", "gym"])
    assert list(env.sp.names.values()) == ["Road Trip"]
    capsys.readouterr()
    assert cli.main(["convert", "--all", "--yes", "--exclude", "Nope"]) != 0
    captured = capsys.readouterr()
    assert "doesn't match" in captured.err + captured.out
    assert cli.main(["convert", "Gym", "--exclude", "Road"]) != 0



class ThinkingOnlyAnthropic:
    """Answers with nothing but a thinking block, as a model that ran out of room does."""

    def __init__(self, stop_reason):
        self.messages = self
        self.stop_reason = stop_reason
        self.max_tokens = None

    def create(self, model, max_tokens, system, messages, **extra):
        self.max_tokens = max_tokens
        self.extra = extra
        return SimpleNamespace(content=[SimpleNamespace(type="thinking", thinking="")],
                               stop_reason=self.stop_reason,
                               usage=SimpleNamespace(input_tokens=10, output_tokens=max_tokens))


def test_ai_leaves_room_for_thinking_and_explains_empty_replies():
    from ytm2spotify.ai import AIError
    fake = ThinkingOnlyAnthropic("max_tokens")
    helper = AIHelper(client=fake)
    with pytest.raises(AIError, match="ran out of room"):
        helper.judge({"title": "x"}, [{"name": "y"}])
    assert fake.max_tokens >= 4000
    assert fake.extra["output_config"] == {"effort": "low"}
    with pytest.raises(AIError, match="declined"):
        AIHelper(client=ThinkingOnlyAnthropic("refusal")).judge({"title": "x"}, [{"name": "y"}])


def test_ai_failure_reason_shows_in_note():
    fake = ThinkingOnlyAnthropic("max_tokens")
    yt = YTTrack("m1", "Beautiful One - Medley With Lyrics", ["Some Channel"], "", 300,
                 "MUSIC_VIDEO_TYPE_UGC")
    sp = StrictSpotify()
    result = Matcher(sp, AIHelper(client=fake)).match(yt, rules_clean(yt))
    assert result.status == "unmatched"
    assert "ran out of room" in result.note


def test_accept_best_guess_adds_and_reports_guesses(env, capsys):
    env.yt.data["PLgym0000000000"][1].append(
        YTTrack("y8", "Ghost Act - Wonderwall (Cover)", ["Ghost Act"], "", 240, "MUSIC_VIDEO_TYPE_UGC"))
    cli.main(["convert", "Gym"])
    assert "spotify:track:wonderwall" not in env.sp.playlists["sp1"]     # a miss
    cli.main(["convert", "Gym", "--accept-best-guess", "--fresh"])
    assert env.sp.playlists["sp1"][-1] == "spotify:track:wonderwall"     # in its place
    capsys.readouterr()
    cli.main(["report", "Gym"])
    out = capsys.readouterr().out
    assert "GUESS" in out and "MISS" not in out


def test_rematch_all_rematches_and_rebuilds(env, capsys):
    cli.main(["convert", "Road Trip"])
    first = list(env.sp.playlists["sp1"])
    capsys.readouterr()
    cli.main(["convert", "Road Trip", "--rematch-all"])
    out = capsys.readouterr().out
    assert "Re-matching every song" in out
    assert "answered from the cache" in out          # same searches aren't repeated
    assert list(env.sp.playlists) == ["sp1"]          # same playlist, rebuilt
    assert env.sp.playlists["sp1"] == first
    assert "Rebuilding" in out


def test_review_adds_approved_guess_in_place(env, monkeypatch, capsys):
    env.yt.data["PLgym0000000000"][1].insert(
        1, YTTrack("y8", "Ghost Act - Wonderwall (Cover)", ["Ghost Act"], "", 240, "MUSIC_VIDEO_TYPE_UGC"))
    cli.main(["convert", "Gym"])
    assert "spotify:track:wonderwall" not in env.sp.playlists["sp1"]
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    assert cli.main(["review"]) == 0
    assert env.sp.playlists["sp1"][1] == "spotify:track:wonderwall"     # original position
    assert "Updated" in capsys.readouterr().out
    cli.main(["review"])
    assert "No best guesses" in capsys.readouterr().out


def test_review_no_is_remembered(env, monkeypatch, capsys):
    env.yt.data["PLgym0000000000"][1].append(
        YTTrack("y8", "Ghost Act - Wonderwall (Cover)", ["Ghost Act"], "", 240, "MUSIC_VIDEO_TYPE_UGC"))
    cli.main(["convert", "Gym"])
    monkeypatch.setattr("builtins.input", lambda prompt="": "n")
    cli.main(["review"])
    assert "spotify:track:wonderwall" not in env.sp.playlists["sp1"]
    cli.main(["convert", "Gym", "--accept-best-guess", "--fresh"])
    assert "spotify:track:wonderwall" not in env.sp.playlists["sp1"]
    capsys.readouterr()
    cli.main(["review"])
    assert "No best guesses" in capsys.readouterr().out



def test_medley_only_added_after_review(env, monkeypatch, capsys):
    env.yt.data["PLroad000000000"][1].insert(
        1, YTTrack("md", "Yellow & Mr. Brightside Medley (Live Session)", ["Fan Channel"], "", 520,
                   "MUSIC_VIDEO_TYPE_UGC"))
    cli.main(["convert", "Road Trip", "--accept-best-guess"])
    assert "spotify:track:mrb" not in env.sp.playlists["sp1"]      # not added automatically
    capsys.readouterr()
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    cli.main(["review"])
    out = capsys.readouterr().out
    assert "Coldplay - Yellow" in out and "The Killers - Mr. Brightside" in out
    assert env.sp.playlists["sp1"][:3] == ["spotify:track:yellow", "spotify:track:mrb",
                                           "spotify:track:wonderwall"]
    cli.main(["report", "Road Trip"])
    assert "SPLIT" in capsys.readouterr().out


def test_medley_with_a_missing_part_offers_the_found_ones():
    from ytm2spotify.ai import CleanTitle
    yt = YTTrack("md", "Medley", ["Fan"], "", 500, "MUSIC_VIDEO_TYPE_UGC")
    clean = CleanTitle(artist="Coldplay", title="Medley", parts=[
        CleanTitle(artist="Coldplay", title="Yellow"),
        CleanTitle(artist="Nobody", title="Song Nobody Has Ever Heard")])
    result = Matcher(FakeSpotify(), None).match(yt, clean)
    assert result.status == "unmatched" and result.method == "split"
    assert result.uris == ["spotify:track:yellow"]
    assert "not found" in result.note



# Spotify pacing, typos and versions -------------------------------------------

def test_spotify_keeps_an_even_pace(tmp_path):
    token = tmp_path / "t.json"
    token.write_text(json.dumps({"access_token": "a", "refresh_token": "r",
                                 "expires_at": time.time() + 999}))
    now = [100.0]
    waits = []

    def sleep(sec):
        waits.append(round(sec, 2))
        now[0] += sec

    item = {"uri": "spotify:track:x", "name": "X", "artists": [{"name": "A"}], "duration_ms": 1000}
    session = FakeSession([FakeResponse(200, {"tracks": {"items": [item]}})] * 3)
    client = SpotifyClient("cid", token, session=session, sleep=sleep,
                           pause_between=1.0, clock=lambda: now[0])
    for _ in range(3):
        client.search_tracks("x")
        now[0] += 0.25                       # work done between requests
    assert waits == [0.75, 0.75]


def test_search_cache_reuses_results(env):
    store = cli.open_store()
    search = cli.CachedSearch(env.sp, store)
    first = search.search_tracks("Yellow Coldplay")
    again = search.search_tracks("Yellow Coldplay")
    assert first == again and search.searches == 1 and search.reused == 1


def test_misspelt_artist_found_by_title():
    class TypoSpotify:
        def search_tracks(self, query, limit=10):
            if 'artist:"Benny Godman"' in query or "Godman" in query:
                return []
            return [SpotifyTrack("spotify:track:sing", "Sing, Sing, Sing", ["Benny Goodman"], "", 517)]
    yt = YTTrack("b1", "Sing Sing Sing", ["Benny Godman"], "Jazz", 303, OFFICIAL_AUDIO)
    result = Matcher(TypoSpotify(), None).match(yt, rules_clean(yt))
    assert result.status == "matched" and result.spotify_uri == "spotify:track:sing"


class VersionSpotify:
    def search_tracks(self, query, limit=10):
        return [SpotifyTrack("spotify:track:zombie", "Zombie", ["The Cranberries"], "No Need to Argue", 306),
                SpotifyTrack("spotify:track:other", "Zombie Nation", ["Kernkraft 400"], "", 220)]


def test_live_version_missing_falls_back_to_original():
    from ytm2spotify.ai import CleanTitle
    yt = YTTrack("z1", "The Cranberries - Zombie 1999 Live Video", ["Fan"], "", 324, "MUSIC_VIDEO_TYPE_UGC")
    clean = CleanTitle(artist="The Cranberries", title="Zombie", version="live")
    result = Matcher(VersionSpotify(), None).match(yt, clean)
    assert result.status == "matched" and result.method == "version"
    assert result.spotify_uri == "spotify:track:zombie"
    strict = Matcher(VersionSpotify(), None, prefer_original=False).match(yt, clean)
    assert strict.status == "unmatched"


def test_cover_does_not_fall_back_to_original():
    from ytm2spotify.ai import CleanTitle
    yt = YTTrack("z2", "Zombie - drum cover by Sina", ["sina-drums"], "", 324, "MUSIC_VIDEO_TYPE_UGC")
    clean = CleanTitle(artist="The Cranberries", title="Zombie", version="cover")
    assert Matcher(VersionSpotify(), None).match(yt, clean).status == "unmatched"
    clean2 = CleanTitle(artist="The Cranberries", title="Zombie", version="live")
    assert Matcher(VersionSpotify(), None).match(yt, clean2).status == "unmatched"   # title says cover
