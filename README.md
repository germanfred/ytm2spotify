# ytm2spotify

Copy your YouTube Music playlists to Spotify from the Mac Terminal. Convert one playlist, or your whole library, with AI (Claude Haiku) tidying messy video titles and settling close calls.

## Install

You need Python 3.10 or newer. The `python3` that comes with macOS is usually 3.9, so check first:

```bash
python3 --version
```

If it's older than 3.10, install a current Python with [Homebrew](https://brew.sh):

```bash
brew install python
```

**Recommended: install with pipx**, so `ytm2spotify` works from any Terminal window:

```bash
brew install pipx
pipx ensurepath          # then open a new Terminal window
pipx install ~/Temp/ytm2spotify
```

After changing the code, run `pipx install --force ~/Temp/ytm2spotify` to update it.

**Alternative: a virtual environment** (you'll need to activate it in each new Terminal window):

```bash
cd ~/Temp/ytm2spotify
python3 -m venv .venv
source .venv/bin/activate
pip install .
```

## First run

```bash
ytm2spotify help          # overview of everything
ytm2spotify help setup    # step-by-step account setup
ytm2spotify setup         # connect Spotify, YouTube Music and AI
ytm2spotify status        # check it's all connected
```

You'll need:

- **Spotify Premium**, plus a free app registered at <https://developer.spotify.com/dashboard> with the redirect URI `http://127.0.0.1:8888/callback`. Spotify requires this for any tool that changes your playlists.
- **Your YouTube Music login**, copied from your browser's developer tools. The setup command walks you through it.
- **An Anthropic API key** from <https://console.anthropic.com>. This is optional but improves matching a lot. On a Mac it's stored in your Keychain.

## Everyday use

```bash
ytm2spotify list                                # your YouTube Music playlists
ytm2spotify convert "Sunday Drive"              # one playlist (name, link or ID)
ytm2spotify convert "Sunday Drive" --dry-run    # preview without touching Spotify
ytm2spotify convert --all                       # choose from your library
ytm2spotify convert --all --yes --include-liked # everything, including Liked Music
ytm2spotify report                              # songs that need your attention
ytm2spotify report --csv ~/Desktop/report.csv   # the same, as a spreadsheet
```

Every command has `--help`. See `ytm2spotify help examples` for more recipes.

## Good to know

- **It's safe to re-run.** Matches are cached, so a song is only looked up once, however many playlists it's in. Re-converting a playlist adds only the songs that are new since last time.
- **It resumes.** If Spotify rate-limits you, you lose your connection or you press Ctrl+C, run the same command again and it carries on where it stopped.
- **Some songs won't be found.** Bootlegs, fan uploads and some live recordings simply aren't on Spotify. `ytm2spotify report` lists them, with the best guess where there is one.
- **It's a personal tool.** Spotify's Development Mode allows up to five authorised users per app.
- **Settings live in `~/.ytm2spotify`.** Run `ytm2spotify help files` for details.

## Tests

```bash
pip install pytest
python -m pytest
```

The tests use fake versions of YouTube Music, Spotify and the AI, so they need no accounts or network access.

## Licence

MIT - see [LICENSE](LICENSE). Free to use, change and share.

This project isn't affiliated with Spotify, YouTube or Google. It uses the unofficial [ytmusicapi](https://github.com/sigma67/ytmusicapi) library to read YouTube Music.
