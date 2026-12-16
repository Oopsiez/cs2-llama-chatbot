import time

import pytest
from fastapi.testclient import TestClient

from cs2bot.config import AppConfig
from cs2bot.engine import Engine
from cs2bot.models import LifeState
from cs2bot.web.app import create_app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CS2BOT_CONFIG", str(tmp_path / "config.json"))
    config = AppConfig()
    config.llm.backend = "mock"
    config.game.output_backend = "dry_run"
    engine = Engine(config)
    with TestClient(create_app(engine)) as test_client:
        test_client.engine = engine
        yield test_client


def test_index_and_config(client):
    assert client.get("/").status_code == 200
    body = client.get("/api/config").json()
    assert body["config"]["llm"]["backend"] == "mock"
    assert "Cheeky Teammate" in body["presets"]


def test_toggle_enabled(client):
    status = client.post("/api/enabled", json={"enabled": True}).json()
    assert status["enabled"] is True
    assert client.engine.config.enabled is True


def test_name_detect_asks_the_game(client):
    body = client.post("/api/name/detect").json()
    assert body["asked"] is False  # dry run cannot type into a game
    assert client.engine._sender.commands == ["name"]

    client.engine._note_identity('"name" = "skelly"')
    assert client.get("/api/status").json()["own_name"] == "skelly"


def test_the_output_self_test_says_the_keypress_never_left(client):
    body = client.post("/api/output/test").json()

    assert body["pressed"] is False  # dry run never touches Windows
    assert "did not leave Windows" in body["advice"]
    assert client.engine._sender.commands == ["echo cs2bot_keypress_ok"]


def test_log_endpoint_reports_a_missing_console_log(client):
    body = client.get("/api/log").json()
    assert body["log_exists"] is False
    assert body["lines"] == []


def test_log_endpoint_shows_the_lines_the_tailer_read(client, tmp_path):
    log = tmp_path / "console.log"
    log.write_text("")
    client.engine.config.game.console_log_path = str(log)

    deadline = time.monotonic() + 5
    while not client.engine.log_attached and time.monotonic() < deadline:
        time.sleep(0.05)
    log.write_text("[ALL] someone: hey\nDropped player from server\n")
    while client.engine.lines_seen < 2 and time.monotonic() < deadline:
        time.sleep(0.05)

    body = client.get("/api/log").json()
    assert body["log_exists"] is True
    assert body["lines_seen"] == 2
    assert body["lines"][0] == {"line": "[ALL] someone: hey", "chat": True}
    assert body["lines"][1]["chat"] is False


def test_parse_endpoint_reports_dead_players(client):
    results = client.post("/api/parse", json={"text": "*DEAD* [ALL] ghost: gg\nnot chat"}).json()
    assert results["results"][0]["parsed"]["sender_state"] == "dead"
    assert results["results"][1]["parsed"] is None


def test_simulate_answers_from_either_side_of_the_grave(client):
    dead_view = client.post("/api/simulate", json={"line": "[ALL] enemy: ez", "local_state": "dead"}).json()
    assert dead_view["would_reply"] is True

    dead_sender = client.post(
        "/api/simulate", json={"line": "[DEAD] ghost: unlucky", "local_state": "alive"}
    ).json()
    assert dead_sender["message"]["sender_state"] == "dead"
    assert dead_sender["would_reply"] is True

    alive_view = client.post("/api/simulate", json={"line": "[ALL] enemy: ez", "local_state": "alive"}).json()
    assert alive_view["would_reply"] is True
    assert alive_view["reply"]


def test_gsi_endpoint_updates_local_state(client):
    payload = {
        "provider": {"steamid": "76561198000000000"},
        "player": {"steamid": "76561198000000000", "name": "me", "team": "CT", "state": {"health": 0}},
        "map": {"name": "de_mirage", "phase": "live", "mode": "competitive"},
        "round": {"phase": "live"},
    }
    assert client.post("/api/gsi", json=payload).status_code == 200
    assert client.engine.game_state.local_state() is LifeState.DEAD
    assert client.get("/api/status").json()["local_state"] == "dead"


def test_gsi_token_is_enforced(client):
    client.engine.config.gsi.auth_token = "secret"
    assert client.post("/api/gsi", json={"provider": {}}).status_code == 401
    assert client.post("/api/gsi", json={"auth": {"token": "secret"}}).status_code == 200


def test_gsi_status_reports_what_is_missing(client, tmp_path):
    body = client.get("/api/gsi/status").json()
    assert body["connected"] is False
    assert body["endpoint"] == f"http://127.0.0.1:{client.engine.config.web.port}/api/gsi"
    assert body["problems"]  # nothing is set up yet

    cfg_dir = tmp_path / "csgo" / "cfg"
    client.engine.config.game.cfg_dir = str(cfg_dir)
    assert client.post("/api/gsi/install").status_code == 200
    assert client.get("/api/gsi/status").json()["problems"] == [
        "the config is installed but CS2 has never posted - restart CS2, since it only reads "
        "GSI configs at startup"
    ]

    client.post(
        "/api/gsi",
        json={
            "provider": {"steamid": "1"},
            "player": {"steamid": "1", "name": "me", "team": "T", "state": {"health": 100}},
            "map": {"name": "de_nuke", "phase": "live", "mode": "premier", "round": 3},
            "round": {"phase": "freezetime"},
        },
    )
    body = client.get("/api/gsi/status").json()
    assert body["connected"] is True and not body["problems"]
    assert (body["map"], body["mode"], body["team"]) == ("de_nuke", "premier", "T")
    assert body["round_phase"] == "freezetime"
    assert body["has_position"] is False  # official matches only send it while spectating


def test_gsi_status_notices_a_config_left_on_an_old_port(client, tmp_path):
    cfg_dir = tmp_path / "csgo" / "cfg"
    client.engine.config.game.cfg_dir = str(cfg_dir)
    client.post("/api/gsi/install")

    client.engine.config.web.port = client.engine.config.web.port + 1
    problems = client.get("/api/gsi/status").json()["problems"]
    assert problems and "reinstall" in problems[0]


def test_persona_save_and_delete(client):
    persona = client.get("/api/personas").json()["current"]
    persona["name"] = "Test Guy"
    assert client.post("/api/personas", json={"name": "Test Guy", "persona": persona}).status_code == 200
    assert "Test Guy" in client.get("/api/personas").json()["saved"]
    assert client.delete("/api/personas/Test Guy").status_code == 200
    assert client.get("/api/personas").json()["saved"] == {}


def test_a_custom_prompt_survives_a_save_and_reload(client):
    persona = client.get("/api/personas").json()["current"]
    persona["extra_instructions"] = "you only speak in questions"
    client.post("/api/personas", json={"name": "Interrogator", "persona": persona})

    saved = client.get("/api/personas").json()["saved"]["Interrogator"]
    assert saved["extra_instructions"] == "you only speak in questions"


def test_custom_prompt_reaches_the_model(client):
    config = client.get("/api/config").json()["config"]
    config["persona"]["extra_instructions"] = "you only speak in questions"
    assert client.put("/api/config", json=config).status_code == 200

    prompt = client.post("/api/simulate", json={"line": "[ALL] enemy: ez", "local_state": "alive"}).json()[
        "prompt"
    ]
    assert "you only speak in questions" in prompt


def test_strategy_settings_are_saved(client):
    config = client.get("/api/config").json()["config"]
    assert config["strategy"]["listen_channel"] == "both"

    config["strategy"]["listen_channel"] = "team"
    config["strategy"]["call_every_round"] = True
    assert client.put("/api/config", json=config).status_code == 200
    assert client.engine.config.strategy.listen_channel == "team"
    assert client.engine.config.strategy.call_every_round is True


def test_recording_a_callout_needs_gsi(client):
    assert client.post("/api/callouts", json={"name": "banana"}).status_code == 422

    client.post(
        "/api/gsi",
        json={
            "provider": {"steamid": "1"},
            "player": {"steamid": "1", "name": "me"},
            "map": {"name": "de_dust2", "phase": "live"},
        },
    )
    response = client.post("/api/callouts", json={"name": "banana"})
    assert response.status_code == 422
    assert "position" in response.json()["detail"]


def test_recording_and_deleting_a_callout(client):
    client.post(
        "/api/gsi",
        json={
            "provider": {"steamid": "1"},
            "player": {"steamid": "1", "name": "me", "position": "100.0, 200.0, 30.0"},
            "map": {"name": "de_dust2", "phase": "live"},
        },
    )
    body = client.post("/api/callouts", json={"name": "banana"}).json()
    assert body["callouts"] == [{"name": "banana", "x": 100.0, "y": 200.0, "z": 30.0, "radius": 400.0}]

    listed = client.get("/api/callouts").json()
    assert listed["callout"] == "banana"
    assert listed["map"] == "de_dust2"

    assert client.delete("/api/callouts/de_dust2/banana").status_code == 200
    assert client.get("/api/callouts").json()["callouts"] == []
    assert client.delete("/api/callouts/de_dust2/banana").status_code == 404


def test_voice_tab_says_whether_it_can_listen_here(client):
    body = client.get("/api/voice").json()
    assert set(body) == {"status", "devices", "devices_error", "settings", "voices", "apps"}
    assert body["settings"]["enabled"] is True
    assert isinstance(body["status"]["supported"], bool)
    assert isinstance(body["devices"], list)


def test_a_simulated_transcript_is_answered_in_team_chat(client):
    client.engine.config.enabled = True
    client.engine.config.behavior.cooldown_seconds = 0
    client.engine.config.behavior.reply_delay = 0
    client.engine.config.voice.trigger_words = []
    body = client.post("/api/voice/simulate", json={"text": "they are pushing b"}).json()
    assert body["replied"] is True
    assert client.engine._sender.sent[-1][1] is True  # team_only


def test_simulating_silence_is_rejected(client):
    assert client.post("/api/voice/simulate", json={"text": "  "}).status_code == 422


def test_the_panel_says_what_this_machine_can_run(client):
    body = client.get("/api/models").json()
    assert body["models"] and body["recommended"]
    first = body["models"][0]
    assert {"label", "verdict", "vram_gb", "ram_gb", "ollama"} <= set(first)
    assert "ram_gb" in body["hardware"]


def test_the_browser_gets_a_favicon_instead_of_a_404(client):
    assert client.get("/favicon.ico").status_code == 200


def test_a_settings_save_cannot_wipe_a_saved_persona(client):
    config = client.get("/api/config").json()["config"]
    persona = dict(config["persona"], name="Grumpy")
    assert client.post("/api/personas", json={"name": "Grumpy", "persona": persona}).status_code == 200
    assert client.put("/api/config", json=config).status_code == 200  # stale body, no saved_personas
    assert "Grumpy" in client.get("/api/personas").json()["saved"]
    assert "Grumpy" in client.get("/api/config").json()["config"]["saved_personas"]


def test_the_app_picker_always_offers_cs2(client):
    assert "cs2.exe" in client.get("/api/voice/apps").json()["apps"]


def test_installing_a_model_switches_the_panel_to_ollama_instead_of_refusing(client):
    config = client.get("/api/config").json()["config"]
    config["llm"]["backend"] = "mock"
    assert client.put("/api/config", json=config).status_code == 200
    status = client.post("/api/llm/pull", json={"model": "x:latest"}).json()["status"]
    assert "only installed through Ollama" not in status
    assert client.get("/api/config").json()["config"]["llm"]["backend"] == "ollama"


def test_spoken_lines_have_no_length_cap_by_default():
    from cs2bot.config import AppConfig
    from cs2bot.llm.base import SamplingParams
    from cs2bot.persona import length_rule

    assert AppConfig().speech_max_reply_chars == 0
    assert "at most" not in length_rule(0)
    assert "<|im_end|>" in SamplingParams().stop


def test_a_fresh_install_runs_ollama_on_this_pc():
    from cs2bot.config import AppConfig

    llm = AppConfig().llm
    assert llm.backend == "ollama"
    assert llm.ollama_url == "http://127.0.0.1:11434"


def test_the_bots_own_log_is_read_until_cs2_writes_one(client):
    deadline = time.monotonic() + 5
    while client.engine.log_source != "fallback" and time.monotonic() < deadline:
        time.sleep(0.05)
    status = client.get("/api/status").json()
    assert status["log_source"] == "fallback"
    assert "console.log" in status["log_reason"]
    client.engine.log_note("heard: rush b")
    while client.engine.lines_seen < 1 and time.monotonic() < deadline:
        time.sleep(0.05)
    body = client.get("/api/log").json()
    assert body["source"] == "fallback"
    assert body["lines"][0]["chat"] is False
    assert body["lines"][0]["line"].endswith("heard: rush b")


def test_saving_settings_says_what_changed_and_applies_it(client):
    config = client.get("/api/config").json()["config"]
    config["persona"]["name"] = "Dusty"
    config["llm"]["chat_enabled"] = False
    body = client.put("/api/config", json=config).json()
    assert body["config"]["persona"]["name"] == "Dusty"
    assert sorted(body["changed"]) == ["llm", "persona"]
    assert client.get("/api/config").json()["config"]["llm"]["chat_enabled"] is False
    assert client.put("/api/config", json=body["config"]).json()["changed"] == []


def test_the_speed_test_times_every_stage_and_names_the_slow_one(client):
    body = client.post("/api/speedtest").json()
    names = [stage["name"] for stage in body["stages"]]
    assert "one typed reply from the chat model" in names
    assert "key presses reach the game" in names
    assert all("seconds" in stage and "verdict" in stage for stage in body["stages"])
    assert body["report"].startswith("CS2 Chatbot")
    assert "summary:" in body["report"]
    assert body["machine"]["cores"] >= 1


def test_the_speed_test_blames_a_reload_when_ollama_says_loading_took_the_time():
    from cs2bot.speedtest import Stage, _reply_from_stats

    stage = Stage("one typed reply from the chat model")
    stage._started -= 4.7
    stage.done("")
    stats = {"load_s": 3.9, "prompt_tokens": 30, "prompt_s": 0.1, "tokens": 15, "eval_s": 0.2}
    result = _reply_from_stats(stage, "rotate B", stats)
    assert result.detail.startswith("75 tokens/s writing 15 tokens")
    assert "loading the model again" in result.verdict
