# Connecting StratMax to Claude on Windows

StratMax runs natively on Windows (decision D-018). Claude talks to it through MCP: Claude starts StratMax's MCP
server as a small background program and calls its tools (list of tools: `docs/MCP-TOOLS.md`).

## Claude Code (installed on this PC)

Easiest: open StratMax (double-click `StratMax.bat`) and choose **13 Connect StratMax to Claude Code**, or run:

```
uv run stratmax connect-claude
```

This runs Claude Code's own command for you, for your Windows user (all projects):

```
claude mcp add --scope user stratmax -- "<full path to uv.exe>" run --project "C:\path\to\StratMax" stratmax-mcp
```

`uv run stratmax connect-claude --print-only` shows the exact command with the full path to `uv.exe` without
changing anything. Then:

1. Restart Claude Code.
2. Type `/mcp` in Claude Code: `stratmax` should be listed as connected with its tools.
3. Ask, for example: *"Using StratMax, how did Foxtrot play CT side on Nuke? Include sample sizes."*

To remove it: `claude mcp remove stratmax --scope user`.

## Claude Desktop (not installed yet)

Install Claude Desktop and start it once (that creates its settings folder). Then put this in
`%APPDATA%\Claude\claude_desktop_config.json` (merge it with any servers already there). `uv run stratmax
connect-claude --print-only` prints it with the right path to `uv.exe` for this PC:

```json
{
  "mcpServers": {
    "stratmax": {
      "command": "C:\\Users\\<you>\\AppData\\Local\\Microsoft\\WinGet\\Packages\\astral-sh.uv_Microsoft.Winget.Source_8wekyb3d8bbwe\\uv.exe",
      "args": ["run", "--project", "C:\\path\\to\\StratMax", "stratmax-mcp"]
    }
  }
}
```

Fully quit Claude Desktop (from the tray icon, not just the window) and reopen it.

## If it does not show up

- Run the launch command yourself in a terminal: `uv run --project "C:\path\to\StratMax" stratmax-mcp`.
  Nothing prints and it waits: that is correct (it is waiting for Claude). Press Ctrl+C. An error message there is
  the real problem.
- Paths must be absolute (the host starts StratMax from its own folder with a short PATH).
- The server's own log is `data\logs\mcp.log`; Claude Desktop also keeps `%APPDATA%\Claude\logs\mcp-server-stratmax.log`.
- StratMax and Claude can be used at the same time as the StratMax window: every call opens the database only for a
  moment (decision D-004). If a call says the database is busy, ask again a few seconds later.

## What Claude sees

- Only summaries with sample sizes, never raw tick data. Lists are paged (`limit`, `offset`).
- No secrets. From Phase 3, team notes marked private are removed by a single privacy pass before anything is sent
  (`src/stratmax/privacy.py`); notes that are shared reach Claude's model provider like the rest of the conversation.
- Benchmark matches are left out unless Claude asks for them on purpose (`scope`).
