"""Command-line interface for ytm2spotify."""
from __future__ import annotations

import argparse
import csv
import sys
import time
from pathlib import Path

from . import __version__, config, helptext
from .store import Store
from .youtube import (EPISODES_FOR_LATER, LIKED_MUSIC, YTPlaylist, is_video_playlist,
                      parse_playlist_ref)

EXIT_OK, EXIT_ERROR, EXIT_USAGE, EXIT_RATE_LIMITED, EXIT_INTERRUPTED = 0, 1, 2, 3, 130


class UserError(Exception):
    """A problem the user can fix; printed without a traceback."""


# Small helpers -----------------------------------------------------------

def say(msg: str = "") -> None:
    print(msg, flush=True)


def ask(prompt: str, default: str | None = None) -> str:
    suffix = f" [{default}]" if default else ""
    try:
        answer = input(f"{prompt}{suffix}: ").strip()
    except EOFError:
        answer = ""
    return answer or (default or "")


def yes_no(prompt: str, default: bool = True) -> bool:
    answer = ask(f"{prompt} ({'Y/n' if default else 'y/N'})").lower()
    return default if not answer else answer.startswith("y")


def parse_selection(text: str, count: int) -> list[int]:
    """'all', '1,3,5-8' -> zero-based indices. Raises ValueError on nonsense."""
    text = text.strip().lower()
    if text in ("all", "a", "*"):
        return list(range(count))
    if text in ("", "none", "n", "q", "quit"):
        return []
    chosen: list[int] = []
    for part in text.replace(" ", "").split(","):
        if not part:
            continue
        if "-" in part:
            lo, hi = part.split("-", 1)
            rng = range(int(lo), int(hi) + 1)
        else:
            rng = range(int(part), int(part) + 1)
        for n in rng:
            if not 1 <= n <= count:
                raise ValueError(f"{n} isn't in the list (1-{count})")
            if n - 1 not in chosen:
                chosen.append(n - 1)
    return chosen


def display_name(artist: str, title: str) -> str:
    """'Artist - Title', without repeating the artist if the title already has it."""
    if not artist or artist.lower() in (title or "").lower() or " - " in (title or ""):
        return title
    return f"{artist} - {title}"


def spotify_label(m) -> str:
    """What a match points at on Spotify. A split medley already lists every song."""
    if m.method == "split":
        return m.sp_name or ""
    return f"{m.sp_artist} - {m.sp_name}"


def fmt_ago(ts: float | None) -> str:
    if not ts:
        return "never"
    return time.strftime("%d %b %Y %H:%M", time.localtime(ts))


# Building the pieces -------------------------------------------------------

def open_store() -> Store:
    return Store(config.db_path())


def get_spotify(cfg: dict, required: bool = True):
    from .spotify import SpotifyClient

    client_id = cfg.get("spotify_client_id")
    if not client_id:
        if required:
            raise UserError("Spotify isn't set up yet. Run: ytm2spotify setup spotify")
        return None
    client = SpotifyClient(client_id, config.spotify_token_path())
    if required and not client.is_logged_in():
        raise UserError("Not logged in to Spotify. Run: ytm2spotify setup spotify")
    return client


def get_youtube(cfg: dict):
    from .youtube import YouTubeMusic

    try:
        return YouTubeMusic(config.ytm_auth_path(), cfg)
    except FileNotFoundError as exc:
        raise UserError(str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise UserError(
            f"Couldn't connect to YouTube Music ({exc}). "
            "Your login may have expired: run ytm2spotify setup youtube"
        ) from exc


def get_ai(cfg: dict, args) -> object | None:
    if getattr(args, "no_ai", False):
        return None
    key = config.get_anthropic_key(cfg)
    if not key:
        return None
    from .ai import AIHelper

    return AIHelper(
        api_key=key,
        model=getattr(args, "model", None) or cfg.get("model") or config.DEFAULT_MODEL,
        escalation_model=config.ESCALATION_MODEL if getattr(args, "escalate", False) else None,
    )


def youtube_library(yt) -> list[YTPlaylist]:
    try:
        return yt.playlists()
    except Exception as exc:  # noqa: BLE001
        raise UserError(
            f"Couldn't read your YouTube Music library ({exc}). "
            "If this keeps happening, re-run: ytm2spotify setup youtube"
        ) from exc


def resolve_playlist(ref: str, library: list[YTPlaylist]) -> YTPlaylist:
    pid = parse_playlist_ref(ref)
    if pid:
        for p in library:
            if p.id == pid:
                return p
        return YTPlaylist(id=pid, title=pid)          # not in library: fetch by ID
    wanted = ref.strip().lower()
    exact = [p for p in library if p.title.lower() == wanted]
    if len(exact) == 1:
        return exact[0]
    partial = exact or [p for p in library if wanted in p.title.lower()]
    if len(partial) == 1:
        return partial[0]
    if not partial:
        raise UserError(
            f'No playlist called "{ref}" in your YouTube Music library. '
            "Run ytm2spotify list to see the names, or use the playlist's link."
        )
    names = "\n".join(f"  - {p.title}" for p in partial[:15])
    raise UserError(f'"{ref}" matches more than one playlist:\n{names}\nBe more specific.')


class CachedSearch:
    """Remembers Spotify search results for a month, so re-runs, retries and
    songs that appear in several playlists don't search again."""

    MAX_AGE = 30 * 24 * 3600

    def __init__(self, spotify, store: Store):
        self.spotify, self.store = spotify, store
        self.searches = self.reused = 0

    def search_tracks(self, query: str, limit: int = 10):
        from dataclasses import asdict

        from .spotify import SpotifyTrack

        cached = self.store.get_search(query, self.MAX_AGE)
        if cached is not None:
            self.reused += 1
            return [SpotifyTrack(**t) for t in cached]
        self.searches += 1
        tracks = self.spotify.search_tracks(query, limit)
        self.store.save_search(query, [asdict(t) for t in tracks])
        return tracks


def fmt_duration(seconds: float) -> str:
    minutes = round(seconds / 60)
    if minutes < 1:
        return "under a minute"
    if minutes < 90:
        return f"about {minutes} min"
    return f"about {minutes / 60:.1f} hours"


def playlist_kinds(yt, library: list[YTPlaylist]) -> dict[str, str]:
    """Look inside each playlist: "video" if it's mostly ordinary YouTube
    videos, "unreadable" if YouTube won't return it, otherwise "music"."""
    todo = [p for p in library if not p.special]
    if todo:
        say(f"Checking what's in {len(todo)} playlists...")
    kinds: dict[str, str] = {}
    for p in todo:
        try:
            _, tracks = yt.playlist(p.id)
        except Exception:  # noqa: BLE001 - reported, and skipped later
            kinds[p.id] = "unreadable"
            continue
        kinds[p.id] = "video" if is_video_playlist(tracks) else "music"
    return kinds


def excluded_ids(refs: list[str], library: list[YTPlaylist]) -> set[str]:
    """Playlists named by --exclude: exact names first, else partial matches."""
    ids: set[str] = set()
    for ref in refs:
        pid = parse_playlist_ref(ref)
        wanted = ref.strip().lower()
        hits = ([p for p in library if p.id == pid] if pid else
                [p for p in library if p.title.lower() == wanted]
                or [p for p in library if wanted in p.title.lower()])
        if not hits:
            raise UserError(f'--exclude "{ref}" doesn\'t match any playlist. '
                            "Run ytm2spotify list to see the names.")
        ids |= {p.id for p in hits}
    return ids


# Commands ----------------------------------------------------------------

def cmd_setup(args) -> int:
    part = args.part
    if part in (None, "spotify"):
        setup_spotify()
    if part in (None, "youtube"):
        setup_youtube()
    if part in (None, "ai"):
        setup_ai()
    say("\nSetup done. Check it with: ytm2spotify status")
    return EXIT_OK


def setup_spotify() -> None:
    from .spotify import REDIRECT_URI, NotLoggedIn, SpotifyClient, SpotifyError

    cfg = config.load()
    say("\n== Spotify ==")
    say("You need the Client ID of your own Spotify app. If you haven't made one:")
    say("  1. Go to https://developer.spotify.com/dashboard and click Create app")
    say(f"  2. Redirect URI: {REDIRECT_URI}")
    say("  3. Tick Web API, save, then copy the Client ID from Settings")
    say("(Full instructions: ytm2spotify help setup)\n")
    client_id = ask("Spotify Client ID", cfg.get("spotify_client_id"))
    if not client_id:
        raise UserError("No Client ID given - Spotify setup skipped.")
    cfg["spotify_client_id"] = client_id.strip()
    config.save(cfg)
    client = SpotifyClient(cfg["spotify_client_id"], config.spotify_token_path())
    try:
        client.login()
        me = client.me()
    except (NotLoggedIn, SpotifyError) as exc:
        raise UserError(str(exc)) from exc
    except OSError as exc:
        raise UserError(
            f"Couldn't start the login helper on port 8888 ({exc}). "
            "Close whatever is using that port and try again."
        ) from exc
    say(f"Logged in to Spotify as {me.get('display_name') or me.get('id')}.")


def _read_clipboard() -> str:
    """Return the clipboard text, or "" if it can't be read on this system."""
    import shutil
    import subprocess

    commands = [
        ["pbpaste"],                                      # macOS
        ["wl-paste", "--no-newline"],                     # Linux (Wayland)
        ["xclip", "-selection", "clipboard", "-o"],       # Linux (X11)
        ["xsel", "--clipboard", "--output"],
        ["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"],  # Windows
    ]
    for cmd in commands:
        if shutil.which(cmd[0]):
            try:
                out = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
            except (OSError, subprocess.SubprocessError):
                continue
            if out.returncode == 0 and out.stdout.strip():
                return out.stdout
    return ""


def _read_headers() -> str:
    """Get the browser request headers from the clipboard, a file or piped input.

    The headers include a very long cookie line, so they can't be pasted at a
    prompt: the macOS Terminal only accepts about 1,024 characters per line.
    """
    if not sys.stdin.isatty():
        return sys.stdin.read()
    say("Copy the request headers, then come back here.")
    say("Press Enter to read them from your clipboard, or type the path of a")
    answer = ask("text file you've saved them in")
    if answer:
        # Dragging a file into Terminal quotes the path or escapes its spaces
        raw = answer.strip().strip("'\"").replace("\\ ", " ")
        path = Path(raw).expanduser()
        try:
            return path.read_text()
        except OSError as exc:
            raise UserError(
                f"Couldn't read {path} ({exc.strerror or exc}). "
                "Check the path and run: ytm2spotify setup youtube"
            ) from exc
    text = _read_clipboard()
    if not text:
        raise UserError(
            "Your clipboard is empty, or couldn't be read. Copy the request headers, "
            "or save them in a text file, then run: ytm2spotify setup youtube"
        )
    return text


def setup_youtube() -> None:
    import ytmusicapi

    cfg = config.load()
    say("\n== YouTube Music ==")
    say("Method 1 (recommended): copy request headers from your browser.")
    say("Method 2 (advanced): Google Cloud OAuth client ID and secret.")
    say("(Step-by-step instructions: ytm2spotify help setup)\n")
    method = ask("Method", "1")
    path = config.ytm_auth_path()
    if method.strip() == "2":
        client_id = ask("OAuth client ID", cfg.get("ytm_client_id"))
        client_secret = ask("OAuth client secret", cfg.get("ytm_client_secret"))
        if not client_id or not client_secret:
            raise UserError("Both the client ID and secret are needed.")
        ytmusicapi.setup_oauth(client_id, client_secret, filepath=str(path), open_browser=True)
        cfg.update(ytm_auth_type="oauth", ytm_client_id=client_id,
                   ytm_client_secret=client_secret)
    else:
        say("\n1. Open https://music.youtube.com in your browser (logged in)")
        say("2. Developer Tools (Cmd+Option+I) > Network tab, filter: browse")
        say("3. Click Library, select a POST 'browse' request, copy its Request Headers\n")
        from .youtube import parse_headers

        parsed = parse_headers(_read_headers())
        if "cookie" not in parsed:
            raise UserError(
                "Those headers don't include a cookie, so they won't log you in. "
                "Make sure you copied the Request Headers of a 'browse' request, "
                "then run: ytm2spotify setup youtube"
            )
        try:
            ytmusicapi.setup(filepath=str(path),
                             headers_raw="\n".join(f"{k}: {v}" for k, v in parsed.items()))
        except Exception as exc:  # noqa: BLE001
            raise UserError(f"Couldn't use those headers: {exc}") from exc
        cfg["ytm_auth_type"] = "browser"
    try:
        path.chmod(0o600)
    except OSError:
        pass
    config.save(cfg)
    yt = get_youtube(cfg)
    playlists = youtube_library(yt)
    say(f"Connected to YouTube Music - found {len(playlists)} playlists.")


def setup_ai() -> None:
    say("\n== AI matching (optional) ==")
    existing = config.get_anthropic_key()
    if existing:
        say("An Anthropic API key is already available.")
        if not yes_no("Replace it?", default=False):
            return
    say("Paste an Anthropic API key (from https://console.anthropic.com > API keys),")
    say("or just press Enter to skip and use rules-only matching.")
    key = ask("API key")
    if not key:
        say("Skipped. You can add one later with: ytm2spotify setup ai")
        return
    where = config.store_anthropic_key(key.strip())
    say(f"Saved to {where}.")
    try:
        from .ai import AIHelper

        AIHelper(api_key=key.strip())._ask(config.DEFAULT_MODEL, "Reply with OK.", "Test", 5)
        say("Key checked - AI is ready.")
    except Exception as exc:  # noqa: BLE001
        say(f"Saved, but a test call failed ({exc.__class__.__name__}: {exc}).")


def cmd_status(args) -> int:
    cfg = config.load()
    say(f"ytm2spotify {__version__}")
    say(f"Settings folder: {config.home()}\n")
    sp = "logged in" if config.spotify_token_path().exists() else (
        "Client ID saved, not logged in" if cfg.get("spotify_client_id") else "not set up")
    yt = "set up" if config.ytm_auth_path().exists() else "not set up"
    if yt == "set up":
        yt += f" ({cfg.get('ytm_auth_type', 'browser')} login)"
    ai = "API key found" if config.get_anthropic_key(cfg) else "no key (rules-only matching)"
    say(f"  Spotify:        {sp}")
    say(f"  YouTube Music:  {yt}")
    say(f"  AI matching:    {ai}; model {cfg.get('model') or config.DEFAULT_MODEL}")
    store = open_store()
    counts = store.match_counts()
    conversions = store.all_conversions()
    say(f"\n  Songs in cache: {sum(counts.values())} "
        f"({counts.get('matched', 0)} matched, {counts.get('unmatched', 0)} unmatched, "
        f"{counts.get('skipped', 0)} skipped)")
    say(f"  Playlists converted: {len(conversions)}")
    for c in conversions:
        where = "Spotify Liked Songs" if c.target == "library" else "playlist"
        say(f"    - {c.yt_title}  -> {where}, last run {fmt_ago(c.last_run_at)}")
    if sp == "not set up" or yt == "not set up":
        say("\nNext step: ytm2spotify setup")
    return EXIT_OK


def cmd_list(args) -> int:
    cfg = config.load()
    yt = get_youtube(cfg)
    library = youtube_library(yt)
    store = open_store()
    if not library:
        say("No playlists found in your YouTube Music library.")
        return EXIT_OK
    kinds = playlist_kinds(yt, library)
    width = len(str(len(library)))
    say(f"\n{'#':>{width}}  {'Songs':>5}  Done  Playlist")
    for n, p in enumerate(library, 1):
        done = "yes " if store.get_conversion(p.id) else "    "
        count = "" if p.count is None else str(p.count)
        note = ""
        if p.id == LIKED_MUSIC:
            note = "  (needs --include-liked with --all)"
        elif p.id == EPISODES_FOR_LATER:
            note = "  (podcasts - never converted)"
        elif kinds.get(p.id) == "video":
            note = "  (videos, not music - left out of --all)"
        elif kinds.get(p.id) == "unreadable":
            note = "  (YouTube won't return this playlist)"
        say(f"{n:>{width}}  {count:>5}  {done}  {p.title}{note}")
    say("\nConvert one:  ytm2spotify convert \"<name>\"    All:  ytm2spotify convert --all")
    return EXIT_OK


def pick_playlists(candidates: list[YTPlaylist]) -> list[YTPlaylist]:
    width = len(str(len(candidates)))
    for n, p in enumerate(candidates, 1):
        count = "" if p.count is None else f"{p.count} songs"
        say(f"  {n:>{width}}. {p.title}  {count}")
    say("\nWhich ones? e.g. all, 1,3,5-8, or none")
    while True:
        answer = ask("Convert", "all")
        try:
            chosen = parse_selection(answer, len(candidates))
            return [candidates[i] for i in chosen]
        except ValueError as exc:
            say(f"  Sorry, {exc}. Try again.")


def cmd_convert(args) -> int:
    from .matcher import Matcher
    from .spotify import RateLimited, SpotifyError

    if not args.playlist and not args.all:
        raise UserError(
            "Say which playlist to convert, or use --all.\n"
            "  ytm2spotify convert \"Playlist name\"\n"
            "  ytm2spotify convert --all\n"
            "See: ytm2spotify help convert"
        )
    if args.playlist and args.all:
        raise UserError("Give a playlist or --all, not both.")
    if args.playlist and (args.exclude or args.include_videos):
        raise UserError("--exclude and --include-videos only apply with --all.")
    if args.liked_to_library and not (args.include_liked or (args.playlist or "")):
        raise UserError("--liked-to-library only applies to Liked Music (use --include-liked).")

    cfg = config.load()
    spotify = get_spotify(cfg)
    yt = get_youtube(cfg)
    ai = get_ai(cfg, args)
    store = open_store()
    library = youtube_library(yt)

    if args.playlist:
        selected = [resolve_playlist(args.playlist, library)]
    else:
        skip = excluded_ids(args.exclude or [], library)
        candidates = [p for p in library if p.id != EPISODES_FOR_LATER and p.id not in skip
                      and (args.include_liked or p.id != LIKED_MUSIC)]
        kinds = playlist_kinds(yt, candidates)
        unreadable = [p for p in candidates if kinds.get(p.id) == "unreadable"]
        videos = [p for p in candidates if kinds.get(p.id) == "video"]
        if unreadable:
            say(f"Leaving out {len(unreadable)} playlist(s) YouTube won't return: "
                + ", ".join(p.title for p in unreadable))
        if videos and not args.include_videos:
            say(f"Leaving out {len(videos)} playlist(s) of videos rather than music: "
                + ", ".join(p.title for p in videos)
                + ". Add --include-videos to include them.")
        candidates = [p for p in candidates if p not in unreadable
                      and (args.include_videos or p not in videos)]
        if not candidates:
            say("No playlists to convert.")
            return EXIT_OK
        if args.yes:
            selected = candidates
        else:
            say(f"Found {len(candidates)} playlists in your YouTube Music library:\n")
            selected = pick_playlists(candidates)
        if not selected:
            say("Nothing selected.")
            return EXIT_OK

    if ai is None:
        reason = "--no-ai" if args.no_ai else "no API key (see: ytm2spotify setup ai)"
        say(f"AI matching is off: {reason}. Using rules only.")
    else:
        extra = f", second opinions from {ai.escalation_model}" if ai.escalation_model else ""
        say(f"AI matching with {ai.model}{extra}.")
    if args.dry_run:
        say("Dry run: matching only, nothing will be changed on Spotify.")

    # A fresh copy is a good moment to have another go at earlier misses
    # Re-matching everything means the Spotify copy must be rebuilt too, or
    # songs whose match changed would be left in it.
    fresh = args.fresh or args.rematch_all
    retry = args.retry_unmatched or fresh
    rematched: set[str] = set()      # songs re-matched this run (they can be in several playlists)
    if args.rematch_all:
        say("Re-matching every song, ignoring earlier matches. This uses more Spotify "
            "searches and AI calls than usual.")
    pace = args.pace if args.pace is not None else float(cfg.get("spotify_pace", 1.0))
    spotify.pause_between = max(0.0, pace)
    search = CachedSearch(spotify, store)
    matcher = Matcher(search, ai, escalate=args.escalate,
                      prefer_original=not args.strict_versions)
    say(f"Spotify pace: one request every {pace:g}s (change with --pace). "
        "Big libraries are best converted a few playlists at a time.")
    owned_ids: set[str] | None = None
    totals = {"playlists": 0, "songs": 0, "matched": 0, "unmatched": 0, "skipped": 0,
              "added": 0}
    started = time.time()

    try:
        for n, pl in enumerate(selected, 1):
            say(f"\n[{n}/{len(selected)}] {pl.title}")
            try:
                info, tracks = yt.playlist(pl.id)
            except Exception as exc:  # noqa: BLE001
                say(f"  Couldn't read this playlist from YouTube Music ({exc}). Skipping.")
                continue
            title = pl.title if pl.title != pl.id else info.title
            if not tracks:
                say("  Empty playlist - skipped.")
                continue
            store.record_playlist_tracks(pl.id, [t.video_id for t in tracks])

            # Match anything we haven't seen before
            todo = []
            for t in tracks:
                cached = store.get_match(t.video_id)
                # Songs you turned down in review are only retried when asked explicitly
                declined = (cached is not None and cached.method == "reviewed"
                            and not args.retry_unmatched)
                if (cached is None or (retry and cached.status == "unmatched" and not declined)
                        or (args.rematch_all and t.video_id not in rematched)
                        or (args.accept_best_guess and cached.status == "unmatched"
                            and not cached.spotify_uri and cached.method != "reviewed")):
                    todo.append(t)
            # A song can appear twice in one playlist; only match it once
            todo = list({t.video_id: t for t in todo}.values())
            reused = len({t.video_id for t in tracks}) - len(todo)
            say(f"  {len(tracks)} songs" + (f" ({reused} already matched earlier)" if reused else ""))

            if todo:
                cleaned = matcher.clean_all(todo)
                match_started = time.time()
                for i, t in enumerate(todo, 1):
                    result = matcher.match(t, cleaned[t.video_id])
                    store.save_match(result)
                    if args.verbose or result.status != "matched":
                        mark = {"matched": "ok", "unmatched": "??", "skipped": "--"}[result.status]
                        target = (spotify_label(result)
                                  if result.status == "matched" else (result.note or ""))
                        say(f"  [{i}/{len(todo)}] {mark} {display_name(t.artist, t.title)}  ->  {target}")
                    elif i % 10 == 0 or i == len(todo):
                        left = (time.time() - match_started) / i * (len(todo) - i)
                        eta = f" - {fmt_duration(left)} left" if i < len(todo) else ""
                        say(f"  matched {i}/{len(todo)}{eta}...")
                rematched.update(t.video_id for t in todo)

            # Tally
            matches = [store.get_match(t.video_id) for t in tracks]
            uris: list[str] = []
            guessed = 0
            for m in matches:
                # Medleys split into separate songs are only added after `review`
                use = m and m.spotify_uri and (
                    m.status == "matched"
                    or (args.accept_best_guess and m.status == "unmatched"
                        and m.method != "split"))
                if use:
                    new = [u for u in m.uris if u not in uris]
                    uris.extend(new)
                    guessed += bool(new) and m.status == "unmatched"
            stats = {s: sum(1 for m in matches if m and m.status == s)
                     for s in ("matched", "unmatched", "skipped")}
            totals["playlists"] += 1
            totals["songs"] += len(tracks)
            for k, v in stats.items():
                totals[k] += v
            say(f"  Result: {stats['matched']} matched, {stats['unmatched']} need attention, "
                f"{stats['skipped']} skipped"
                + (f" ({guessed} best guesses will be added)" if guessed else ""))
            tried = {t.video_id for t in todo}
            stale = sum(1 for vid in {t.video_id for t in tracks} - tried
                        if (m := store.get_match(vid)) and m.status == "unmatched")
            if stale and not retry:
                say(f"  {stale} of those didn't match on an earlier run and weren't retried. "
                    "Add --retry-unmatched to try them again.")

            if args.dry_run or not uris:
                continue

            # Write to Spotify
            to_library = pl.id == LIKED_MUSIC and args.liked_to_library
            existing = store.get_conversion(pl.id)
            if existing and existing.target == "playlist" and not to_library:
                if owned_ids is None:
                    owned_ids = spotify.my_playlist_ids()
                if existing.spotify_id not in owned_ids:
                    say("  The Spotify copy has been deleted - creating a new one.")
                    existing = None
            if existing and (existing.target == "library") != to_library:
                existing = None

            replace = False
            if existing and fresh and existing.target == "playlist":
                # Rebuild the playlist we made last time, in the original order,
                # rather than leaving a duplicate behind.
                target_id, new_uris, replace = existing.spotify_id, uris, True
                store.clear_added(pl.id)
                say(f"  Rebuilding the existing Spotify copy with {len(uris)} songs "
                    "in the original order...")
            elif existing and not fresh:
                already = store.added_uris(pl.id)
                new_uris = [u for u in uris if u not in already]
                if not new_uris:
                    say("  Spotify copy already up to date.")
                    store.touch_conversion(pl.id)
                    continue
                target_id = existing.spotify_id
                say(f"  Adding {len(new_uris)} new songs to the existing Spotify copy...")
            else:
                new_uris = uris
                if to_library:
                    target_id = "library"
                    store.save_conversion(pl.id, title, target_id, "library")
                    say(f"  Saving {len(uris)} songs to your Spotify Liked Songs...")
                else:
                    name = f"{args.prefix}{title}"
                    target_id = spotify.create_playlist(
                        name, "Copied from YouTube Music by ytm2spotify", public=args.public)
                    store.save_conversion(pl.id, title, target_id, "playlist")
                    store.clear_added(pl.id)          # nothing is in the new playlist yet
                    say(f"  Created Spotify playlist \"{name}\" - adding {len(uris)} songs...")

            def record(batch, _pid=pl.id):
                store.mark_added(_pid, batch)

            if target_id == "library":
                spotify.save_to_library(new_uris, on_batch=record)
            elif replace:
                spotify.replace_playlist(target_id, new_uris, on_batch=record)
            else:
                spotify.add_to_playlist(target_id, new_uris, on_batch=record)
            store.touch_conversion(pl.id)
            totals["added"] += len(new_uris)
            say("  Done.")

    except RateLimited as exc:
        mins = max(1, round(exc.retry_after / 60))
        say(f"\nSpotify has asked us to pause for about {mins} minute(s).")
        say("Everything so far is saved. Run the same command again after that and "
            "it will carry on where it stopped.")
        return EXIT_RATE_LIMITED
    except SpotifyError as exc:
        hint = ""
        if exc.status == 403:
            hint = ("\nSpotify refused the request. Check you have Premium and that your "
                    "account is allowed to use your app (Dashboard > your app > User Management).")
        raise UserError(f"{exc}{hint}") from exc
    finally:
        if totals["playlists"]:
            elapsed = round(time.time() - started)
            say(f"\nSummary: {totals['playlists']} playlist(s), {totals['songs']} songs - "
                f"{totals['matched']} matched, {totals['unmatched']} need attention, "
                f"{totals['skipped']} skipped. {totals['added']} added to Spotify. "
                f"({elapsed}s)")
            say(f"Spotify: {search.searches} searches ({search.reused} answered from the cache).")
            if ai is not None and ai.calls:
                say(f"AI: {ai.calls} calls, {ai.input_tokens + ai.output_tokens:,} tokens.")
            if totals["unmatched"]:
                say("See what needs attention: ytm2spotify report")

    return EXIT_OK


def cmd_report(args) -> int:
    store = open_store()
    if args.playlist:
        conv = [c for c in store.all_conversions()
                if c.yt_playlist_id == (parse_playlist_ref(args.playlist) or "")
                or args.playlist.lower() in c.yt_title.lower()]
        if not conv:
            # Might be a dry run that was never written to Spotify
            pid = parse_playlist_ref(args.playlist)
            if pid and store.playlist_matches(pid):
                conv_ids = [(pid, pid)]
            else:
                raise UserError(f'No converted playlist matching "{args.playlist}". '
                                "See: ytm2spotify status")
        else:
            conv_ids = [(c.yt_playlist_id, c.yt_title) for c in conv]
    else:
        conv_ids = [(c.yt_playlist_id, c.yt_title) for c in store.all_conversions()]
        if not conv_ids:
            say("Nothing converted yet. Try: ytm2spotify convert --all")
            return EXIT_OK

    rows = []
    for pid, title in conv_ids:
        matches = store.playlist_matches(pid)
        # Songs added as guesses: in the Spotify copy, but not because something matched
        added = store.added_uris(pid) - {u for m in matches if m.status == "matched" for u in m.uris}
        shown = [m for m in matches if args.all_tracks or m.status != "matched"
                 or (m.method or "").startswith("ai") or m.method in ("split", "version")]
        if not shown:
            continue
        say(f"\n{title}")
        for m in shown:
            if m.status == "matched" and m.method == "split":
                tag, detail = "SPLIT", m.note or ""
            elif m.status == "matched" and m.method == "version":
                tag, detail = "VERSION", m.note or ""
            elif m.status == "matched":
                conf = f"{round((m.confidence or 0) * 100)}%"
                tag = f"OK  ({m.method}, {conf})"
                detail = f"{m.sp_artist} - {m.sp_name}"
            elif m.status == "skipped":
                tag, detail = "SKIP", m.note or ""
            elif m.uris and set(m.uris) <= added:
                tag = "GUESS"
                detail = f"added as a best guess: {spotify_label(m)} ({m.note or ''})"
            else:
                tag, detail = "MISS", m.note or ""
            say(f"  {tag:<20} {display_name(m.yt_artist, m.yt_title)}")
            if detail:
                say(f"  {'':<20}   -> {detail}")
            status = "guessed" if tag == "GUESS" else m.status
            rows.append([title, status, m.method or "", m.confidence or "",
                         m.yt_artist, m.yt_title, m.sp_artist or "", m.sp_name or "",
                         m.spotify_uri or "", m.note or "",
                         f"https://music.youtube.com/watch?v={m.video_id}"
                         if not m.video_id.startswith("noid:") else ""])
    if not rows:
        say("Nothing needs attention - every song matched cleanly.")
    if args.csv:
        path = Path(args.csv).expanduser()
        with path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(["playlist", "status", "method", "confidence", "youtube_artist",
                             "youtube_title", "spotify_artist", "spotify_title", "spotify_uri",
                             "note", "youtube_link"])
            writer.writerows(rows)
        say(f"\nSaved {len(rows)} rows to {path}")
    return EXIT_OK


def _playlist_uris(matches) -> list[str]:
    uris: list[str] = []
    for m in matches:
        if m.status == "matched":
            uris.extend(u for u in m.uris if u not in uris)
    return uris


def cmd_review(args) -> int:
    """Step through misses that have a best guess, and add the ones you approve."""
    from dataclasses import replace

    store = open_store()
    convs = store.all_conversions()
    if args.playlist:
        wanted = args.playlist.lower()
        convs = [c for c in convs if c.yt_playlist_id == (parse_playlist_ref(args.playlist) or "")
                 or wanted in c.yt_title.lower()]
        if not convs:
            raise UserError(f'No converted playlist matching "{args.playlist}". '
                            "See: ytm2spotify status")
    if not convs:
        say("Nothing converted yet. Try: ytm2spotify convert --all")
        return EXIT_OK

    queue, no_guess = [], 0
    seen: set[str] = set()
    for conv in convs:
        for m in store.playlist_matches(conv.yt_playlist_id):
            if m.status != "unmatched" or m.video_id in seen:
                continue
            seen.add(m.video_id)
            if m.spotify_uri:
                queue.append(m)
            elif m.method != "reviewed":
                no_guess += 1
    if not queue:
        say("No best guesses waiting for review.")
        if no_guess:
            say(f"{no_guess} miss(es) have no saved guess. To look for one, run: "
                "ytm2spotify convert \"Playlist name\" --retry-unmatched")
        return EXIT_OK

    say(f"{len(queue)} song(s) didn't match, but have a best guess.")
    say("For each one: y = add it, n = no (don't ask again), s = skip for now, q = stop.\n")
    accepted = 0
    for n, m in enumerate(queue, 1):
        say(f"[{n}/{len(queue)}] YouTube:  {display_name(m.yt_artist, m.yt_title)}")
        if m.method == "split":
            say(f"        Medley:   add these {len(m.uris)} songs instead, in this order?")
            for name in (m.sp_name or "").split(" + "):
                say(f"                  {name}")
        else:
            say(f"        Spotify:  {spotify_label(m)}")
        if m.note and m.method != "split":
            say(f"        Why not:  {m.note}")
        answer = ""
        while answer not in ("y", "n", "s", "q"):
            answer = ask("        Add it? (y/n/s/q)").lower()[:1]
        say()
        if answer == "q":
            break
        if answer == "y":
            if m.method == "split":
                store.save_match(replace(m, status="matched", confidence=1.0,
                                         note=f"Medley added as separate songs: {m.sp_name}"))
            else:
                store.save_match(replace(m, status="matched", method="manual", confidence=1.0,
                                         note="Approved in review"))
            accepted += 1
        elif answer == "n":
            store.save_match(replace(m, method="reviewed", spotify_uri=None, sp_name=None,
                                     sp_artist=None,
                                     note=(m.note or "") + " - you turned down the best guess"))

    if not accepted:
        say("Nothing added.")
        return EXIT_OK
    say(f"Approved {accepted} song(s). Updating Spotify...")

    spotify = get_spotify(config.load())
    owned = spotify.my_playlist_ids()
    for conv in convs:
        uris = _playlist_uris(store.playlist_matches(conv.yt_playlist_id))
        already = store.added_uris(conv.yt_playlist_id)
        if not [u for u in uris if u not in already]:
            continue
        if conv.target == "library":
            new = [u for u in uris if u not in already]
            spotify.save_to_library(new, on_batch=lambda b, p=conv.yt_playlist_id: store.mark_added(p, b))
        elif conv.spotify_id in owned:
            # Rebuild so the new songs land in their original positions
            store.clear_added(conv.yt_playlist_id)
            spotify.replace_playlist(conv.spotify_id, uris,
                                     on_batch=lambda b, p=conv.yt_playlist_id: store.mark_added(p, b))
        else:
            say(f'  The Spotify copy of "{conv.yt_title}" has gone. Run: '
                f'ytm2spotify convert "{conv.yt_title}"')
            continue
        store.touch_conversion(conv.yt_playlist_id)
        say(f'  Updated "{conv.yt_title}".')
    return EXIT_OK


# Argument parsing --------------------------------------------------------

class _Formatter(argparse.RawDescriptionHelpFormatter):
    def __init__(self, prog):
        super().__init__(prog, max_help_position=32)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ytm2spotify",
        description="Copy your YouTube Music playlists to Spotify.",
        epilog="Start with: ytm2spotify help",
        formatter_class=_Formatter,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="<command>")

    p = sub.add_parser(
        "setup", formatter_class=_Formatter,
        help="connect Spotify, YouTube Music and AI (run once)",
        description="Connect your accounts. With no argument, runs all three parts in order.\n"
                    "Step-by-step instructions: ytm2spotify help setup",
        epilog="examples:\n  ytm2spotify setup\n  ytm2spotify setup youtube   "
               "(e.g. when the YouTube login expires)",
    )
    p.add_argument("part", nargs="?", choices=["spotify", "youtube", "ai"],
                   help="set up just this part")
    p.set_defaults(func=cmd_setup)

    p = sub.add_parser(
        "list", formatter_class=_Formatter,
        help="show your YouTube Music playlists",
        description="List the playlists in your YouTube Music library, with song counts\n"
                    "and whether each has already been converted.",
    )
    p.set_defaults(func=cmd_list)

    p = sub.add_parser(
        "convert", formatter_class=_Formatter,
        help="convert one playlist, or all with --all",
        description="Convert YouTube Music playlists to Spotify playlists.\n\n"
                    "Give one playlist (by name, link or ID), or use --all to choose from\n"
                    "your whole library. Safe to re-run: it resumes after interruptions and\n"
                    "only adds new songs to playlists converted before.",
        epilog="examples:\n"
               "  ytm2spotify convert \"Sunday Drive\"\n"
               "  ytm2spotify convert https://music.youtube.com/playlist?list=PL...\n"
               "  ytm2spotify convert \"Sunday Drive\" --dry-run\n"
               "  ytm2spotify convert --all\n"
               "  ytm2spotify convert --all --yes --include-liked\n\n"
               "more: ytm2spotify help matching | help limits | help examples",
    )
    p.add_argument("playlist", nargs="?",
                   help="playlist name (partial is fine if unique), link or ID")
    p.add_argument("--all", action="store_true",
                   help="convert playlists from your whole library (pick from a list)")
    p.add_argument("-y", "--yes", action="store_true",
                   help="with --all: convert every playlist without asking")
    p.add_argument("--include-liked", action="store_true",
                   help="with --all: include Liked Music")
    p.add_argument("--liked-to-library", action="store_true",
                   help="put Liked Music into Spotify Liked Songs, not a playlist")
    p.add_argument("--exclude", action="append", metavar="NAME",
                   help="with --all, leave out this playlist (repeat for more)")
    p.add_argument("--include-videos", action="store_true",
                   help="with --all, include playlists that are mostly ordinary videos")
    p.add_argument("--dry-run", action="store_true",
                   help="match songs and report, but change nothing on Spotify")
    p.add_argument("--fresh", action="store_true",
                   help="rebuild the Spotify copy in the original order, "
                        "retrying songs that didn't match")
    p.add_argument("--prefix", default="", metavar="TEXT",
                   help='text before each Spotify playlist name, e.g. "YT: "')
    p.add_argument("--public", action="store_true",
                   help="make new Spotify playlists public (default: private)")
    p.add_argument("--no-ai", action="store_true",
                   help="don't use AI; match with simple rules only")
    p.add_argument("--escalate", action="store_true",
                   help="ask Claude Sonnet for a second opinion on doubtful AI calls")
    p.add_argument("--model", metavar="NAME",
                   help=f"AI model for matching (default {config.DEFAULT_MODEL})")
    p.add_argument("--retry-unmatched", action="store_true",
                   help="have another go at songs that failed to match before")
    p.add_argument("--pace", type=float, metavar="SECONDS",
                   help="seconds between Spotify requests (default 1; lower is faster "
                        "but risks a long Spotify ban)")
    p.add_argument("--strict-versions", action="store_true",
                   help="don't fall back to the original recording when the exact live "
                        "or edit version isn't on Spotify")
    p.add_argument("--rematch-all", action="store_true",
                   help="match every song again, ignoring earlier matches, and rebuild "
                        "the Spotify copy (implies --fresh)")
    p.add_argument("--accept-best-guess", action="store_true",
                   help="add the best guess for songs that don't match; "
                        "report marks them GUESS")
    p.add_argument("-v", "--verbose", action="store_true",
                   help="show every song as it's matched, not just problems")
    p.set_defaults(func=cmd_convert)

    p = sub.add_parser(
        "report", formatter_class=_Formatter,
        help="show songs that need attention",
        description="Show songs that didn't match, were skipped, or were matched by the AI\n"
                    "(so you can sanity-check its choices). Covers every converted playlist\n"
                    "unless you name one.",
        epilog="examples:\n  ytm2spotify report\n"
               "  ytm2spotify report \"Sunday Drive\" --csv ~/Desktop/sunday.csv",
    )
    p.add_argument("playlist", nargs="?", help="limit to one converted playlist")
    p.add_argument("--all-tracks", action="store_true", help="list every song, not just problems")
    p.add_argument("--csv", metavar="FILE", help="also save the report as a CSV spreadsheet")
    p.set_defaults(func=cmd_report)

    p = sub.add_parser(
        "review", formatter_class=_Formatter,
        help="go through songs that didn't match and approve best guesses",
        description="Step through songs that didn't match but have a best guess on Spotify.\n"
                    "Approved songs are added to the Spotify copy in their original place.",
        epilog="examples:\n  ytm2spotify review\n  ytm2spotify review \"Sunday Drive\"",
    )
    p.add_argument("playlist", nargs="?", help="limit to one converted playlist")
    p.set_defaults(func=cmd_review)

    p = sub.add_parser(
        "status", formatter_class=_Formatter,
        help="show what's set up and what's been converted",
        description="Show which accounts are connected, cache totals and converted playlists.",
    )
    p.set_defaults(func=cmd_status)

    p = sub.add_parser(
        "help", formatter_class=_Formatter,
        help="show help on a command or topic",
        description="Show help. Topics: setup, matching, limits, files, examples.\n"
                    "Commands: setup, list, convert, report, review, status.",
    )
    p.add_argument("topic", nargs="?", help="command or topic name")
    p.set_defaults(func=None)
    return parser


def show_help(parser: argparse.ArgumentParser, topic: str | None) -> int:
    if not topic:
        say(helptext.OVERVIEW)
        return EXIT_OK
    topic = topic.lower().strip()
    subparsers = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    if topic == "setup":
        say(helptext.SETUP)
        say(subparsers.choices["setup"].format_help())
        return EXIT_OK
    if topic in helptext.TOPICS:
        say(helptext.TOPICS[topic])
        return EXIT_OK
    if topic in subparsers.choices and topic != "help":
        say(subparsers.choices[topic].format_help())
        return EXIT_OK
    say(f'No help on "{topic}". Try: setup, list, convert, report, status, '
        "matching, limits, files, examples.")
    return EXIT_USAGE


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        say(helptext.OVERVIEW)
        return EXIT_OK
    if args.command == "help":
        return show_help(parser, args.topic)
    try:
        return args.func(args)
    except UserError as exc:
        print(f"\n{exc}", file=sys.stderr)
        return EXIT_ERROR
    except KeyboardInterrupt:
        say("\nStopped. Progress so far is saved - run the same command to carry on.")
        return EXIT_INTERRUPTED


if __name__ == "__main__":
    sys.exit(main())
