"""Matching YouTube Music tracks to Spotify tracks.

1. Tidy the YouTube title: official audio tracks are already clean; music
   videos and uploads go to the AI (or simple rules if AI is switched off).
2. Search Spotify and score each candidate on title, artist and duration.
3. Accept a clear winner straight away. Hand close calls to the AI.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher

from .ai import AIHelper, CleanTitle
from .spotify import SpotifyClient, SpotifyTrack
from .store import Match
from .youtube import PODCAST, YTTrack

AUTO_ACCEPT = 0.90       # score at which we don't bother asking the AI
RULES_ACCEPT = 0.78      # without AI, accept at or above this
AI_ACCEPT = 0.60         # AI confidence needed to accept its pick
AI_CANDIDATES = 5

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


def search_title(text: str) -> str:
    """Drop "(feat. X)", "[with X]" and trailing "ft. X" for searching Spotify."""
    short = FEATURING_TAIL.sub("", FEATURING_BRACKET.sub("", text or ""))
    return re.sub(r"\s+", " ", short).strip() or (text or "").strip()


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


def score(clean: CleanTitle, yt: YTTrack, cand: SpotifyTrack) -> float:
    title_s = similarity(norm_title(clean.title), norm_title(cand.name))
    yt_artists = [norm(a) for a in re.split(r",|&| and | x ", clean.artist or "") if norm(a)]
    sp_artists = [norm(a) for a in cand.artists if norm(a)]
    if yt_artists and sp_artists:
        artist_s = max(similarity(x, y) for x in yt_artists for y in sp_artists)
    else:
        artist_s = 0.4
    dur_s = duration_score(yt.duration_s, cand.duration_s, video=not yt.is_clean)
    total = 0.5 * title_s + 0.35 * artist_s + 0.15 * dur_s

    wanted = set() if clean.version in ("original", "other") else {clean.version}
    wanted |= versions_in(clean.title)
    got = versions_in(cand.name) | versions_in(cand.album)
    mismatch = len(wanted ^ got)
    total -= min(0.3, 0.15 * mismatch)
    return round(max(0.0, min(1.0, total)), 3)


class Matcher:
    def __init__(self, spotify: SpotifyClient, ai: AIHelper | None = None,
                 escalate: bool = False):
        self.spotify = spotify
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
        short = search_title(title)
        artist = search_title((clean.artist or "").split(",")[0]).replace('"', "")
        # Most specific first. Spotify's track: filter needs the exact name, and
        # Spotify rarely puts "(feat. ...)" in it, so also try without that.
        queries: list[str] = []
        if artist:
            queries.append(f'track:"{title}" artist:"{artist}"')
            queries.append(f'track:"{short}" artist:"{artist}"')
            queries.append(f"{artist} {short}")
        else:
            queries.append(short)
        queries.append(f"{artist} {title}".strip())
        seen: dict[str, Scored] = {}
        for q in dict.fromkeys(queries):          # drop duplicates, keep order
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

        found = self.candidates(clean, yt)
        if not found:
            return Match(**base, status="unmatched", method="none", note="No Spotify results")

        best = found[0]
        if best.score >= AUTO_ACCEPT:
            return self._accept(base, best.track, "exact", best.score)

        if self.ai is None:
            if best.score >= RULES_ACCEPT:
                return self._accept(base, best.track, "fuzzy", best.score)
            return Match(**base, status="unmatched", method="none", confidence=best.score,
                         note=f"Best guess: {best.track.artist} - {best.track.name}")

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
            if best.score >= RULES_ACCEPT:
                return self._accept(base, best.track, "fuzzy", best.score)
            return Match(**base, status="unmatched", method="none", confidence=best.score,
                         note=f"AI unavailable ({exc.__class__.__name__}); best guess: "
                              f"{best.track.artist} - {best.track.name}")

        if verdict.choice is not None and verdict.confidence >= AI_ACCEPT:
            pick = top[verdict.choice].track
            return self._accept(base, pick, method, verdict.confidence, verdict.reason)

        guess = top[verdict.choice].track if verdict.choice is not None else best.track
        return Match(**base, status="unmatched", method=method, confidence=verdict.confidence,
                     note=f"Not confident ({verdict.reason or 'no reason given'}); "
                          f"best guess: {guess.artist} - {guess.name}")

    @staticmethod
    def _accept(base: dict, track: SpotifyTrack, method: str, confidence: float,
                note: str | None = None) -> Match:
        return Match(**base, status="matched", method=method, confidence=confidence,
                     spotify_uri=track.uri, sp_name=track.name, sp_artist=track.artist,
                     note=note)
