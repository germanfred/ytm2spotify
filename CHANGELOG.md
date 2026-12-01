# Changelog

## 1.0.0 - 2026-12-01

First public release.

### Converting
- Convert one YouTube Music playlist, or your whole library with `convert --all`, into Spotify playlists. Liked Music can go to a playlist or to Spotify's Liked Songs.
- Safe to re-run and resumable: matches are cached per song, and progress is saved batch by batch, so a rate limit or Ctrl+C loses nothing.
- `--fresh` rebuilds the existing Spotify copy in place (same playlist and link) in the original order, and retries earlier misses.
- `--rematch-all` matches every song again with the latest rules and rebuilds the copy.
- Playlists that are mostly ordinary YouTube videos (talks, tutorials) are left out of `--all` unless you add `--include-videos`. `--exclude NAME` leaves out others.

### Matching
- Claude Haiku tidies messy video titles and settles close calls; `--escalate` adds Claude Sonnet second opinions. Works without AI too, using simpler rules.
- Searches also use the bare song name, without "(feat. ...)", "[HD]", "- 2015 Remaster" and similar extras, and split artists joined with &, x, vs or commas. Live, remix and karaoke versions still count when choosing.
- Medleys: when a video is several songs and the medley isn't on Spotify as one track, each song is found separately and offered in `review`.

### Reviewing
- `report` lists misses, AI decisions, guesses and split medleys, optionally as CSV.
- `review` steps through misses that have a best guess (y / n / skip / quit). Approved songs go into their original position.
- `--accept-best-guess` adds best guesses without asking; `report` marks them GUESS.

### Setup
- `setup` connects your own Spotify developer app (PKCE login, no client secret), YouTube Music and an optional Anthropic API key (stored in the macOS Keychain).
- YouTube Music request headers are read from the clipboard or a file, in either Chrome or Firefox layout.
