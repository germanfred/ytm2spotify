"""AI help for the two fiddly bits: tidying YouTube titles and settling close calls.

Uses Claude Haiku by default (fast and cheap), with optional escalation of
low-confidence decisions to Claude Sonnet.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from .config import DEFAULT_MODEL, ESCALATION_MODEL

CLEAN_BATCH = 20
VERSIONS = ("original", "live", "remix", "acoustic", "cover", "instrumental",
            "karaoke", "demo", "sped up", "slowed", "other")

CLEAN_SYSTEM = """You tidy up YouTube music video titles so the song can be found on Spotify.
For each item, work out the real performing artist and the song title.
- Remove noise such as "Official Video", "Lyrics", "HD", "4K", "Visualizer", "Audio", "MV", "[Official]", channel suffixes like "VEVO" or "- Topic".
- Correct obvious misspellings of well-known artists and song titles (e.g. "Benny Godman" -> "Benny Goodman").
- The artist is who performs the song, not the channel that uploaded it. If someone else performs it (a cover, tribute band, drum cover, flash mob or school band), set version to "cover" and keep the original artist.
- Keep featured artists in the artist field, separated by ", ".
- Keep genuine parts of the title (e.g. "Pt. 2", "Reprise").
- version is one of: original, live, remix, acoustic, cover, instrumental, karaoke, demo, sped up, slowed, other. Use "original" unless the title says otherwise. "Remastered" counts as original.
- If the item is a medley or a video of 2 to 6 separate songs played one after another, add "parts": a list of {"artist": str, "title": str} for each song, in order. Leave "parts" out for a single song.
- is_music is false for podcasts, interviews, trailers, long compilations or mixes of more than 6 songs, or anything that clearly is not music.
Reply with JSON only: a list of objects {"i": <index>, "artist": str, "title": str, "version": str, "is_music": bool, "parts": [...] (only for medleys)}."""

JUDGE_SYSTEM = """You decide which Spotify track, if any, is the same recording as a YouTube Music track.
Same song by the same artist in the same version is a match. Remasters and the single vs album release of the same recording count as matches.
A live version, remix, cover, karaoke or instrumental is NOT a match for the original, and vice versa, unless the YouTube track is that version.
Durations within a few seconds support a match; YouTube music videos often run longer than the audio because of intros and outros.
If none of the candidates is right, say so. A wrong match is worse than no match.
Reply with JSON only: {"choice": <candidate number or null>, "confidence": <0.0 to 1.0>, "reason": "<under 15 words>"}."""


THINKING_ROOM = 4000   # extra output tokens for the model's thinking


class AIError(ValueError):
    """The AI didn't give a usable answer. The message says why, in plain words."""


@dataclass
class CleanTitle:
    artist: str
    title: str
    version: str = "original"
    is_music: bool = True
    parts: list["CleanTitle"] = field(default_factory=list)   # songs in a medley, in order


@dataclass
class Judgement:
    choice: int | None
    confidence: float
    reason: str
    model: str


def extract_json(text: str):
    """Find the first JSON object or array in a model reply."""
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    for opener, closer in (("[", "]"), ("{", "}")):
        start, end = text.find(opener), text.rfind(closer)
        if start != -1 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except json.JSONDecodeError:
                continue
    raise AIError("the AI's reply wasn't in the expected format")


class AIHelper:
    def __init__(self, api_key: str | None = None, model: str = DEFAULT_MODEL,
                 escalation_model: str | None = None, client=None):
        if client is None:
            import anthropic

            client = anthropic.Anthropic(api_key=api_key, max_retries=4)
        self.client = client
        self.model = model
        self.escalation_model = escalation_model
        self.calls = 0
        self.input_tokens = 0
        self.output_tokens = 0

    def _ask(self, model: str, system: str, user: str, max_tokens: int) -> str:
        # Current models think before answering, and that thinking counts
        # towards max_tokens. Keep effort low (these are quick judgements) and
        # leave plenty of room, or the reply can be all thinking and no answer.
        resp = self.client.messages.create(
            model=model,
            max_tokens=THINKING_ROOM + max_tokens,
            system=system,
            messages=[{"role": "user", "content": user}],
            output_config={"effort": "low"},
        )
        self.calls += 1
        usage = getattr(resp, "usage", None)
        if usage is not None:
            self.input_tokens += getattr(usage, "input_tokens", 0) or 0
            self.output_tokens += getattr(usage, "output_tokens", 0) or 0
        text = "".join(
            getattr(block, "text", "") for block in resp.content
            if getattr(block, "type", "text") == "text"
        )
        stop = getattr(resp, "stop_reason", None)
        if not text.strip():
            if stop == "refusal":
                raise AIError("the AI declined to answer this one")
            if stop == "max_tokens":
                raise AIError("the AI ran out of room before answering")
            raise AIError(f"the AI gave an empty reply (stop reason: {stop})")
        return text

    def clean_titles(self, items: list[dict]) -> dict[int, CleanTitle]:
        """items: [{"i": n, "title": ..., "channel": ..., "album": ...}]"""
        results: dict[int, CleanTitle] = {}
        for start in range(0, len(items), CLEAN_BATCH):
            batch = items[start:start + CLEAN_BATCH]
            try:
                reply = self._ask(self.model, CLEAN_SYSTEM,
                                  json.dumps(batch, ensure_ascii=False), 200 + 80 * len(batch))
                data = extract_json(reply)
            except Exception as exc:  # noqa: BLE001 - fall back to rules for this batch
                print(f"  (AI title clean-up failed for a batch, using rules instead: {exc})")
                continue
            if isinstance(data, dict):
                data = [data]
            for row in data or []:
                try:
                    idx = int(row["i"])
                    version = str(row.get("version") or "original").lower()
                    artist = str(row.get("artist") or "").strip()
                    parts = [CleanTitle(artist=str(p.get("artist") or artist).strip(),
                                        title=str(p.get("title") or "").strip())
                             for p in (row.get("parts") or []) if isinstance(p, dict)]
                    parts = [p for p in parts if p.title][:6]
                    results[idx] = CleanTitle(
                        artist=artist,
                        title=str(row.get("title") or "").strip(),
                        version=version if version in VERSIONS else "other",
                        is_music=bool(row.get("is_music", True)),
                        parts=parts if len(parts) >= 2 else [],
                    )
                except (KeyError, TypeError, ValueError):
                    continue
        return results

    def judge(self, yt: dict, candidates: list[dict], escalate: bool = False) -> Judgement:
        prompt = json.dumps({"youtube_track": yt, "spotify_candidates": [
            {"number": n + 1, **c} for n, c in enumerate(candidates)
        ]}, ensure_ascii=False)
        model = self.escalation_model if escalate and self.escalation_model else self.model
        reply = self._ask(model, JUDGE_SYSTEM, prompt, 200)
        data = extract_json(reply)
        choice = data.get("choice")
        try:
            choice = int(choice) if choice is not None else None
        except (TypeError, ValueError):
            choice = None
        if choice is not None and not 1 <= choice <= len(candidates):
            choice = None
        try:
            confidence = max(0.0, min(1.0, float(data.get("confidence", 0))))
        except (TypeError, ValueError):
            confidence = 0.0
        return Judgement(
            choice=None if choice is None else choice - 1,
            confidence=confidence,
            reason=str(data.get("reason", ""))[:120],
            model=model,
        )


__all__ = ["AIError", "AIHelper", "CleanTitle", "Judgement", "ESCALATION_MODEL", "extract_json"]
