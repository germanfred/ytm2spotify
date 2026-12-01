"""Matching YouTube Music tracks to Spotify tracks.

1. Tidy the YouTube title: official audio tracks are already clean; music
   videos and uploads go to the AI (or simple rules if AI is switched off).
2. Search Spotify and score each candidate on title, artist and duration.
3. Accept a clear winner straight away. Hand close calls to the AI.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, replace
from difflib import SequenceMatcher

from .ai import AIHelper, CleanTitle
from .spotify import SpotifyClient, SpotifyTrack
from .store import Match
from .youtube import PODCAST, YTTrack

AUTO_ACCEPT = 0.90       # score at which we don't bother asking the AI
RULES_ACCEPT = 0.78      # without AI, accept at or above this
AI_ACCEPT = 0.60         # AI confidence needed to accept its pick
AI_CANDIDATES = 5
MAX_SEARCHES = 5         # per song; a long run can otherwise hit Spotify's daily limit

# Noise that sometimes trails a title without brackets, e.g. "Song Official Video"
TAIL_NOISE = re.compile(
    r"(\s+(official( music)?( video| audio| lyric video| visuali[sz]er)?|music video|"
    r"lyrics?( video)?|hd|hq|4k|1080p|visuali[sz]er|m/?v))+\s*$",
    re.I,
)
VERSION_WORDS = {
    "live": r"\blive\b|\bin concert\b|\bunplugged\b",
    "remix": r"\bremix\b|\bmix\)|\bdub\b|\bextended\b",
    "acoustic": r"\bacoustic\b|\bstripped\b",
    "instrumental": r"\binstrumental\b",
    "karaoke": r"\bkaraoke\b|\bbacking track\b|\bin the style of\b",
    "cover": r"\bcover\b|\btribute\b",
    "demo": r"\bdemo\b",
    "sped up": r"\bsped up\b|\bnightcore\b",
    "slowed": r"\bslowed\b|\breverb\b",
}
CHANNEL_SUFFIX = re.compile(r"\s*(vevo|official|- topic|topic|music|tv)\s*$", re.I)


@dataclass
class Scored:
    track: SpotifyTrack
    score: float


def _ascii(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()


def norm(text: str) -> str:
    text = _ascii(text or "").lower().replace("&", " and ")
    text = re.sub(r"\b(feat|ft|featuring)\b\.?.*$", "", text)
    text = re.sub(r"[^\w\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def norm_title(title: str) -> str:
    """Title without bracketed extras or ' - Remastered 2011' style tails."""
    t = re.sub(r"[\(\[\{][^\)\]\}]*[\)\]\}]", " ", title or "")
    t = re.sub(r"\s+-\s+.*(remaster|version|edit|mono|stereo|mix|live|from).*$", " ", t, flags=re.I)
    return norm(t)


def versions_in(text: str) -> set[str]:
    text = (text or "").lower()
    return {name for name, pattern in VERSION_WORDS.items() if re.search(pattern, text)}


def similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    ratio = SequenceMatcher(None, a, b).ratio()
    shorter, longer = sorted((a, b), key=len)
    if len(shorter) >= 4 and f" {shorter} " in f" {longer} ":
        ratio = max(ratio, 0.9)
    return ratio


FEATURING_BRACKET = re.compile(r"\s*[\(\[]\s*(feat|ft|featuring|with)\b[^\)\]]*[\)\]]", re.I)
FEATURING_TAIL = re.compile(r"\s+(feat|ft|featuring)\b\.?\s.*$", re.I)
ANY_BRACKET = re.compile(r"\s*[\(\[\{][^\)\]\}]*[\)\]\}]")
DASH_TAIL = re.compile(r"\s+[-–—]\s+.*$")
ARTIST_JOIN = re.compile(r"\s*(?:,|;|/|\s&\s|\sx\s|\svs\.?\s|\sand\s|"
                         r"\s(?:feat|ft|featuring|with)\b\.?\s)\s*", re.I)


def _tidy(text: str, fallback: str) -> str:
    text = re.sub(r"\s+", " ", text).strip(" -|")
    return text or fallback.strip()


def search_title(text: str) -> str:
    """Drop "(feat. X)", "[with X]" and trailing "ft. X" for searching Spotify."""
    text = text or ""
    return _tidy(FEATURING_TAIL.sub("", FEATURING_BRACKET.sub("", text)), text)


def base_title(text: str) -> str:
    """The bare song name: no brackets, no " - 2015 Remaster" style tails.

    Only used to search. Versions (live, remix...) still count when scoring.
    """
    text = text or ""
    return _tidy(DASH_TAIL.sub("", ANY_BRACKET.sub(" ", search_title(text))), text)


def artist_names(text: str) -> list[str]:
    """Split "A feat. B", "A & B", "A x B", "A, B" into names, whole string first."""
    text = search_title(text or "")
    parts = [p.strip() for p in ARTIST_JOIN.split(text) if p and p.strip()]
    return list(dict.fromkeys([text.strip()] + parts)) if text.strip() else []


def clean_channel(name: str) -> str:
    return CHANNEL_SUFFIX.sub("", name or "").strip()


def rules_clean(track: YTTrack) -> CleanTitle:
    """Best effort without AI."""
    if track.is_clean:
        return CleanTitle(artist=track.artist, title=track.title,
                          version=next(iter(versions_in(track.title)), "original"))
    title = track.title
    artist = clean_channel(track.artists[0]) if track.artists else ""
    parts = re.split(r"\s+[-–—|]\s+", title, maxsplit=1)
    if len(parts) == 2:
        left, right = parts
        if not artist or similarity(norm(left), norm(artist)) > 0.5 or len(left) < 40:
            artist, title = left, right
    title = re.sub(r"[\(\[][^\)\]]*[\)\]]", lambda m: m.group(0) if versions_in(m.group(0)) else " ", title)
    title = TAIL_NOISE.sub("", title)
    title = re.sub(r"\s+", " ", title).strip(" -|")
    found = versions_in(track.title)
    return CleanTitle(artist=artist, title=title or track.title,
                      version=next(iter(found), "original"),
                      is_music=track.video_type != PODCAST)


def duration_score(a: int | None, b: int | None, video: bool) -> float:
    if not a or not b:
        return 0.6
    diff = abs(a - b)
    if diff <= 3:
        return 1.0
    if diff <= 10:
        return 0.8
    if video and a > b and a - b <= 90:   # music videos often have intros/outros
        return 0.6
    return max(0.0, 1 - diff / 120)


def name_scores(clean: CleanTitle, cand: SpotifyTrack) -> tuple[float, float]:
    """How well the song title and the artist match, ignoring version and length."""
    title_s = similarity(norm_title(clean.title), norm_title(cand.name))
    yt_artists = [norm(a) for a in artist_names(clean.artist) if norm(a)]
    sp_artists = [norm(a) for a in cand.artists if norm(a)]
    if yt_artists and sp_artists:
        artist_s = max(similarity(x, y) for x in yt_artists for y in sp_artists)
    else:
        artist_s = 0.4
    return title_s, artist_s


def score(clean: CleanTitle, yt: YTTrack, cand: SpotifyTrack) -> float:
    title_s, artist_s = name_scores(clean, cand)
    dur_s = duration_score(yt.duration_s, cand.duration_s, video=not yt.is_clean)
    if title_s >= 0.95 and artist_s >= 0.9:
        # Same song by the same artist: a longer video or an intro shouldn't sink it
        dur_s = max(dur_s, 0.8)
    total = 0.5 * title_s + 0.35 * artist_s + 0.15 * dur_s

    total -= min(0.3, 0.15 * version_mismatch(clean, cand))
    return round(max(0.0, min(1.0, total)), 3)


def version_mismatch(clean: CleanTitle, cand: SpotifyTrack) -> int:
    """How many version labels (live, remix, cover...) differ between the two."""
    wanted = set() if clean.version in ("original", "other") else {clean.version}
    wanted |= versions_in(clean.title)
    got = versions_in(cand.name) | versions_in(cand.album)
    return len(wanted ^ got)


NOT_THE_ARTIST = re.compile(r"\b(cover|covered|tribute|karaoke|drum cover|flash ?mob|"
                            r"in the style of|performed by)\b", re.I)


class Matcher:
    def __init__(self, spotify: SpotifyClient, ai: AIHelper | None = None,
                 escalate: bool = False, prefer_original: bool = True):
        self.spotify = spotify
        self.prefer_original = prefer_original
        self.ai = ai
        self.escalate = escalate and ai is not None and ai.escalation_model is not None

    # Step 1 ------------------------------------------------------------

    def clean_all(self, tracks: list[YTTrack]) -> dict[str, CleanTitle]:
        cleaned: dict[str, CleanTitle] = {}
        messy: list[YTTrack] = []
        for t in tracks:
            if t.is_clean or self.ai is None:
                cleaned[t.video_id] = rules_clean(t)
            else:
                messy.append(t)
        if messy and self.ai is not None:
            items = [{"i": i, "title": t.title, "channel": t.artist, "album": t.album}
                     for i, t in enumerate(messy)]
            ai_results = self.ai.clean_titles(items)
            for i, t in enumerate(messy):
                result = ai_results.get(i)
                if result and result.title:
                    cleaned[t.video_id] = result
                else:
                    cleaned[t.video_id] = rules_clean(t)
        return cleaned

    # Step 2 ------------------------------------------------------------

    def candidates(self, clean: CleanTitle, yt: YTTrack) -> list[Scored]:
        title = clean.title.replace('"', "")
        titles = list(dict.fromkeys([title, search_title(title), base_title(title)]))
        artists = [a.replace('"', "") for a in artist_names(clean.artist)][:2]
        # Most specific first. Spotify's track: filter needs the words of the
        # name, and Spotify's names rarely carry "(feat. ...)", "[HD]" or
        # "- 2015 Remaster" the way YouTube's do, so fall back to the bare title.
        bare = titles[-1]
        queries: list[str] = []
        if artists:
            queries.append(f'track:"{title}" artist:"{artists[0]}"')
            queries.append(f'track:"{bare}" artist:"{artists[0]}"')
            queries.append(f"{artists[0]} {bare}")
        # The song name alone, in case the artist is misspelt ("Benny Godman")
        # or is really the uploader's channel
        queries.append(f'track:"{bare}"')
        if len(artists) > 1:
            queries.append(f'track:"{bare}" artist:"{artists[1]}"')
        queries += [f'track:"{t}" artist:"{artists[0]}"' for t in titles[1:-1]] if artists else []
        queries.append(bare)
        queries = list(dict.fromkeys(queries))[:MAX_SEARCHES]   # Spotify rate-limits hard
        seen: dict[str, Scored] = {}
        for q in queries:
            for t in self.spotify.search_tracks(q):
                if t.uri not in seen:
                    seen[t.uri] = Scored(t, score(clean, yt, t))
            # Stop once there's a clear winner; junk results alone aren't enough
            if seen and max(x.score for x in seen.values()) >= AUTO_ACCEPT:
                break
        return sorted(seen.values(), key=lambda x: x.score, reverse=True)

    # Step 3 ------------------------------------------------------------

    def match(self, yt: YTTrack, clean: CleanTitle) -> Match:
        base = dict(video_id=yt.video_id, yt_title=yt.title, yt_artist=yt.artist)
        if not clean.is_music:
            return Match(**base, status="skipped", method="none",
                         note="Not a song (podcast, interview or similar)")

        if clean.parts:
            # A medley: the medley itself may be on Spotify. If not, find its songs
            # one by one, but only add them if you approve it in `review`.
            whole = self.match(yt, replace(clean, parts=[]))
            if whole.status == "matched":
                return whole
            return self._match_parts(yt, clean, base, whole)

        found = self.candidates(clean, yt)
        if not found:
            return Match(**base, status="unmatched", method="none", note="No Spotify results")

        best = found[0]
        if best.score >= AUTO_ACCEPT:
            return self._accept(base, best.track, "exact", best.score)

        if self.ai is None:
            if best.score >= RULES_ACCEPT and not version_mismatch(clean, best.track):
                return self._accept(base, best.track, "fuzzy", best.score)
            return self._or_original(base, clean, yt, found, Match(
                **base, status="unmatched", method="none", confidence=best.score,
                note=f"Best guess: {best.track.artist} - {best.track.name}",
                **self._guess(best.track)))

        top = found[:AI_CANDIDATES]
        yt_info = {"title": yt.title, "channel_or_artist": yt.artist, "album": yt.album,
                   "duration_seconds": yt.duration_s,
                   "cleaned": {"artist": clean.artist, "title": clean.title,
                               "version": clean.version}}
        cands = [{"name": s.track.name, "artists": s.track.artist, "album": s.track.album,
                  "duration_seconds": s.track.duration_s} for s in top]
        try:
            verdict = self.ai.judge(yt_info, cands)
            method = "ai"
            if verdict.confidence < AI_ACCEPT and self.escalate:
                verdict = self.ai.judge(yt_info, cands, escalate=True)
                method = "ai-escalated"
        except Exception as exc:  # noqa: BLE001 - fall back to the rules
            if best.score >= RULES_ACCEPT and not version_mismatch(clean, best.track):
                return self._accept(base, best.track, "fuzzy", best.score)
            return self._or_original(base, clean, yt, found, Match(
                **base, status="unmatched", method="none", confidence=best.score,
                note=f"AI unavailable ({exc or exc.__class__.__name__}); best guess: "
                     f"{best.track.artist} - {best.track.name}",
                **self._guess(best.track)))

        if verdict.choice is not None and verdict.confidence >= AI_ACCEPT:
            pick = top[verdict.choice].track
            return self._accept(base, pick, method, verdict.confidence, verdict.reason)

        guess = top[verdict.choice].track if verdict.choice is not None else best.track
        return self._or_original(base, clean, yt, found, Match(
            **base, status="unmatched", method=method, confidence=verdict.confidence,
            note=f"Not confident ({verdict.reason or 'no reason given'}); "
                 f"best guess: {guess.artist} - {guess.name}",
            **self._guess(guess)))

    def _match_parts(self, yt: YTTrack, clean: CleanTitle, base: dict, whole: Match) -> Match:
        """Find each song of a medley on its own, in order, as a suggestion for review."""
        found, missing = [], []
        for part in clean.parts:
            part_yt = replace(yt, title=part.title, artists=[part.artist], album="",
                              duration_s=None)     # the video's length is for all of them
            result = self.match(part_yt, replace(part, parts=[]))
            if result.status == "matched":
                found.append(result)
            else:
                missing.append(f"{part.artist} - {part.title}")
        if not found:
            return whole
        names = " + ".join(f"{r.sp_artist} - {r.sp_name}" for r in found)
        note = f"Medley of {len(clean.parts)} songs, not on Spotify as one track. Found separately: {names}"
        if missing:
            note += f"; not found: {', '.join(missing)}"
        return Match(**base, status="unmatched", method="split",
                     confidence=min(r.confidence or 0 for r in found), note=note,
                     spotify_uri=" ".join(r.spotify_uri for r in found),
                     sp_name=names, sp_artist=found[0].sp_artist)

    def _or_original(self, base: dict, clean: CleanTitle, yt: YTTrack,
                     found: list[Scored], miss: Match) -> Match:
        """When the exact version (live, extended, with intro...) isn't on Spotify,
        settle for the original recording of the same song by the same artist.
        Covers and tributes by someone else stay misses."""
        if not self.prefer_original or clean.version in ("cover", "karaoke"):
            return miss
        if NOT_THE_ARTIST.search(yt.title) or NOT_THE_ARTIST.search(clean.title):
            return miss
        best, best_key = None, None
        for s in found:
            title_s, artist_s = name_scores(clean, s.track)
            if title_s < 0.9 or artist_s < 0.85:
                continue
            extras = versions_in(s.track.name) | versions_in(s.track.album)
            key = (not extras, title_s + artist_s)    # plain studio versions first
            if best_key is None or key > best_key:
                best, best_key = s.track, key
        if best is None:
            return miss
        wanted = clean.version if clean.version not in ("original", "other") else "this"
        return Match(**base, status="matched", method="version", confidence=0.8,
                     spotify_uri=best.uri, sp_name=best.name, sp_artist=best.artist,
                     note=f"The {wanted} version isn't on Spotify, so using "
                          f"{best.artist} - {best.name}")

    @staticmethod
    def _guess(track: SpotifyTrack) -> dict:
        """Remember the best guess on a miss, so --accept-best-guess can add it."""
        return dict(spotify_uri=track.uri, sp_name=track.name, sp_artist=track.artist)

    @staticmethod
    def _accept(base: dict, track: SpotifyTrack, method: str, confidence: float,
                note: str | None = None) -> Match:
        return Match(**base, status="matched", method=method, confidence=confidence,
                     spotify_uri=track.uri, sp_name=track.name, sp_artist=track.artist,
                     note=note)
