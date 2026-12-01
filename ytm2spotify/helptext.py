"""Long-form help shown by `ytm2spotify help` and `ytm2spotify help <topic>`."""

OVERVIEW = """\
ytm2spotify - copy your YouTube Music playlists to Spotify

It reads playlists from your YouTube Music account, finds each song on
Spotify (using AI to untangle messy video titles and settle close calls),
then creates matching playlists in your Spotify account.

QUICK START
  1. ytm2spotify setup               one-off: connect Spotify, YouTube Music and AI
  2. ytm2spotify list                see your YouTube Music playlists
  3. ytm2spotify convert "Road Trip" convert one playlist (name, URL or ID)
     ytm2spotify convert --all       convert all of them (you pick from a list first)
  4. ytm2spotify report              see which songs need your attention
  5. ytm2spotify review              approve best guesses for songs that missed

COMMANDS
  setup     Connect your accounts (run once; re-run any part to fix a login)
  list      Show your YouTube Music playlists and which are already converted
  convert   Convert one playlist, or all of them with --all
  report    Show unmatched songs and AI decisions for converted playlists
  review    Go through misses one by one and approve best guesses
  status    Show what's set up, plus cache and conversion totals
  help      This help, or help on a command or topic

MORE HELP
  ytm2spotify help <command>     e.g. ytm2spotify help convert
  ytm2spotify help setup         step-by-step account setup (start here)
  ytm2spotify help matching      how songs are matched, and what the AI does
  ytm2spotify help limits        Spotify limits, rate limiting and resuming
  ytm2spotify help files         where settings and the cache are kept
  ytm2spotify help examples      a handful of common recipes

Every command also accepts -h or --help.
"""

SETUP = """\
SETTING UP (about 10 minutes, once)

Run `ytm2spotify setup` and it walks you through all three parts below in
order. You can also run one part on its own, e.g. `ytm2spotify setup spotify`.

1. SPOTIFY  (ytm2spotify setup spotify)
   Spotify only lets apps talk to your account if they're registered, so you
   register your own private one. You need Spotify Premium for this.
     a. Go to https://developer.spotify.com/dashboard and log in.
     b. Click "Create app". Any name and description will do.
     c. Redirect URI: http://127.0.0.1:8888/callback   (exactly this, then "Add")
     d. Tick "Web API", agree to the terms and save.
     e. Open the app's Settings and copy the Client ID.
   The setup command asks for the Client ID, then opens your browser so you
   can log in and approve access. No client secret is needed.

2. YOUTUBE MUSIC  (ytm2spotify setup youtube)
   YouTube Music has no official playlist API, so this uses the well-known
   ytmusicapi library. The simplest login method copies your browser session:
     a. Open https://music.youtube.com in Chrome, Edge or Firefox, logged in.
     b. Open Developer Tools (Cmd+Option+I) and choose the Network tab.
     c. Click Library in YouTube Music. In the Network filter box type "browse".
     d. Click a POST request called "browse". Under Headers, find
        "Request Headers" and copy the whole block (in Chrome, right-click a
        header and use Copy all, or select it all and copy).
     e. Go back to Terminal and press Enter: setup reads the headers straight
        from your clipboard. (They're too long to paste at a prompt.) You can
        also save them in a text file and type its path instead.
   This login lasts as long as you stay logged in to YouTube Music in that
   browser (typically about two years). If `list` starts failing, re-run this.
   (Advanced: choose the OAuth method instead if you have a Google Cloud
   OAuth client of type "TVs and Limited Input devices".)

3. AI  (ytm2spotify setup ai)  - optional but recommended
   Paste an Anthropic API key from https://console.anthropic.com
   (Settings > API keys). On a Mac it's stored in your Keychain.
   Alternatively set the ANTHROPIC_API_KEY environment variable.
   Without a key the tool still works, using simpler matching rules, but
   more songs will end up in the "needs attention" pile.

Check everything with: ytm2spotify status
"""

MATCHING = """\
HOW MATCHING WORKS

1. Tidy the title.
   Songs YouTube Music lists as official audio ("Topic" tracks) already have
   a clean title and artist, so they're used as they are. Music videos and
   uploads ("Coldplay - Yellow (Official Video) [4K]") are sent to the AI in
   batches of 20 to pull out the artist, song and version (live, remix,
   acoustic and so on). It also spots non-songs like podcasts, which are
   skipped.

2. Search Spotify.
   It searches by song and artist, then scores each result on title
   similarity, artist similarity and duration, with a penalty when the
   version differs (a live recording is not the studio track).

3. Decide.
   Score 0.90 or more: accepted straight away, no AI needed ("exact").
   Otherwise the AI sees the top five results and picks one or says none.
   It needs 60% confidence for its pick to be accepted ("ai").
   With --escalate, low-confidence calls get a second opinion from the
   larger Sonnet model ("ai-escalated").
   Without AI (--no-ai or no key), a score of 0.78 or more is accepted
   ("fuzzy") and the rest are left unmatched.
   If the exact version isn't on Spotify (a live video, an extended mix),
   the original recording by the same artist is used ("version"). Covers
   by other people stay unmatched. --strict-versions turns this off.

Medleys: when a video is two or more songs one after another and the
medley isn't on Spotify as one track, the AI names the songs and each is
looked up separately. They're only added if you approve them in
`ytm2spotify review`, in the medley's place.

Anything not accepted is listed by `ytm2spotify report`, with the best guess,
so you can add it by hand in Spotify. Some songs simply aren't on Spotify
(bootlegs, fan uploads, some live recordings) and no amount of cleverness
will find them.

Matches are cached by YouTube video, so a song that appears in ten playlists
is only looked up once. Use --retry-unmatched to have another go at songs
that previously failed (for example after adding an AI key).

Models: Claude Haiku (claude-haiku-5-5) by default; change it with --model.
Escalation uses Claude Sonnet (claude-sonnet-5-5).
"""

LIMITS = """\
LIMITS, RATE LIMITING AND RESUMING

Spotify Development Mode (what your registered app runs in):
  - The app owner needs Spotify Premium.
  - Up to five Spotify users can be authorised, so this is a personal tool.
  - Search returns at most 10 results per query.
  - Requests are spaced out, one a second by default (change with --pace).
    Spotify can ban an app that sends too many for up to a day.
  - Searches are remembered for a month, so re-runs don't repeat them.
  - Requests are rate limited. When Spotify says "slow down", the tool waits
    and carries on by itself if the wait is short (up to 90 seconds).
    For longer waits it stops, tells you how long Spotify asked for, and
    keeps everything done so far.

Resuming:
  Just run the same command again. Matches are saved one by one and tracks
  added to Spotify are recorded batch by batch, so nothing is repeated.
  Ctrl+C is safe at any time.

Re-running later:
  Converting a playlist that's already been converted adds only the new
  songs to the existing Spotify playlist. If you deleted that Spotify
  playlist, a new one is created. Use --fresh to rebuild the existing copy
  (same playlist and link) in the original order; it also retries songs
  that didn't match before.
  Songs removed from the YouTube playlist are NOT removed from Spotify.

Big libraries:
  A playlist of 200 songs needs roughly 200-400 Spotify searches. Converting
  everything in one go may well hit the rate limit; converting a few
  playlists at a time, or simply re-running after the pause, works fine.
"""

FILES = """\
WHERE THINGS ARE KEPT

All in ~/.ytm2spotify (change with the YTM2SPOTIFY_HOME environment variable):
  config.json          Spotify Client ID and YouTube login method
  spotify_token.json   your Spotify login (refreshes itself)
  ytmusic_auth.json    your YouTube Music login
  cache.sqlite         matches, converted playlists and progress

The Anthropic API key is in your macOS Keychain (item "ytm2spotify-anthropic"),
unless you use the ANTHROPIC_API_KEY environment variable.

The login files are readable only by you. To start completely afresh, delete
the folder. To forget matches but keep logins, delete cache.sqlite.
"""

EXAMPLES = """\
EXAMPLES

  ytm2spotify list
      Your playlists, track counts, and which are already on Spotify.

  ytm2spotify convert "Sunday Drive"
      Convert one playlist by name (a partial name works if it's unique).

  ytm2spotify convert https://music.youtube.com/playlist?list=PLxxxxxxxx
      Convert by link - this also works for public playlists you don't own.

  ytm2spotify convert "Sunday Drive" --dry-run
      Match everything and show the results without touching Spotify.

  ytm2spotify convert --all
      Pick from a numbered list, then convert your choices.

  ytm2spotify convert --all --yes --include-liked
      Convert everything, including Liked Music, without asking.

  ytm2spotify convert --all --yes --exclude "Karaoke" --exclude "Work"
      Convert everything except those two. Playlists that are mostly
      ordinary videos rather than music are left out unless you add
      --include-videos.

  ytm2spotify convert --all --yes --include-liked --liked-to-library
      As above, but put Liked Music into Spotify's Liked Songs.

  ytm2spotify convert "Gym" --prefix "YT: " --escalate
      Spotify playlist called "YT: Gym", with Sonnet second opinions.

  ytm2spotify convert --all --yes --retry-unmatched
      After adding an AI key, have another go at earlier misses.

  ytm2spotify convert "Sunday Drive" --rematch-all
      Match every song again with the latest matching rules, then rebuild
      the Spotify copy in the original order.

  ytm2spotify convert "Sunday Drive" --fresh --accept-best-guess
      Rebuild, filling misses with the best guess where there is one.
      `ytm2spotify report` lists those as GUESS so you can check them.

  ytm2spotify report "Sunday Drive" --csv ~/Desktop/sunday.csv
      Songs needing attention, also saved as a spreadsheet.
"""

TOPICS = {
    "setup-guide": SETUP,
    "matching": MATCHING,
    "limits": LIMITS,
    "files": FILES,
    "examples": EXAMPLES,
}
