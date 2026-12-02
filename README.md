# StratMax

A free, local CS2 demo analysis program for teams. StratMax reads your `.dem` files once, stores them, and gives you
your team's numbers, habits, mistakes and replays on your own computer, with every number showing how many rounds
it rests on. It runs natively on Windows and opens in your browser.

**Not affiliated with Valve or FACEIT.** StratMax parses demos you have; it never downloads from HLTV.

## What it does
- **Overview:** your team's record, form, maps, players and the latest official match, plus alerts (too few demos
  for a benchmark or map, new demos in the inbox, things to set up).
- **Reports:** player and team stats, profiles, timings, habits (setups, stacks, executes, retakes), positioning and
  duels by area, movement, jump spots, economy and buy decisions, pressure situations, a mistake log with CS2
  console commands to jump to each moment.
- **Benchmarks:** grade players and the team against division presets and tier 1, and see the biggest gaps.
- **Replay:** a 2D round replay with player cards, view cones, utility, a timeline with every event, drawings,
  playlists for review sessions and GIF clips.
- **Heatmaps, round overlay and situation search:** where players die, stand and hold; many rounds at once at the
  same time in the round; find every round that looked like a sketched situation.
- **Strat board:** draw plays (players at times, grenades, notes), play them back, and find them in your demos.
- **Map editor:** name map areas, jump spots and low-contrast spots yourself.
- **Prospects and trials:** a watchlist, fit reports and trial reports for players you are considering.
- **AI:** an MCP server so Claude (Desktop or Code) can answer questions with StratMax's numbers.
- **Team notes:** private coaching notes that stay on your computer and are never sent to an AI unless you allow it.

## Install
Download `StratMax-Setup-<version>.exe` from the [Releases](../../releases) page and run it. It installs for your
Windows user (no admin rights), asks where your StratMax folder goes (demos, database, notes, settings), prepares
Python and the packages (internet needed once) and adds a StratMax shortcut. StratMax checks for a newer release
once a day and asks before installing it; updates never touch your StratMax folder.

Windows may warn about an unknown publisher: the installer is not code-signed yet.

## First steps
1. Open StratMax (one click; it opens in your browser and stops when you close its last tab).
2. **Setup and help > Benchmark presets:** NA ESEA divisions and tier 1 come with StratMax. For another region,
   make your own presets there (id, division, region, teams). Pick tier 1 scouting teams there too, if you want them.
3. **Setup and help > Your team:** name, region, divisions (picked from your region's presets) and your map pool in
   your order.
4. **Teams > Roster:** add your players, several at once, by Steam id or by a name seen in a demo.
5. **Setup and help > FACEIT key** (optional): paste your FACEIT API key; it is stored only in your StratMax
   folder's `.env`.
6. Put demos (`.dem`, or archives like `.zip`, `.rar`, `.7z`, `.gz`, `.zst`) in your inbox folder
   (`Downloads\cs2-demos` by default) and import them from **Demos and inbox**.

## From source
```
winget install astral-sh.uv
uv sync
uv run stratmax app          # the app in your browser
uv run stratmax              # the text menu
uv run pytest tests/unit     # tests
```
Build the installer with `uv run python scripts/build_installer.py` (needs Inno Setup 6). Releases are built by
GitHub Actions when a version tag (`v1.2.3`) is pushed. See `docs/ARCHITECTURE.md` and `docs/SETUP-WINDOWS.md`.

## Map files
Radar images, map data and nav meshes come from the [awpy](https://github.com/pnxenopoulos/awpy) project and are
downloaded on first use; they are not part of this repository.

## License
MIT, see [LICENSE](LICENSE).
