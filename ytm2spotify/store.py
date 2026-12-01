"""Local SQLite cache: track matches, converted playlists and progress.

This is what makes the tool resumable. Every match is saved the moment it's
made, and every batch of tracks added to Spotify is recorded, so an
interrupted run (rate limit, Ctrl-C, lost Wi-Fi) picks up where it stopped.
"""
from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS matches (
    video_id    TEXT PRIMARY KEY,
    yt_title    TEXT,
    yt_artist   TEXT,
    status      TEXT NOT NULL,      -- matched | unmatched | skipped
    method      TEXT,               -- exact | fuzzy | ai | ai-escalated | none
    confidence  REAL,
    spotify_uri TEXT,
    sp_name     TEXT,
    sp_artist   TEXT,
    note        TEXT,
    updated_at  REAL
);
CREATE TABLE IF NOT EXISTS conversions (
    yt_playlist_id  TEXT PRIMARY KEY,
    yt_title        TEXT,
    spotify_id      TEXT,
    target          TEXT,           -- playlist | library
    created_at      REAL,
    last_run_at     REAL
);
CREATE TABLE IF NOT EXISTS playlist_tracks (
    yt_playlist_id  TEXT NOT NULL,
    position        INTEGER NOT NULL,
    video_id        TEXT NOT NULL,
    PRIMARY KEY (yt_playlist_id, position)
);
CREATE TABLE IF NOT EXISTS searches (
    query       TEXT PRIMARY KEY,
    results     TEXT NOT NULL,      -- JSON list of tracks
    searched_at REAL
);
CREATE TABLE IF NOT EXISTS added (
    yt_playlist_id  TEXT NOT NULL,
    spotify_uri     TEXT NOT NULL,
    PRIMARY KEY (yt_playlist_id, spotify_uri)
);
"""


@dataclass
class Match:
    video_id: str
    yt_title: str
    yt_artist: str
    status: str
    method: str | None = None
    confidence: float | None = None
    spotify_uri: str | None = None
    sp_name: str | None = None
    sp_artist: str | None = None
    note: str | None = None

    @property
    def uris(self) -> list[str]:
        """Spotify tracks for this song: usually one, several for a medley."""
        return (self.spotify_uri or "").split()


@dataclass
class Conversion:
    yt_playlist_id: str
    yt_title: str
    spotify_id: str
    target: str
    created_at: float
    last_run_at: float | None


class Store:
    def __init__(self, path: Path | str):
        self.db = sqlite3.connect(str(path))
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    # Matches -----------------------------------------------------------

    def get_match(self, video_id: str) -> Match | None:
        row = self.db.execute(
            "SELECT * FROM matches WHERE video_id = ?", (video_id,)
        ).fetchone()
        if not row:
            return None
        data = dict(row)
        data.pop("updated_at", None)
        return Match(**data)

    def save_match(self, m: Match) -> None:
        self.db.execute(
            """INSERT OR REPLACE INTO matches
               (video_id, yt_title, yt_artist, status, method, confidence,
                spotify_uri, sp_name, sp_artist, note, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (m.video_id, m.yt_title, m.yt_artist, m.status, m.method,
             m.confidence, m.spotify_uri, m.sp_name, m.sp_artist, m.note,
             time.time()),
        )
        self.db.commit()

    def match_counts(self) -> dict:
        rows = self.db.execute(
            "SELECT status, COUNT(*) AS n FROM matches GROUP BY status"
        ).fetchall()
        return {r["status"]: r["n"] for r in rows}

    # Playlist contents -------------------------------------------------

    def record_playlist_tracks(self, playlist_id: str, video_ids: list[str]) -> None:
        self.db.execute(
            "DELETE FROM playlist_tracks WHERE yt_playlist_id = ?", (playlist_id,)
        )
        self.db.executemany(
            "INSERT INTO playlist_tracks VALUES (?,?,?)",
            [(playlist_id, i, v) for i, v in enumerate(video_ids)],
        )
        self.db.commit()

    def playlist_matches(self, playlist_id: str) -> list[Match]:
        rows = self.db.execute(
            """SELECT m.* FROM playlist_tracks p
               JOIN matches m ON m.video_id = p.video_id
               WHERE p.yt_playlist_id = ? ORDER BY p.position""",
            (playlist_id,),
        ).fetchall()
        out = []
        for row in rows:
            data = dict(row)
            data.pop("updated_at", None)
            out.append(Match(**data))
        return out

    # Conversions -------------------------------------------------------

    def get_conversion(self, playlist_id: str) -> Conversion | None:
        row = self.db.execute(
            "SELECT * FROM conversions WHERE yt_playlist_id = ?", (playlist_id,)
        ).fetchone()
        return Conversion(**dict(row)) if row else None

    def all_conversions(self) -> list[Conversion]:
        rows = self.db.execute(
            "SELECT * FROM conversions ORDER BY yt_title COLLATE NOCASE"
        ).fetchall()
        return [Conversion(**dict(r)) for r in rows]

    def save_conversion(self, playlist_id: str, title: str, spotify_id: str,
                        target: str) -> None:
        now = time.time()
        self.db.execute(
            """INSERT OR REPLACE INTO conversions
               (yt_playlist_id, yt_title, spotify_id, target, created_at, last_run_at)
               VALUES (?,?,?,?,?,?)""",
            (playlist_id, title, spotify_id, target, now, now),
        )
        self.db.execute("DELETE FROM added WHERE yt_playlist_id = ?", (playlist_id,))
        self.db.commit()

    def touch_conversion(self, playlist_id: str) -> None:
        self.db.execute(
            "UPDATE conversions SET last_run_at = ? WHERE yt_playlist_id = ?",
            (time.time(), playlist_id),
        )
        self.db.commit()

    def added_uris(self, playlist_id: str) -> set[str]:
        rows = self.db.execute(
            "SELECT spotify_uri FROM added WHERE yt_playlist_id = ?", (playlist_id,)
        ).fetchall()
        return {r["spotify_uri"] for r in rows}

    def get_search(self, query: str, max_age: float) -> list[dict] | None:
        row = self.db.execute("SELECT results, searched_at FROM searches WHERE query = ?",
                              (query,)).fetchone()
        if row is None or time.time() - row["searched_at"] > max_age:
            return None
        return json.loads(row["results"])

    def save_search(self, query: str, results: list[dict]) -> None:
        self.db.execute("INSERT OR REPLACE INTO searches VALUES (?,?,?)",
                        (query, json.dumps(results), time.time()))
        self.db.commit()

    def clear_added(self, playlist_id: str) -> None:
        self.db.execute("DELETE FROM added WHERE yt_playlist_id = ?", (playlist_id,))
        self.db.commit()

    def mark_added(self, playlist_id: str, uris: list[str]) -> None:
        self.db.executemany(
            "INSERT OR IGNORE INTO added VALUES (?,?)",
            [(playlist_id, u) for u in uris],
        )
        self.db.commit()
