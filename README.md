# StratMax

A free, local CS2 demo analysis program for teams. StratMax reads your `.dem` files once, stores them, and gives you
your team's numbers, habits, mistakes and replays on your own computer, with every number showing how many rounds
it rests on. Prepare for your next opponent, review your own rounds in 2D, and ask an AI about your demos. It runs
natively on Windows and opens in your browser.

**Not affiliated with Valve or FACEIT.** StratMax parses demos you have; it never downloads from HLTV.

## What it does
- **Home:** what's new, your next match, your team's record, maps and players for all time or one ESEA season, and
  the next thing to set up.
- **Demos:** import files or whole folders in the background, see which of your FACEIT league matches have no stored
  demo, and open a match report with the score flow, swing rounds, buys and flagged moments. Saves as PDF.
- **My Team:** player cards with the roles StratMax sees them play, a performance chart, the match history, economy
  and pressure reports.
- **Match prep:** both teams' map pools side by side and a Bo1 or Bo3 veto walkthrough, with suggested bans and picks
  and the numbers behind them.
- **Opponents:** every team you met, their FACEIT roster and map records, their habits, and the plays they repeat
  (positions, utility, bomb site) with win rates and example rounds.
- **Player reports:** player and team stats, profiles, timings, habits (setups, stacks, executes, retakes), positioning and
  duels by area, movement, jump spots, economy and buy decisions, pressure situations, a mistake log with CS2
  console commands to jump to each moment.
- **Benchmarks:** grade players and the team against division presets and tier 1, see the biggest gaps, and rank your
  players on leaderboards among a division's players.
- **Replay:** a 2D round replay with player cards, view cones, utility, a timeline with every event, drawings,
  playlists for review sessions and GIF clips.
- **Heatmaps, round overlay and situation search:** where players die, stand and hold; many rounds at once at the
  same time in the round; find every round that looked like a sketched situation.
- **Utility finder:** every smoke, molotov, flash and HE from throw to landing, with repeated throws grouped, their
  round win rate, and a jump to the throw in the replay.
- **Strat board:** draw plays (players at times, grenades, notes), play them back, and find them in your demos.
- **Map editor:** draw and name map areas (per floor on maps like Nuke), jump spots and low-contrast spots, and share
  your zones with a teammate as a file.
- **Prospects and trials:** a watchlist, fit reports and trial reports for players you are considering.
- **Ask StratMax:** a built-in chat that answers from your demos, with tables, GIF clips and PDFs. Use your own API
  key (Claude, OpenAI, Gemini, OpenRouter, Mistral, xAI, DeepSeek, Groq; billed by that provider) or a free local
  model in Ollama or LM Studio.
- **MCP server:** connect Claude Desktop or Claude Code and ask with StratMax's numbers there.
- **Team notes:** private coaching notes that stay on your computer and are never sent to an AI unless you allow it.

## Install
Download `StratMax-Setup-<version>.exe` from the [Releases](../../releases) page and run it. It installs for your
Windows user (no admin rights), asks where your StratMax folder goes (demos, database, notes, settings), prepares
Python and the packages (internet needed once) and adds a StratMax shortcut. StratMax checks for a newer release
once a day and asks before installing it; updates never touch your StratMax folder.

Windows may warn about an unknown publisher: the installer is not code-signed yet.

## First steps
1. Open StratMax (one click; it opens in your browser and stops when you close its last tab).
2. **Benchmarks > Setup steps:** NA ESEA divisions and tier 1 come with StratMax. For another region,
   make your own presets there (id, division, region, teams). Pick tier 1 scouting teams there too, if you want them.
3. **Settings > Your team:** name, region, divisions (picked from your region's presets) and your map pool in
   your order.
4. **My Team:** add your players with the + card, several at once, by Steam id or by a name seen in a
   demo. Each player gets a card with their Steam avatar, stats, status and role.
5. **Settings > Connections** (optional): Steam, FACEIT, Leetify and AI keys, each with a status light; they are stored
   only in your StratMax folder's `.env`. Steam avatars work without a key.
6. Put demos (`.dem`, or archives like `.zip`, `.rar`, `.7z`, `.gz`, `.zst`) in your inbox folder
   (`Downloads\cs2-demos` by default) and import them from **Home** or **Demos**, or press **Import** there. StratMax
   keeps its own compressed copy and **removes the original file once every demo in it is stored**, so keep a copy
   elsewhere if you want the original.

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
