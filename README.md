# ytm2spotify

[![Tests](https://github.com/germanfred/ytm2spotify/actions/workflows/tests.yml/badge.svg)](https://github.com/germanfred/ytm2spotify/actions/workflows/tests.yml)

**Copy your YouTube Music playlists to Spotify from the command line, with Claude helping to find the right songs.**

Moving playlists between services usually goes wrong on the messy titles. YouTube is full of entries like `Coldplay - Yellow (Official Video) [4K]` or `yellow - coldplay live at glasto 2016`, and a plain search either finds nothing or finds the wrong version. ytm2spotify tidies those titles with Claude Haiku, scores every Spotify candidate on title, artist, duration and version, and asks Claude to settle the close calls. Anything it can't place goes into a report, so you can fix the stragglers by hand.

It's a "bring your own keys" tool: it runs on your computer, talks to your own accounts, and nothing passes through anyone else's server.

```text
$ ytm2spotify convert "Sunday Drive"
AI matching with claude-haiku-5-5.

[1/1] Sunday Drive
  48 songs
  matched 10/48...
  [17/48] ?? The Beatles - Hey Jude (live rehearsal, 1968)  ->  No Spotify results
  matched 20/48...
  ...
  Result: 47 matched, 1 need attention, 0 skipped
  Created Spotify playlist "Sunday Drive" - adding 47 songs...
  Done.

Summary: 1 playlist(s), 48 songs - 47 matched, 1 need attention, 0 skipped. 47 added to Spotify. (41s)
See what needs attention: ytm2spotify report
```

## Features

- **Convert one playlist or your whole library**, including Liked Music (into a playlist or straight into Spotify's Liked Songs).
- **AI-assisted matching.** Claude cleans up video titles and picks between near-identical results. It tells live, remix and acoustic versions apart from studio tracks.
- **Works without AI too.** With no API key it falls back to simpler rules, so more songs land in the report.
- **Safe to re-run.** Each song is looked up once and cached, however many playlists it appears in. Re-converting adds only new songs.
- **Resumes after interruptions.** Rate limits, a dropped connection or Ctrl+C lose nothing. Run the same command again and it carries on.
- **Dry runs and reports.** Preview the matches before touching Spotify, then export the problem songs as CSV.
- **Review the near misses.** `review` steps through songs that didn't match and asks about each best guess, including medleys found as separate songs. Approved songs go in their original place.
- **Skips the non-music.** Playlists of talks and tutorials are spotted and left out of `--all`.

## What you need

- **Python 3.10 or newer.** The `python3` that comes with macOS is often 3.9, so check with `python3 --version`. If it's older, `brew install python` gets a current one.
- **Spotify Premium**, plus a free developer app you register yourself (setup walks you through it). Spotify requires this for any tool that changes your playlists.
- **A YouTube Music account.**
- **An Anthropic API key** from [console.anthropic.com](https://console.anthropic.com). This is optional, but it improves matching a lot. Claude Haiku is cheap, and each song is only looked up once. The end of each run shows how many tokens it used.

It's developed and tested on macOS. It should also work on Linux and Windows, but the API key then goes in the `ANTHROPIC_API_KEY` environment variable rather than the Keychain.

## Install

The easiest way is [pipx](https://pipx.pypa.io), which puts `ytm2spotify` on your path without touching your system Python:

```bash
brew install pipx
pipx ensurepath
```

Then open a new terminal window and run:

```bash
git clone https://github.com/germanfred/ytm2spotify.git
pipx install ./ytm2spotify
```

To update later, run `git pull` in that folder, then `pipx install --force ./ytm2spotify`.

<details>
<summary>Prefer a virtual environment?</summary>

```bash
git clone https://github.com/germanfred/ytm2spotify.git
cd ytm2spotify
python3 -m venv .venv
source .venv/bin/activate
pip install .
```

You'll need to run `source .venv/bin/activate` in each new terminal window.
</details>

## Set up (about 10 minutes, once)

```bash
ytm2spotify setup
```

This walks you through three steps. You can re-run any one of them on its own later, for example `ytm2spotify setup youtube`.

1. **Spotify.** Register a private app at the [Spotify developer dashboard](https://developer.spotify.com/dashboard):
   - Choose **Create app**. Any name and description will do.
   - Set the redirect URI to exactly `http://127.0.0.1:8888/callback`. Spotify no longer accepts `localhost`.
   - Tick **Web API**, then save.
   - Copy the **Client ID** into the setup prompt. No client secret is needed. Your browser then opens so you can approve access.
2. **YouTube Music.** YouTube Music has no official playlist API, so the tool uses the well-known [ytmusicapi](https://github.com/sigma67/ytmusicapi) library and your browser session. Setup shows you how to copy the request headers from your browser's developer tools, then reads them straight from your clipboard (they're too long to paste at a Terminal prompt). The login lasts as long as you stay signed in to YouTube Music in that browser.
3. **AI (optional).** Paste your Anthropic API key. On a Mac it's stored in your Keychain.

Check that everything is connected:

```bash
ytm2spotify status
```

`ytm2spotify help setup` prints the full step-by-step guide.

## Usage

```bash
ytm2spotify list                                # your YouTube Music playlists
ytm2spotify convert "Sunday Drive"              # one playlist, by name, link or ID
ytm2spotify convert "Sunday Drive" --dry-run    # preview, without touching Spotify
ytm2spotify convert --all                       # pick from a numbered list
ytm2spotify convert --all --yes --include-liked # everything, including Liked Music
ytm2spotify report                              # songs that need your attention
ytm2spotify report --csv ~/Desktop/report.csv   # the same, as a spreadsheet
ytm2spotify review                              # approve best guesses one by one
```

`list` marks playlists that are mostly ordinary YouTube videos (talks, tutorials and so on) rather than music. `convert --all` leaves those out unless you add `--include-videos`, but you can still convert one by naming it. A partial playlist name works if it's unique. A `music.youtube.com` link works even for public playlists you don't own.

### Useful `convert` options

| Option | What it does |
| --- | --- |
| `--dry-run` | Match everything and show the results, but don't change Spotify |
| `--all` | Choose from all your playlists |
| `-y`, `--yes` | Don't ask, just convert |
| `--include-liked` | Include your Liked Music |
| `--exclude NAME` | With `--all`, leave out a playlist (repeat for more) |
| `--include-videos` | With `--all`, include playlists that are mostly ordinary videos |
| `--liked-to-library` | Put Liked Music into Spotify's Liked Songs instead of a playlist |
| `--prefix "YT: "` | Text to put before each new Spotify playlist name |
| `--public` | Make new playlists public (they're private by default) |
| `--fresh` | Rebuild the Spotify copy in the original order (same playlist and link), retrying earlier misses |
| `--escalate` | Ask Claude Sonnet for a second opinion on doubtful calls |
| `--no-ai` | Use simple matching rules only |
| `--model NAME` | Choose the Claude model (default `claude-haiku-5-5`) |
| `--retry-unmatched` | Have another go at songs that failed before |
| `--strict-versions` | Don't swap a missing live or edit version for the original recording |
| `--pace SECONDS` | Time between Spotify requests (default 1). Lower is faster but risks a Spotify ban |
| `--rematch-all` | Match every song again (after an upgrade, say) and rebuild the Spotify copy |
| `--accept-best-guess` | Add the best guess for songs that don't match; `report` marks them GUESS |
| `-v`, `--verbose` | Show every song as it's matched |

Every command has `--help`. `ytm2spotify help examples` shows more recipes.

## How matching works

1. **Tidy the title.** Official audio tracks (YouTube's "Topic" channels) already have clean metadata and are used as they are. Other titles go to Claude in batches of 20, which pulls out the artist, song and version, and spots non-songs such as podcasts.
2. **Search Spotify** by song and artist, and score each result on title, artist and duration, with a penalty for the wrong version.
3. **Decide.** A score of 0.90 or more is accepted straight away. Otherwise Claude sees the top five results and picks one, or says none fits, and needs at least 60% confidence. With `--escalate`, doubtful calls go to Claude Sonnet as well.

If the exact version isn't on Spotify (say a live video), the original recording by the same artist is used and `report` marks it VERSION. Covers by other people stay as misses.

Some songs simply aren't on Spotify, such as bootlegs, fan uploads and many live recordings. `ytm2spotify report` lists them with the best guess, where there is one. Run `ytm2spotify help matching` for the details.

## Privacy and your data

Everything stays on your computer, in `~/.ytm2spotify`. Set the `YTM2SPOTIFY_HOME` environment variable to keep it somewhere else.

| File | Contents |
| --- | --- |
| `config.json` | Spotify Client ID and YouTube login method |
| `spotify_token.json` | Your Spotify login, which refreshes itself |
| `ytmusic_auth.json` | Your YouTube Music login |
| `cache.sqlite` | Matches, converted playlists and progress |

The login files are readable only by you. To start afresh, delete the folder. To forget matches but keep your logins, delete `cache.sqlite`.

Song titles and artists are sent to Anthropic's API for matching. Nothing else about you is.

## Limits

- **Spotify Development Mode** allows up to five authorised users per app, and the app owner needs Premium. That's why each person registers their own app.
- **Big libraries.** Spotify bans apps that send too many requests, sometimes for a whole day. ytm2spotify paces itself (one request a second by default) and remembers searches, but a library of thousands of songs still takes a while. Converting a few playlists at a time works best.
- **Rate limits.** Spotify sometimes asks clients to slow down. Short pauses are handled automatically. For long ones, ytm2spotify stops, tells you how long Spotify asked for, and keeps everything done so far. Run the same command again later.
- **One-way sync.** Songs removed from a YouTube playlist aren't removed from Spotify.

## Troubleshooting

| Problem | Fix |
| --- | --- |
| `command not found: ytm2spotify` | Run `pipx ensurepath` and open a new terminal window |
| Spotify login says "INVALID_CLIENT: Invalid redirect URI" | The redirect URI in your Spotify app must be exactly `http://127.0.0.1:8888/callback` |
| `list` starts failing with an authentication error | Your YouTube Music session has expired. Run `ytm2spotify setup youtube` |
| The run stops with a rate-limit message | Wait for the time shown, then run the same command again |
| Lots of songs need attention | Add an API key with `ytm2spotify setup ai`, then run `convert --retry-unmatched` |

## Roadmap

- **v2.0.0:** a choice of AI provider. As well as Claude, support any OpenAI-compatible API, which covers ChatGPT, Gemini and local models through Ollama.

See [CHANGELOG.md](CHANGELOG.md) for what's in each release.

## Development

```bash
git clone https://github.com/germanfred/ytm2spotify.git
cd ytm2spotify
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[test]"
python -m pytest
```

The tests use fake versions of YouTube Music, Spotify and Claude, so they need no accounts or network access. Issues and pull requests are welcome.

## Licence

MIT. See [LICENSE](LICENSE). You're free to use, change and share it.

This project isn't affiliated with Spotify, YouTube, Google or Anthropic. It reads YouTube Music through the unofficial [ytmusicapi](https://github.com/sigma67/ytmusicapi) library, which may break if YouTube changes things.
