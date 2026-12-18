"""Voice: Scribe, cleanup through the one-shot call, the quote post (SPEC section 5)."""

import json
import sqlite3

import httpx
import pytest
from conftest import FIXTURES, records, turn_env
from televibe import Engine
from tgkit import FakeBot, bot_message, reaction, user_message

from telegrind.agent import Agent, make_provider
from telegrind.app import NO_TRANSCRIPT_TEXT, App
from telegrind.config import Config
from telegrind.facts import Facts, FactsUnavailable
from telegrind.keyterms import filter_terms
from telegrind.layout import Layout
from telegrind.voice import MAX_SECONDS, PREFIX, VoiceJobs, chunks, quote

RAW = "четыре пятьсот такси вчера ну вечером"
QUESTION_RAW = "сколько я потратил на такси в сентябре"


def test_filter_terms():
    """REQ-VOICE-3: under 50 chars, at most 5 words, no <>{}[]\\, deduped case-insensitively, at most 100."""
    terms = ["такси", "Такси", "a b c d e f", "x" * 50, "bad<term>", "Kaspi", *[f"t{i}" for i in range(200)]]
    out = filter_terms(terms)
    assert out[:2] == ["такси", "Kaspi"] and len(out) == 100 and "a b c d e f" not in out and "bad<term>" not in out


def test_chunks_and_quote():
    """REQ-VOICE-6: prefix, split between paragraphs then words at 4096 UTF-16 units, folded quote above 500."""
    assert chunks("короткий") == [PREFIX + "короткий"]
    parts = chunks("а" * 5000)
    assert (
        len(parts) == 2 and all(len(p.encode("utf-16-le")) // 2 <= 4096 for p in parts) and parts[0].startswith(PREFIX)
    )
    assert quote("x" * 10)[0].type == "blockquote" and quote("x" * 600)[0].type == "expandable_blockquote"
    assert quote("😀😀")[0].length == 4  # UTF-16 units


def job(app, columns="status"):
    """The voice_jobs row of message 10."""
    return app.log_for(7).conn.execute(f"SELECT {columns} FROM voice_jobs WHERE message_id = 10").fetchone()


class Scribe:
    """A fake ElevenLabs endpoint: records requests, answers with `text`, or fails `fail` times."""

    def __init__(self, text=RAW, fail=0, status=500):
        self.text, self.fail, self.status, self.requests = text, fail, status, []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.fail > 0:
            self.fail -= 1
            return httpx.Response(self.status)
        return httpx.Response(200, json={"text": self.text})


@pytest.fixture
async def rig(tmp_path, fake_path):
    cfg = Config.from_env(
        {
            "BOT_TOKEN": "t",
            "ALLOWED_USER_IDS": "7",
            "DATA_DIR": str(tmp_path / "data"),
            "ACCOUNT_HOME": str(tmp_path / "acc"),
            "CLAUDE_CODE_OAUTH_TOKEN": "tok",
            "ELEVENLABS_API_KEY": "el",
        }
    )
    scribe = Scribe()
    client = httpx.AsyncClient(transport=httpx.MockTransport(scribe.handler))
    slept = []

    async def sleep(s):
        slept.append(s)

    async with Engine(tmp_path / "state") as engine:
        app = App(config=cfg, bot=FakeBot(), layout=Layout(cfg.data_dir), clock=lambda: 1_760_000_000)
        agent = Agent(config=cfg, app=app, engine=engine, provider=make_provider(cfg), turn_env=turn_env(tmp_path))
        app.answerer = agent
        app.voice = VoiceJobs(app, agent=agent, client=client, sleep=sleep)
        app.voice.ask_env = turn_env(tmp_path)
        app.scribe, app.slept = scribe, slept
        yield app
        await app.drain()
        app.close()
        await client.aclose()


def ask_text(name="ask.jsonl"):
    """The structured output the fake one-shot call answers with, from the named recording."""
    for line in (FIXTURES / name).read_text().splitlines():
        rec = json.loads(line)
        if rec.get("type") == "result":
            return rec["structured_output"]
    raise AssertionError(f"{name} has no result")


async def test_voice_is_transcribed_cleaned_posted_and_stored(rig, tmp_path):
    """REQ-VOICE-1, -2, REQ-VOICE-4, -5, -6: upload (never a link); cleaned by the one-shot call with --json-schema;
    raw and clean kept, quote posted as bot_sent."""
    app = rig
    app.bot.files["v1"] = b"OGG"
    out = ask_text()
    assert out["text"] != RAW  # the recording this test is about
    await app.on_message(user_message(voice=15))
    await app.drain()
    req = app.scribe.requests[0]
    assert req.headers["xi-api-key"] == "el" and b"OGG" in req.content and b"scribe_v2" in req.content
    assert b"http" not in req.content and b"files/v1" not in req.content  # the bytes, never the Telegram file URL
    entry = app.log_for(7).entry(10)
    assert entry.transcript_raw == RAW and entry.transcript == out["text"]
    event = next(e for e in app.log_for(7).events(10) if e.kind == "transcribed")
    assert event.payload == {"raw": RAW, "text": out["text"], "cleaned": True}
    _, kw = app.bot.sends()[0]
    assert kw["text"] == PREFIX + out["text"] and kw["parse_mode"] is None
    assert kw["entities"][0].type in ("blockquote", "expandable_blockquote") and kw["reply_parameters"].message_id == 10
    assert app.log_for(7).entry(501).author == "bot"
    assert [e.kind for e in app.log_for(7).events(501)] == ["bot_sent"]
    assert job(app)["status"] == "done"
    rec = records(tmp_path)[0]
    assert "--json-schema" in rec["argv"] and RAW in rec["prompt"]
    assert app.bot.reactions() == [(10, "💔")]


async def test_bot_secrets_never_reach_the_cleanup_call(rig, tmp_path):
    """REQ-VOICE-2: ELEVENLABS_API_KEY and BOT_TOKEN never enter the one-shot call's environment."""
    app = rig
    app.voice.ask_env = {**turn_env(tmp_path), "BOT_TOKEN": "x", "ELEVENLABS_API_KEY": "y"}
    await app.on_message(user_message(voice=15))
    await app.drain()
    rec = next(r for r in records(tmp_path) if "--json-schema" in r["argv"])
    assert "BOT_TOKEN" not in rec["env"] and "ELEVENLABS_API_KEY" not in rec["env"]
    assert rec["env"]["DISABLE_AUTOUPDATER"] == "1"  # TURN_ENV is merged in
    assert app.log_for(7).entry(10).transcript == ask_text()["text"]  # the call ran and was not refused


async def test_a_spoken_question_starts_no_turn_by_itself(rig, tmp_path):
    """REQ-VOICE-4, REQ-VOICE-7: a note asking «сколько я потратил» is transcribed and posted; only ❤ asks it."""
    app = rig
    out = ask_text("ask_question.jsonl")  # a recorded answer that still carries the old `question: true`
    app.scribe.text = QUESTION_RAW
    app.voice.ask_env = turn_env(tmp_path, ask="ask_question.jsonl")
    await app.on_message(user_message(voice=15))
    await app.drain()
    assert app.bot.texts() == [PREFIX + out["text"]] and app.bot.reactions() == [(10, "💔")]
    assert [r for r in records(tmp_path) if "--json-schema" not in r["argv"]] == []
    schema = next(r for r in records(tmp_path) if "--json-schema" in r["argv"])["argv"]
    assert "question" not in schema[schema.index("--json-schema") + 1]


async def test_heart_on_the_posted_quote_asks_the_note(rig, tmp_path):
    """REQ-VOICE-6, REQ-TRIGGER-4: the quote as the job posts it is recognised as the note's quote, so ❤ on it asks
    the note with its transcript."""
    app = rig
    out = ask_text()
    await app.on_message(user_message(voice=15))
    await app.drain()
    quote_id = app.log_for(7).conn.execute("SELECT message_id FROM entries WHERE author = 'bot'").fetchone()[0]
    await app.on_reaction(reaction(message_id=quote_id, emoji="❤"))
    await app.drain()
    turns = [r for r in records(tmp_path) if "--json-schema" not in r["argv"]]
    assert len(turns) == 1 and out["text"] in turns[0]["prompt"]
    assert app.log_for(7).entry(10).addressed_at is not None


async def test_heart_before_the_transcript_asks_once_it_arrives(rig, tmp_path):
    """REQ-VOICE-7: ❤ put while the note is still being transcribed waits for the transcript and asks with it."""
    app = rig
    out = ask_text()
    await app.on_message(user_message(voice=15))
    await app.on_reaction(reaction(emoji="❤"))
    await app.drain()
    turns = [r for r in records(tmp_path) if "--json-schema" not in r["argv"]]
    assert len(turns) == 1 and out["text"] in turns[0]["prompt"]
    assert NO_TRANSCRIPT_TEXT not in app.bot.texts()


async def test_a_note_replying_to_the_bot_is_asked_once_transcribed(rig, tmp_path):
    """REQ-VOICE-7, REQ-TRIGGER-1: the transcript is the note's text, so a note replying to the bot is a question:
    the quote is posted, then one turn asks the transcript, and the note loses its heart like a text question."""
    app = rig
    out = ask_text()
    sent = await app.say(7, "12 000 тенге", reply_to=None)
    await app.on_message(user_message(voice=15, reply_to=bot_message(message_id=sent.message_id)))
    await app.drain()
    turns = [r for r in records(tmp_path) if "--json-schema" not in r["argv"]]
    assert len(turns) == 1 and out["text"] in turns[0]["prompt"]
    assert PREFIX + out["text"] in app.bot.texts()
    assert (10, "💔") in app.bot.reactions() and app.log_for(7).entry(10).receipt is None


async def test_a_note_replying_to_the_bot_under_heart_is_asked_once(rig, tmp_path):
    """REQ-VOICE-7: ❤ and a reply to the bot on the same note start one turn, not two."""
    app = rig
    sent = await app.say(7, "12 000 тенге", reply_to=None)
    await app.on_message(user_message(voice=15, reply_to=bot_message(message_id=sent.message_id)))
    await app.on_reaction(reaction(emoji="❤"))
    await app.drain()
    assert len([r for r in records(tmp_path) if "--json-schema" not in r["argv"]]) == 1


async def test_a_note_replying_to_an_answer_continues_its_session(rig, tmp_path):
    """REQ-VOICE-7, REQ-TURN-3: a note replying to an answer resumes that answer's chain, as a text reply does."""
    app = rig
    await app.on_message(user_message(text="/q сколько такси?"))
    await app.drain()
    sent_id = app.log_for(7).conn.execute("SELECT message_id FROM entries WHERE author = 'bot'").fetchone()[0]
    await app.on_message(user_message(voice=15, message_id=11, reply_to=bot_message(message_id=sent_id)))
    await app.drain()
    first, second = [r for r in records(tmp_path) if "--json-schema" not in r["argv"]]
    session = first["argv"][first["argv"].index("--session-id") + 1]
    assert second["argv"][second["argv"].index("--resume") + 1] == session
    assert ask_text()["text"] in second["prompt"]


@pytest.mark.parametrize("how", ["failed", "too_long"])
async def test_a_note_replying_to_the_bot_with_no_transcript_is_told_so(rig, tmp_path, how):
    """REQ-VOICE-8: a note that would have been a question and got no transcript is answered with the fixed
    sentence, as under ❤; it starts no turn."""
    app = rig
    if how == "failed":
        app.scribe.fail = 99
    sent = await app.say(7, "12 000 тенге", reply_to=None)
    duration = MAX_SECONDS + 1 if how == "too_long" else 15
    await app.on_message(user_message(voice=duration, reply_to=bot_message(message_id=sent.message_id)))
    await app.drain()
    assert app.bot.texts()[-1] == NO_TRANSCRIPT_TEXT
    assert [r for r in records(tmp_path) if "--json-schema" not in r["argv"]] == []


async def test_a_note_with_no_transcript_outside_a_reply_is_told_nothing(rig):
    """REQ-VOICE-8: a log note that failed says nothing; the missing quote says it."""
    app = rig
    app.scribe.fail = 99
    await app.on_message(user_message(voice=15))
    await app.drain()
    assert NO_TRANSCRIPT_TEXT not in app.bot.texts()


async def test_wait_on_a_note_with_no_running_job_returns_at_once(rig):
    """REQ-VOICE-7: nothing running for the note → nothing to wait for."""
    assert await rig.voice.wait(7, 10, 0.01)


async def test_cleanup_failure_posts_the_raw_text_and_asks_nothing(rig, tmp_path):
    """REQ-VOICE-5: the cleaning call fails → raw text, cleaned false; a transcript beats none."""
    app = rig
    app.voice.ask_env = turn_env(tmp_path, ask="turn.jsonl")  # a result with no structured_output → AskFailed
    await app.on_message(user_message(voice=15))
    await app.drain()
    entry = app.log_for(7).entry(10)
    assert entry.transcript == RAW and entry.transcript_raw == RAW
    event = next(e for e in app.log_for(7).events(10) if e.kind == "transcribed")
    assert event.payload == {"raw": RAW, "text": RAW, "cleaned": False}
    assert app.bot.texts() == [PREFIX + RAW]


async def test_scribe_failure_retries_then_records_the_reason(rig):
    """REQ-VOICE-8: backoff up to 5 attempts; a persisting failure is in voice_jobs; nothing is posted."""
    app = rig
    app.scribe.fail = 99
    await app.on_message(user_message(voice=15))
    await app.drain()
    row = job(app, "status, attempts, last_error")
    assert (row["status"], row["attempts"], row["last_error"]) == ("failed", 5, "ScribeError: HTTP 500")
    assert app.bot.texts() == [] and app.slept == [1, 2, 4, 8]
    assert app.log_for(7).entry(10).transcript is None


async def test_download_failure_logs_the_type_only(rig, caplog):
    """REQ-VOICE-2: the file URL carries the bot token, so a download error records the exception type alone."""
    app = rig
    app.bot.fail["get_file"] = 99
    await app.on_message(user_message(voice=15))
    await app.drain()
    row = job(app, "status, last_error")
    assert (row["status"], row["last_error"]) == ("failed", "TelegramBadRequest")
    assert "rejected" not in caplog.text and app.scribe.requests == []


async def test_too_long_is_not_transcribed(rig):
    """REQ-VOICE-1: over 20 minutes → too_long, no upload."""
    app = rig
    await app.on_message(user_message(voice=MAX_SECONDS + 1))
    await app.drain()
    assert job(app)["status"] == "too_long"
    assert app.scribe.requests == []


async def test_voice_without_facts_db_runs_with_no_keyterms(rig):
    """REQ-VOICE-3: no facts.sqlite yet → no keyterms in the form, and the job still runs."""
    app = rig
    assert not app.layout.facts_path(7).exists()
    await app.on_message(user_message(voice=15))
    await app.drain()
    assert b"keyterms" not in app.scribe.requests[0].content and app.log_for(7).entry(10).transcript_raw == RAW


async def test_keyterms_come_from_facts(rig):
    """REQ-VOICE-3: terms from facts.sqlite's keyterms, filtered."""
    app = rig
    app.layout.ensure_user(7)
    conn = sqlite3.connect(app.layout.facts_path(7))
    conn.execute("CREATE TABLE keyterms(term TEXT PRIMARY KEY)")
    conn.executemany("INSERT INTO keyterms VALUES (?)", [("такси",), ("Kaspi",), ("bad<x>",)])
    conn.commit()
    conn.close()
    await app.on_message(user_message(voice=15))
    await app.drain()
    body = app.scribe.requests[0].content.decode("utf-8", "replace")
    assert "такси" in body and "Kaspi" in body and "bad<x>" not in body


async def test_unreadable_facts_mean_no_keyterms_and_a_log_line(rig, monkeypatch, caplog):
    """A facts.sqlite that cannot be read now costs the keyterms, not the transcript."""
    app = rig

    def unavailable(self):
        raise FactsUnavailable("OperationalError")

    monkeypatch.setattr(Facts, "keyterms", unavailable)
    await app.on_message(user_message(voice=15))
    await app.drain()
    assert b"keyterms" not in app.scribe.requests[0].content and app.log_for(7).entry(10).transcript_raw == RAW
    assert any("7" in r.getMessage() and "OperationalError" in r.getMessage() for r in caplog.records)


async def test_resume_runs_pending_jobs(rig):
    """A pending job left by a restart runs again from voice_jobs."""
    app = rig
    voice, app.voice = app.voice, None
    await app.on_message(user_message(voice=15))  # stored, no job queued
    app.log_for(7).voice_enqueue(10, "v1")
    app.voice = voice
    voice.resume()
    await app.drain()
    assert app.log_for(7).entry(10).transcript_raw == RAW


async def test_without_elevenlabs_key_voice_is_stored_only(tmp_path, fake_path):
    """REQ-VOICE-2: no key → stored and receipted, job skipped, nothing uploaded."""
    cfg = Config.from_env({"BOT_TOKEN": "t", "ALLOWED_USER_IDS": "7", "DATA_DIR": str(tmp_path / "data")})
    app = App(config=cfg, bot=FakeBot(), layout=Layout(cfg.data_dir))
    scribe = Scribe()
    client = httpx.AsyncClient(transport=httpx.MockTransport(scribe.handler))
    app.voice = VoiceJobs(app, agent=None, client=client)
    await app.on_message(user_message(voice=15))
    await app.drain()
    assert job(app)["status"] == "skipped"
    assert scribe.requests == [] and app.bot.reactions() == [(10, "💔")]
    app.close()
    await client.aclose()


@pytest.mark.parametrize("limit", [4096, 60])
def test_every_part_is_prefixed_and_within_the_limit(limit):
    """REQ-VOICE-6: each part, not only the first, opens with «🎙 », and none exceeds the limit in UTF-16 units."""
    text = "\n\n".join(["слово 😀 " * 300, "а" * 5000, "ещё абзац"])
    parts = chunks(text, limit)
    assert len(parts) >= 3
    assert all(p.startswith(PREFIX) for p in parts)
    assert all(len(p.encode("utf-16-le")) // 2 <= limit for p in parts)
    assert all(quote(p)[0].offset == 0 and quote(p)[0].length == len(p.encode("utf-16-le")) // 2 for p in parts)
    body = "".join(p.removeprefix(PREFIX) for p in parts)
    assert body.replace(" ", "").replace("\n", "") == text.replace(" ", "").replace("\n", "")  # nothing lost
