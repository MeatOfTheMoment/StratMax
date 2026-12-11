"""Phase 10 (D-133): the built-in AI chat against fake providers (no network, no key, no Claude Code)."""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from starlette.testclient import TestClient

from stratmax.chat import service as AI
from stratmax.chat.config import Limits, ProviderConfig, cost_usd, load_ai
from stratmax.chat.engine import Chat, cost_note
from stratmax.chat.providers import Answer, ProviderError
from stratmax.chat.providers.anthropic_api import AnthropicProvider
from stratmax.chat.providers.claude_code import ClaudeCodeProvider
from stratmax.chat.providers.openai_compat import OpenAICompatProvider
from stratmax.chat.tools import ToolBox
from stratmax.services.core import App
from stratmax.settings.loader import load_settings
from stratmax.storage import catalog

ROOT = Path(__file__).resolve().parents[2]
SECRET = "sk-test-NEVER-SHOWN-0123456789abcdef"


@pytest.fixture
def app(tmp_path, monkeypatch):
    root = tmp_path / "proj with space"  # a copy of config/, and its own .env: never the real ones
    shutil.copytree(ROOT / "config", root / "config", ignore=shutil.ignore_patterns("__pycache__"))
    monkeypatch.setenv("STRATMAX_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("STRATMAX_TEAM_FILE", str(ROOT / "tests" / "fixtures" / "my_team.yaml"))
    monkeypatch.setenv("STRATMAX_HOME", str(root))
    for k in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    (root / "pyproject.toml").write_text("", encoding="utf-8")
    a = App(load_settings(root))
    a.layout.ensure()
    catalog.migrate(a.layout)
    return a


def test_config_loads_every_provider(app):
    cfg = load_ai(app.settings.config_dir)
    assert {"claude_subscription", "claude_api", "openai", "gemini", "ollama", "lmstudio"} <= set(cfg.providers)
    assert cfg.providers["ollama"].billing == "local" and not cfg.providers["ollama"].needs_key
    assert cfg.providers["claude_api"].key_env == "ANTHROPIC_API_KEY"
    p = cfg.providers["claude_api"]
    assert cost_usd(p, "claude-opus-5-5", 1_000_000, 100_000) == pytest.approx(6.0)
    assert cost_usd(p, "unknown-model", 10, 10) is None
    assert cost_usd(cfg.providers["ollama"], "x", 10, 10) is None


async def _tools(app):
    async with ToolBox() as tb:
        names = tb.names()
        ok = await tb.call("get_glossary", {})
        missing = await tb.call("no_such_tool", {})
        return tb.specs, names, ok, missing


def test_toolbox_serves_the_mcp_tools(app):
    specs, names, ok, missing = asyncio.run(_tools(app))
    assert {"get_roster", "get_team_habits", "tag_match"} <= names and len(specs) > 50
    ro = {s.name: s.read_only for s in specs}
    assert ro["get_roster"] and not ro["tag_match"]  # changes data: the chat leaves it out
    assert not ok.is_error and "sm_rating" in ok.text
    assert missing.is_error


class FakeTools:
    """A tool box with two tools; it records the calls."""

    def __init__(self):
        self.specs = [NS(name="get_roster", description="d", schema={"type": "object"}, read_only=True)]
        self.calls = []

    def names(self):
        return {s.name for s in self.specs}

    async def call(self, name, args):
        self.calls.append((name, args))
        if name != "get_roster":
            return NS(text="there is no tool called x", is_error=True)
        return NS(text=json.dumps({"roster": ["Alpha"], "sample": {"rounds": 120}}), is_error=False)


def _block(kind, **kw):
    return NS(type=kind, **kw)


def _resp(content, stop, i=100, o=20):
    return NS(content=content, stop_reason=stop, usage=NS(input_tokens=i, output_tokens=o))


class FakeAnthropic:
    def __init__(self, script):
        self.script, self.seen = list(script), []
        self.messages = NS(create=self._create)
        self.beta = NS(messages=NS(create=self._create))

    async def _create(self, **kw):
        self.seen.append(json.loads(json.dumps(kw, default=lambda o: o.__dict__)))
        return self.script.pop(0)


def _anthropic(app, script, max_tools=25):
    cfg = load_ai(app.settings.config_dir).providers["claude_api"]
    fake = FakeAnthropic(script)
    return AnthropicProvider(cfg, "claude-opus-5-5", Limits(max_tool_calls=max_tools), "SYSTEM", client=fake), fake


def test_anthropic_loop_routes_tool_calls_and_errors(app):
    prov, fake = _anthropic(
        app,
        [
            _resp(
                [
                    _block("tool_use", id="t1", name="get_roster", input={}),
                    _block("tool_use", id="t2", name="x", input={}),
                ],
                "tool_use",
            ),
            _resp([_block("text", text="Your roster has Alpha (120 rounds).")], "end_turn"),
        ],
    )
    tools, events = FakeTools(), []
    ans = asyncio.run(prov.ask("who is on my roster?", tools, events.append))
    assert ans.text.startswith("Your roster") and [c["name"] for c in ans.tool_calls] == ["get_roster", "x"]
    assert [c["error"] for c in ans.tool_calls] == [False, True]
    results = fake.seen[1]["messages"][-1]["content"]  # both results in one user message
    assert [r["is_error"] for r in results] == [False, True]
    assert fake.seen[0]["system"] == "SYSTEM" and fake.seen[0]["tools"][0]["name"] == "get_roster"
    assert ans.input_tokens == 200 and ans.cost_usd == pytest.approx((200 * 4 + 40 * 20) / 1e6)
    assert [e["type"] for e in events] == ["tool", "tool", "text"]


def test_anthropic_tool_call_limit_stops_a_runaway_loop(app):
    loop = [_resp([_block("tool_use", id=f"t{i}", name="get_roster", input={})], "tool_use") for i in range(3)]
    prov, fake = _anthropic(app, [*loop, _resp([_block("text", text="Partial answer.")], "end_turn")], max_tools=2)
    ans = asyncio.run(prov.ask("q", FakeTools(), lambda _e: None))
    assert len(ans.tool_calls) == 2 and "limit of 2 tool calls" in ans.stopped
    assert fake.seen[-1]["tool_choice"] == {"type": "none"}  # the last request lets the model only answer
    assert ans.text == "Partial answer."


def _oa_resp(content=None, calls=None, finish="stop"):
    msg = NS(content=content, tool_calls=calls)
    return NS(choices=[NS(message=msg, finish_reason=finish)], usage=NS(prompt_tokens=50, completion_tokens=10))


class FakeOpenAI:
    def __init__(self, script):
        self.script, self.seen = list(script), []
        self.chat = NS(completions=NS(create=self._create))

    async def _create(self, **kw):
        self.seen.append(json.loads(json.dumps(kw)))
        return self.script.pop(0)


def test_openai_compatible_loop_and_bad_arguments(app):
    cfg = load_ai(app.settings.config_dir).providers["ollama"]
    call = lambda i, args: NS(id=i, function=NS(name="get_roster", arguments=args))  # noqa: E731
    fake = FakeOpenAI(
        [
            _oa_resp(calls=[call("c1", "{}"), call("c2", "{not json")], finish="tool_calls"),
            _oa_resp(content="Alpha is on the roster."),
        ]
    )
    prov = OpenAICompatProvider(cfg, "qwen3", Limits(), "SYSTEM", client=fake)
    tools = FakeTools()
    ans = asyncio.run(prov.ask("roster?", tools, lambda _e: None))
    assert ans.text == "Alpha is on the roster." and ans.billing == "local" and ans.cost_usd is None
    assert tools.calls == [("get_roster", {})]  # the bad JSON never reached a tool
    sent = fake.seen[1]["messages"]
    assert sent[0] == {"role": "system", "content": "SYSTEM"}
    assert [m["role"] for m in sent[-2:]] == ["tool", "tool"] and "not valid JSON" in sent[-1]["content"]
    with pytest.raises(ProviderError, match="pick a model"):
        asyncio.run(OpenAICompatProvider(cfg, "", Limits(), "S", client=fake).ask("q", tools, lambda _e: None))


def test_keys_come_from_env_and_never_reach_logs_or_answers(app, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(ProviderError, match="ANTHROPIC_API_KEY"):
        _anthropic(app, [])[0].__class__(
            load_ai(app.settings.config_dir).providers["claude_api"], "claude-opus-5-5", Limits(), "S"
        ).client()
    monkeypatch.setenv("ANTHROPIC_API_KEY", SECRET)
    fake = FakeAnthropic([_resp([_block("text", text="hello")], "end_turn")])
    monkeypatch.setattr(AnthropicProvider, "client", lambda self: fake)
    res = Chat(app).ask("hi", "claude_api")
    assert res["text"] == "hello" and res["cost_note"].startswith("about $")
    assert SECRET not in caplog.text and SECRET not in json.dumps(res) and SECRET not in json.dumps(fake.seen)
    assert "hi" not in [r.getMessage() for r in caplog.records]  # the question is never logged


def test_cost_notes():
    assert cost_note(Answer(text="", billing="plan", input_tokens=10, output_tokens=2)).startswith(
        "on your Claude plan"
    )
    assert cost_note(Answer(text="", billing="local")).startswith("free, local")
    assert "no price" in cost_note(Answer(text="", billing="api"))
    assert cost_note(Answer(text="", billing="api", cost_usd=0.0123)).startswith("about $0.0123")


def test_claude_plan_option_uses_only_stratmax_and_no_api_key(app):
    cfg = ProviderConfig(id="c", label="Claude", kind="claude_code", billing="plan")
    prov = ClaudeCodeProvider(cfg, "default", Limits(max_tool_calls=5), "SYSTEM", app)
    o = prov.options(FakeTools())
    assert o.tools == [] and o.strict_mcp_config and o.setting_sources == []
    assert o.allowed_tools == ["mcp__stratmax__get_roster"] and o.permission_mode == "dontAsk"
    assert o.env["ANTHROPIC_API_KEY"] == "" and o.model is None and o.max_turns == 7
    assert list(o.mcp_servers) == ["stratmax"] and o.system_prompt == "SYSTEM"


def test_ask_endpoints(app, monkeypatch):
    from stratmax.chat.providers import claude_code
    from stratmax.review.server import make_app

    monkeypatch.setattr(claude_code, "sign_in_status", lambda: {"installed": True, "signed_in": False})
    AI._chats.clear()
    c = TestClient(make_app(app, token="tok"), base_url="http://127.0.0.1")
    h = {"x-stratmax-token": "tok"}
    prov = {p["id"]: p for p in c.get("/api/ai/providers").json()["providers"]}
    assert not prov["claude_subscription"]["ready"] and prov["claude_api"]["key_set"] is False
    assert prov["ollama"]["ready"] and prov["ollama"]["key_set"] is None
    assert c.post("/api/ai/key", json={"provider": "claude_api", "key": SECRET}).status_code == 403
    r = c.post("/api/ai/key", json={"provider": "claude_api", "key": SECRET}, headers=h)
    assert r.json() == {"provider": "claude_api", "key_set": True} and SECRET not in r.text
    assert SECRET in (app.settings.home / ".env").read_text(encoding="utf-8")
    assert c.get("/api/ai/providers").json()["providers"][1]["key_set"] is True
    assert c.post("/api/ai/key", json={"provider": "claude_api", "key": "short"}, headers=h).status_code == 400
    assert c.post("/api/ai/key", json={"provider": "ollama", "key": SECRET}, headers=h).status_code == 400
    job = c.post("/api/ai/ask", json={"question": "", "provider": "ollama"}, headers=h).json()["job"]
    for _ in range(50):
        s = c.get(f"/api/ai/ask/{job}").json()
        if s["state"] != "running":
            break
    assert s["state"] == "error" and "ask a question" in s["error"]
    assert c.get("/api/ai/ask/nope").status_code == 404
    c.post("/api/ai/key", json={"provider": "claude_api", "key": ""}, headers=h)
    assert SECRET not in (app.settings.home / ".env").read_text(encoding="utf-8")


def test_a_kept_conversation_continues_after_a_restart(app):
    """The page sends earlier questions and answers back when StratMax no longer has the conversation."""
    fake = FakeAnthropic([_resp([_block("text", text="Still Nuke.")], "end_turn")])
    chat = Chat(app)
    c = chat.conversation("abc123", "claude_api", None, [("Most played map?", "Nuke, 11 matches.")], None)
    c.provider._client = fake
    res = chat.ask("And the win rate there?", "claude_api", conversation="abc123")
    assert res["conversation"] == "abc123" and res["resume"] is None
    sent = fake.seen[0]["messages"]
    assert [m["role"] for m in sent] == ["user", "assistant", "user"] and sent[1]["content"] == "Nuke, 11 matches."
    # the same id again: the conversation StratMax has now, the history is not added twice
    assert chat.conversation("abc123", "claude_api", None, [("x", "y")]) is c


def test_clean_history_is_bounded():
    from stratmax.chat.engine import MAX_HISTORY, clean_history

    raw = [{"q": f"q{i}", "a": "a" * 9000} for i in range(30)] + [{"q": ""}, "junk", {"a": "no question"}]
    out = clean_history(raw)
    assert len(out) <= MAX_HISTORY and all(len(a) <= 6000 for _q, a in out)
    assert clean_history(None) == []


def test_claude_plan_falls_back_to_text_when_the_session_is_gone(app, monkeypatch):
    cfg = ProviderConfig(id="c", label="Claude", kind="claude_code", billing="plan")
    prov = ClaudeCodeProvider(cfg, "default", Limits(), "SYSTEM", app)
    prov.seed([("Most played map?", "Nuke.")], "old-session")
    seen = []

    async def run(question, _tb, _ev):
        seen.append((prov.session_id, question))
        if prov.session_id == "old-session":
            return Answer(text="", billing="plan", stopped="Claude Code stopped: no conversation found")
        prov.session_id = "new-session"
        return Answer(text="ok", billing="plan")

    monkeypatch.setattr(prov, "_run", run)
    ans = asyncio.run(prov.ask("And the win rate?", FakeTools(), lambda _e: None))
    assert ans.text == "ok" and prov.resume_token() == "new-session"
    assert seen[0] == ("old-session", "And the win rate?")
    assert seen[1][0] is None and "Most played map?" in seen[1][1] and seen[1][1].endswith("And the win rate?")


def test_next_match_tools_need_the_faceit_key(app, monkeypatch):
    monkeypatch.delenv("FACEIT_API_KEY", raising=False)

    async def go():
        async with ToolBox() as tb:
            return tb.names(), await tb.call("get_next_match", {})

    names, res = asyncio.run(go())
    assert {"get_next_match", "get_faceit_team"} <= names
    assert res.is_error and "FACEIT key" in res.text


def test_memory_notes_reach_new_chats_only_when_switched_on(app):
    from stratmax.chat import memory as MEM
    from stratmax.chat.engine import system_prompt

    assert MEM.block(app) == "" and MEM.load(app) == []
    a = MEM.add(app, "Comets prep", "- ban Dust2\n- prep Ancient retakes", "abc")
    b = MEM.add(app, "", "Old note")
    assert b["title"] == "Old note" and MEM.path(app).is_file()
    assert "ban Dust2" in system_prompt(app) and "check numbers against the tools" in system_prompt(app)
    MEM.update(app, a["id"], enabled=False)
    assert "ban Dust2" not in system_prompt(app) and "Old note" in system_prompt(app)
    MEM.update(app, b["id"], text="Newer note")
    MEM.delete(app, b["id"])
    assert [m["id"] for m in MEM.load(app)] == [a["id"]] and MEM.block(app) == ""
    with pytest.raises(ProviderError):
        MEM.add(app, "t", "   ")
    assert MEM.parse_summary("Title: **Comets prep**\n- ban Dust2") == ("Comets prep", "- ban Dust2")
    assert MEM.parse_summary("- just a note") == ("", "- just a note")


def test_memory_summary_asks_without_tools(app, monkeypatch):
    from stratmax.chat import memory as MEM

    fake = FakeAnthropic([_resp([_block("text", text="Title: Comets prep\n- ban Dust2")], "end_turn")])
    monkeypatch.setenv("ANTHROPIC_API_KEY", SECRET)
    monkeypatch.setattr(AnthropicProvider, "client", lambda self: fake)
    d = MEM.summarize(app, Chat(app), [("Who next?", "Comets tonight.")], "claude_api", None)
    assert d["title"] == "Comets prep" and d["text"] == "- ban Dust2"
    sent = fake.seen[0]
    assert "tools" not in sent and "tool_choice" not in sent and "Comets tonight." in sent["messages"][0]["content"]
    with pytest.raises(ProviderError, match="no answers"):
        MEM.summarize(app, Chat(app), [], "claude_api", None)


def test_memory_endpoints(app, monkeypatch):
    from stratmax.review.server import make_app

    c = TestClient(make_app(app, token="tok"), base_url="http://127.0.0.1")
    h = {"x-stratmax-token": "tok"}
    assert c.post("/api/ai/memory/add", json={"title": "t", "text": "x"}).status_code == 403
    m = c.post("/api/ai/memory/add", json={"title": "Comets prep", "text": "- ban Dust2"}, headers=h).json()
    assert c.get("/api/ai/memory").json()["memories"][0]["id"] == m["id"]
    c.post("/api/ai/memory/update", json={"id": m["id"], "enabled": False}, headers=h)
    assert c.get("/api/ai/memory").json()["memories"][0]["enabled"] is False
    assert c.post("/api/ai/memory/update", json={"id": "nope", "enabled": True}, headers=h).status_code == 400
    c.post("/api/ai/memory/delete", json={"id": m["id"]}, headers=h)
    assert c.get("/api/ai/memory").json()["memories"] == []


def test_pages_hear_when_the_code_changed_since_the_start(app, monkeypatch):
    from stratmax.review import lifecycle as LC
    from stratmax.review.server import make_app

    monkeypatch.setattr(LC, "code_stamp", lambda: 1000.0)
    c = TestClient(make_app(app, token="tok"), base_url="http://127.0.0.1")
    assert c.get("/api/code").json() == {"stale": False}
    monkeypatch.setattr(LC, "code_stamp", lambda: 1100.0)  # an update wrote newer files
    assert c.get("/api/code").json() == {"stale": True}


def test_documents_are_safe_new_files(app, monkeypatch):
    from stratmax.services import documents as D

    page = D.to_html("Veto <sheet>", "## A\n- **x**\n\n<script>x()</script>\n\n[ok](https://a.b) [no](javascript:x())")
    assert "<script>" not in page and "&lt;script&gt;" in page and "Veto &lt;sheet&gt;" in page
    assert 'href="https://a.b"' in page and 'href="javascript' not in page
    assert D.file_stem('a/b\\c:"*?<>|') == "a b c" and D.file_stem("///") == "StratMax document"
    monkeypatch.setattr(D, "edge", lambda: None)  # no Edge: the page is kept as HTML
    one = D.make_document(app, "Prep", "- a")
    two = D.make_document(app, "Prep", "- b")
    assert one["kind"] == "html" and one["file"] != two["file"]  # never overwrites
    assert D.path_of(app, one["file"]) is not None and D.path_of(app, "../secret.pdf") is None
    with pytest.raises(ValueError):
        D.make_document(app, "", "x")


def test_documents_embed_stratmax_clips_only(app):
    """D-145: ![caption](clip:NAME.gif) embeds a clip of data/exports/clips; nothing else becomes an image."""
    from stratmax.services import documents as D
    from stratmax.services.clips import folder

    folder(app).mkdir(parents=True, exist_ok=True)
    (folder(app) / "m_1_r3_0-20s_upper.gif").write_bytes(b"GIF89a-test")
    md = "![Round 3 <b>x</b>](clip:m_1_r3_0-20s_upper.gif) ![web](https://evil.example/a.png) ![gone](clip:no.gif)"
    page = D.to_html("T", md, clip=lambda n: D.clip_data(app, n))
    assert page.count("<img ") == 1 and 'src="data:image/gif;base64,' in page and "evil.example" not in page
    assert "Round 3 &lt;b&gt;x&lt;/b&gt;" in page and "no such clip" in page and "img-src data:" in page
    assert D.clip_data(app, "../stratmax.duckdb") is None and D.clip_data(app, "no.gif") is None


def test_the_chat_may_use_make_document_but_no_other_writing_tool(app):
    seen = {}

    class Spy:
        cfg = ProviderConfig(id="s", label="S", kind="openai", billing="local")

        async def ask(self, q, tb, ev):
            seen["names"] = {s.name for s in tb.specs}
            from stratmax.services.clips import folder as clips
            from stratmax.services.documents import folder

            folder(app).mkdir(parents=True, exist_ok=True)
            (folder(app) / "Made 2026.pdf").write_bytes(b"%PDF-")
            clips(app).mkdir(parents=True, exist_ok=True)
            (clips(app) / "m_1_r3_0-20s_upper.gif").write_bytes(b"GIF89a")
            return Answer(text="done", billing="local")

        def resume_token(self):
            return None

    chat = Chat(app)
    chat.conversation("x1", "ollama", "m").provider = Spy()
    res = chat.ask("make a pdf", "ollama", conversation="x1")
    assert (
        "make_document" in seen["names"] and "tag_match" not in seen["names"] and "add_team_note" not in seen["names"]
    )
    assert res["files"] == ["Made 2026.pdf"]
    assert "make_replay_clip" in seen["names"] and res["clips"] == ["m_1_r3_0-20s_upper.gif"]  # D-145


def test_document_endpoints(app):
    from stratmax.review.server import make_app
    from stratmax.services.documents import folder

    folder(app).mkdir(parents=True, exist_ok=True)
    (folder(app) / "Prep 2026.pdf").write_bytes(b"%PDF-1.4")
    c = TestClient(make_app(app, token="tok"), base_url="http://127.0.0.1")
    r = c.get("/api/ai/file/Prep 2026.pdf")
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    assert c.get("/api/ai/file/..%2Fstratmax.duckdb").status_code == 404
    assert c.post("/api/ai/file-reveal", json={"name": "Prep 2026.pdf"}).status_code == 403


def test_tool_results_go_compact_and_a_long_one_stays_valid_json():
    """D-148: compact JSON; a result over the limit is shortened by list items and says what was left out."""
    from stratmax.chat.tools import fit_text

    small = {"a": [1, 2], "b": {"c": "x"}}
    assert fit_text(json.dumps(small, indent=2), 1000) == '{"a":[1,2],"b":{"c":"x"}}'
    big = {"sample": {"rounds": 300}, "rounds": [{"round": i, "why": "w" * 40} for i in range(300)], "few": [1, 2]}
    out = fit_text(json.dumps(big, indent=2), 2000)
    assert len(out) <= 2000
    d = json.loads(out)  # still valid JSON
    assert d["sample"] == {"rounds": 300} and d["few"] == [1, 2]
    assert d["rounds"][0]["round"] == 0 and len(d["rounds"]) < 300  # the first items are kept
    assert d["_cut"]["lists_shortened"]["rounds"] == f"first {len(d['rounds'])} of 300 items"
    assert "ask for less" in d["_cut"]["why"]
    # nothing to shorten: a short valid note instead of broken JSON
    assert json.loads(fit_text(json.dumps({"text": "x" * 5000}), 300))["_cut"].startswith("the result had")
    # plain text is cut with a note
    assert fit_text("y" * 50, 10).startswith("y" * 10 + "\n[cut:")
