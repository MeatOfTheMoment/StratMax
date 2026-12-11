"""The built-in AI chat (Phase 10, D-133): ask StratMax questions through any major AI or a local model.

`config.py` reads `config/ai.yaml`, `tools.py` serves the MCP server's own tools in-process, `engine.py` runs one
question, and `providers/` holds one small connector per kind of AI. Keys stay in `.env`; nothing here logs a key,
a question or an answer.
"""
