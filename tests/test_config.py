def test_stale_voice_cutoff_defaults_to_ninety_seconds_and_zero_means_never():
    from cs2bot.config import VoiceSettings

    assert VoiceSettings().stale_seconds == 20.0
    assert VoiceSettings(stale_seconds=0).stale_seconds == 0


def test_chat_log_falls_back_to_con_logfile(tmp_path):
    import os

    from cs2bot.config import chat_log_path

    console = tmp_path / "console.log"
    assert chat_log_path(str(console)) is None
    own = tmp_path / "cs2bot_chat.log"
    own.write_text("x\n", encoding="utf-8")
    assert chat_log_path(str(console)) == own
    console.write_text("y\n", encoding="utf-8")
    os.utime(own, (1, 1))
    assert chat_log_path(str(console)) == console
    assert chat_log_path("") is None


def test_settings_this_version_dropped_are_backed_up(tmp_path, monkeypatch):
    import json

    from cs2bot.config import load_config, save_config

    path = tmp_path / "config.json"
    monkeypatch.setenv("CS2BOT_CONFIG", str(path))
    old = {"callouts": {"maps": {"de_mirage": ["A site"]}}, "persona": {"name": "Mine"}}
    path.write_text(json.dumps(old), encoding="utf-8")
    config = load_config()
    save_config(config)
    assert config.persona.name == "Mine"
    assert json.loads(path.with_suffix(".backup.json").read_text(encoding="utf-8")) == old


def test_a_current_config_makes_no_backup(tmp_path, monkeypatch):
    from cs2bot.config import load_config, save_config

    path = tmp_path / "config.json"
    monkeypatch.setenv("CS2BOT_CONFIG", str(path))
    save_config(load_config())
    load_config()
    assert not path.with_suffix(".backup.json").exists()
