# ytm2spotify - notes for Claude Code

Command-line tool (Python 3.10+) that copies YouTube Music playlists to Spotify,
with Claude Haiku helping to match songs. MIT licensed; intended for GitHub as an
open-source "bring your own keys" tool.

## Layout
- `ytm2spotify/cli.py` - argparse commands: setup, list, convert, report, review, status, help
- `ytm2spotify/helptext.py` - long help pages (`ytm2spotify help <topic>`)
- `ytm2spotify/youtube.py` - reads playlists via unofficial `ytmusicapi`
- `ytm2spotify/spotify.py` - hand-written Spotify Web API client (PKCE login)
- `ytm2spotify/matcher.py` - title clean-up, candidate scoring, decisions
- `ytm2spotify/ai.py` - Anthropic calls: batch title clean-up and match judging
- `ytm2spotify/store.py` - SQLite cache in ~/.ytm2spotify (makes runs resumable)
- `tests/` - pytest with fake YouTube/Spotify/AI; no network needed

## Decisions worth keeping
- Spotify Development Mode rules (Feb 2026): create playlists with POST /me/playlists,
  add with POST /playlists/{id}/items, search limit max 10, library via PUT /me/library.
  Five users per app, owner needs Premium - hence "bring your own Spotify app".
- Redirect URI is http://127.0.0.1:8888/callback (Spotify rejects "localhost").
- Default model claude-haiku-5-5; --escalate adds claude-sonnet-5-5 second opinions.
- Official audio ("Topic", MUSIC_VIDEO_TYPE_ATV) tracks skip AI clean-up.
- Matches are cached per YouTube videoId; additions recorded per batch so a 429
  or Ctrl+C can resume. Long Retry-After (>90s) stops the run with exit code 3.
- First live run done 1 Dec 2026 (YouTube setup, matching, --fresh, review); v1.0.0 released.
- Haiku/Sonnet 5.5 think by default: AI calls use effort "low" plus THINKING_ROOM tokens.
- Medleys are split only via `review`, never added automatically.
- Spotify banned the app for ~24h after an 806-song run: requests are paced (1/s default, --pace),
  searches cached 30 days in the `searches` table, max 5 searches per song.
- Missing live/edit versions fall back to the original recording (method "version");
  covers by others never do. --strict-versions disables it.

## Style
- British English in all user-facing text; en dashes or hyphens, never em dashes.
- Plain, friendly messages; errors tell the user the exact command to fix them.

## Commands
- Tests: `python -m pytest`
- Install for use: `pipx install --force .`
