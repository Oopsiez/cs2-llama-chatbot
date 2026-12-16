import httpx
import pytest

from cs2bot.llm.ollama import OllamaBackend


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
        import json

        body = json.loads(request.content or b"{}")
        seen.append(body)
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "m"}]})
        return httpx.Response(
            200,
            json={
                "message": {"content": "rotate B"},
                "load_duration": 2_000_000_000,
                "prompt_eval_count": 40,
                "prompt_eval_duration": 100_000_000,
                "eval_count": 30,
                "eval_duration": 500_000_000,
            },
        )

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
