import json

import httpx
import pytest

from cs2bot.llm.ollama import OllamaBackend

TOTALS = {
    "load_duration": 2_000_000_000,
    "prompt_eval_count": 40,
    "prompt_eval_duration": 100_000_000,
    "eval_count": 30,
    "eval_duration": 500_000_000,
}


def stream_of(pieces: list[str], done: dict | None = None) -> bytes:
    lines = [json.dumps({"message": {"content": piece}, "done": False}) for piece in pieces]
    if done is not None:
        lines.append(json.dumps({"message": {"content": ""}, "done": True, **done}))
    return ("\n".join(lines) + "\n").encode()


@pytest.mark.parametrize(
    ("exc", "needle"),
    [
        (httpx.ReadTimeout(""), "no answer from http://10.0.0.5:11434 within 30.0s"),
        (httpx.ConnectError(""), "nothing is listening at http://10.0.0.5:11434"),
        (
            httpx.RemoteProtocolError("peer closed"),
            "RemoteProtocolError talking to http://10.0.0.5:11434: peer closed",
        ),
    ],
)
def test_blank_httpx_errors_still_say_what_went_wrong(exc, needle):
    backend = OllamaBackend(base_url="http://10.0.0.5:11434/", model="m")
    assert backend._why(exc) == needle


@pytest.mark.asyncio
async def test_ollama_keeps_its_timings_and_warms_with_the_same_load_options():
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        seen.append(body)
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "m"}]})
        if request.url.path == "/api/generate":
            return httpx.Response(200, json={"done": True})
        assert body["stream"] is True
        return httpx.Response(200, content=stream_of(["rotate", " B"], done=TOTALS))

    from cs2bot.llm.base import ChatTurn, SamplingParams

    backend = OllamaBackend(base_url="http://x:11434", model="m", num_gpu=20, num_thread=8)
    backend._client = httpx.AsyncClient(base_url="http://x:11434", transport=httpx.MockTransport(handler))
    await backend.warm()
    assert await backend.generate([ChatTurn("user", "hi")], SamplingParams()) == "rotate B"
    warm, chat = seen[-2]["options"], seen[-1]["options"]
    assert warm == {"num_thread": 8, "num_gpu": 20}
    assert {k: chat[k] for k in warm} == warm
    assert backend.last_stats == {
        "load_s": 2.0,
        "prompt_tokens": 40,
        "prompt_s": 0.1,
        "tokens": 30,
        "eval_s": 0.5,
    }


@pytest.mark.asyncio
async def test_ollama_stops_reading_once_the_reply_has_enough():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=stream_of(["Push B.", " Now.", " Go go", " go.", " More."]))

    from cs2bot.llm.base import ChatTurn, SamplingParams

    backend = OllamaBackend(base_url="http://x:11434", model="m")
    backend._client = httpx.AsyncClient(base_url="http://x:11434", transport=httpx.MockTransport(handler))
    params = SamplingParams(enough=lambda text: text.count(".") >= 3)
    assert await backend.generate([ChatTurn("user", "hi")], params) == "Push B. Now. Go go go."
    assert backend.last_stats["tokens"] == 4 and backend.last_stats["stopped_early"] == 1


@pytest.mark.asyncio
async def test_an_error_in_the_stream_is_an_llm_error():
    from cs2bot.llm.base import ChatTurn, LLMError, SamplingParams

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b'{"error": "model ran out of memory"}\n')

    backend = OllamaBackend(base_url="http://x:11434", model="m")
    backend._client = httpx.AsyncClient(base_url="http://x:11434", transport=httpx.MockTransport(handler))
    with pytest.raises(LLMError, match="ran out of memory"):
        await backend.generate([ChatTurn("user", "hi")], SamplingParams())
