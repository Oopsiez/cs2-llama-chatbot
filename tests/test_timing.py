import asyncio

import pytest

from cs2bot.engine import timing_log_path
from cs2bot.llm.base import LLMError
from cs2bot.llm.mock import MockBackend
from cs2bot.models import ChatChannel, ChatMessage
from cs2bot.timing import ReplyTiming, summary

from .test_engine import build_engine


def _worker(engine):
    engine._reply_worker = asyncio.create_task(engine._work_replies())
    return engine._reply_worker


async def test_a_test_line_goes_through_the_real_path_and_is_logged():
    engine = build_engine(**{"behavior.trigger_words": ["never said"], "behavior.reply_probability": 0.0})
    worker = _worker(engine)
    try:
        timing = await engine.time_a_reply("hey are you there?", timeout=5)
    finally:
        worker.cancel()
    assert timing.probe and timing.reply and timing.outcome == "sent"
    assert list(timing.stages) == ["queue", "model", "reply delay", "typing"]
    assert engine._sender.sent[-1] == (timing.reply, True)
    logged = timing_log_path().read_text(encoding="utf-8")
    assert "=== CS2 Chatbot" in logged and timing.reply in logged and "total" in logged


async def test_the_reply_showing_up_in_the_log_is_timed():
    engine = build_engine()
    worker = _worker(engine)
    try:
        timing = await engine.time_a_reply("you there?", timeout=5)
    finally:
        worker.cancel()
    assert timing.seen_after is None
    echo = ChatMessage(raw="x", sender="me", text=timing.reply, channel=ChatChannel.TEAM)
    assert engine.flag_own_echo(echo).is_self
    assert timing.seen_after is not None and "in chat" in timing.report()


async def test_the_echo_counts_when_it_arrives_under_the_known_name():
    engine = build_engine(**{"game.own_name": "Me"})
    worker = _worker(engine)
    try:
        timing = await engine.time_a_reply("you there?", timeout=5)
    finally:
        worker.cancel()
    mine = ChatMessage(raw="x", sender="Me", text="something I typed myself", is_self=True)
    engine.flag_own_echo(mine)
    assert timing.seen_after is None
    engine.flag_own_echo(mine.model_copy(update={"text": timing.reply}))
    assert timing.seen_after is not None


async def test_a_failed_model_call_is_recorded_with_why(monkeypatch):
    engine = build_engine()

    async def fail(turns, params):
        raise LLMError("ollama timed out")

    monkeypatch.setattr(engine.backend, "generate", fail)
    worker = _worker(engine)
    try:
        timing = await engine.time_a_reply("hello?", timeout=5)
    finally:
        worker.cancel()
    assert not timing.reply and "ollama timed out" in timing.outcome
    assert "model" in timing.stages


async def test_ordinary_chat_that_is_skipped_is_not_timed():
    engine = build_engine(**{"behavior.reply_probability": 0.0})
    worker = _worker(engine)
    try:
        message = ChatMessage(raw="raw", sender="enemy", text="ez", channel=ChatChannel.ALL)
        await engine._dispatch(message, heard_at=0.0)
        await asyncio.sleep(0.2)
    finally:
        worker.cancel()
    assert not engine.timings


def test_summary_names_the_stage_that_costs_the_most():
    message = ChatMessage(raw="raw", sender="bob", text="hi", channel=ChatChannel.ALL)
    timings = []
    for model_seconds in (1.0, 9.0):
        timing = ReplyTiming.begin(message, heard_at=1.0, queued_at=1.0)
        timing.stages = {"queue": 0.1, "model": model_seconds, "typing": 0.1}
        timing.finish("yo", "sent")
        timings.append(timing)
    assert "most of the time goes to model (5.0 s on average)" in summary(timings)
    assert summary([]) == "no replies timed yet"


@pytest.mark.parametrize("voice", [False, True])
def test_web_timings_endpoints(voice, monkeypatch):
    from fastapi.testclient import TestClient

    from cs2bot.web.app import create_app

    engine = build_engine(**{"voice.reply_with": "text", "voice.min_words": 1})
    with TestClient(create_app(engine)) as client:
        body = client.post("/api/timings/test", json={"text": "you good?", "voice": voice}).json()
        assert body["reply"] and body["total"] >= 0
        listed = client.get("/api/timings").json()
        assert listed["timings"][0]["probe"] and "1 replies" in listed["summary"]
        assert body["reply"] in client.get("/api/timings/log").json()["text"]


def test_the_log_shows_ollama_token_rate_and_gpu_share():
    timing = ReplyTiming(sender="bob", heard="hi", source="chat", heard_at=1.0)
    timing.model_calls = [
        {"load_s": 0.0, "prompt_tokens": 800, "prompt_s": 2.0, "tokens": 40, "eval_s": 8.0},
        {"load_s": 1.5, "prompt_tokens": 200, "prompt_s": 0.5, "tokens": 20, "eval_s": 2.0},
    ]
    timing.gpu_share = 0.4
    timing.finish("yo", "sent")
    line = timing.model_line()
    assert "2 model calls" in line and "read 1000 tokens in 2.5 s" in line
    assert "wrote 60 tokens at 6 tokens/s" in line and "loading the model 1.5 s" in line
    assert "40% of the model on the GPU" in line
    assert line in timing.report()


@pytest.mark.asyncio
async def test_each_model_call_is_noted_on_the_timing():
    engine = build_engine()
    engine.backend.last_stats = {"prompt_tokens": 10, "prompt_s": 0.1, "tokens": 5, "eval_s": 0.1}
    timing = await engine.time_a_reply("hello there")
    assert len(timing.model_calls) == 1 and timing.to_dict()["model_calls"] == 1


@pytest.mark.asyncio
async def test_the_gpu_check_does_not_hold_up_the_next_reply(monkeypatch):
    engine = build_engine(**{"llm.backend": "ollama"})
    backend = MockBackend(seed=1)
    backend.last_stats = {"tokens": 5, "eval_s": 0.1}
    engine._backend = backend
    checked = asyncio.Event()
    release = asyncio.Event()

    async def slow_gpu_share():
        checked.set()
        await release.wait()
        return 1.0

    monkeypatch.setattr(engine, "_gpu_share", slow_gpu_share)
    message = ChatMessage(raw="raw", sender="bob", text="hi", channel=ChatChannel.ALL)
    await asyncio.wait_for(engine._answer(message, 0.0, 0.0, superseded=False), 2)
    await asyncio.wait_for(checked.wait(), 1)
    assert engine.timings and engine.timings[-1].gpu_share is None  # the echo can already find it
    release.set()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert engine.timings and engine.timings[-1].gpu_share == 1.0


def test_a_reply_stopped_early_says_so_in_the_log():
    timing = ReplyTiming(sender="bob", heard="hi", source="chat", heard_at=1.0)
    timing.model_calls = [{"first_s": 0.4, "tokens": 12, "eval_s": 4.0, "stopped_early": 1}]
    line = timing.model_line()
    assert "first word after 0.4 s" in line and "at 3 tokens/s" in line
    assert "stopped 1 early" in line and "read" not in line
