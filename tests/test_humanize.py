from cs2bot.humanize import humanize


def test_a_clean_reply_is_left_alone():
    text = "Rotate B, they are stacking A with two smokes."
    assert humanize(text, max_chars=160) == text


def test_strips_name_prefix_and_stage_directions():
    assert humanize("*laughs* Bot: nice one", max_chars=160) == "nice one"


def test_respects_character_limit():
    result = humanize("word " * 80, max_chars=40)
    assert len(result) <= 40


def test_leaked_chat_template_tokens_are_never_typed_or_spoken():
    from cs2bot.humanize import humanize

    assert humanize("rush b<|im_end|>", max_chars=0) == "rush b"
    assert "<|" not in humanize("<|start_header_id|>ok <|eot_id|>", max_chars=160)


def test_no_cap_means_no_cap():
    from cs2bot.humanize import humanize

    text = " ".join(["word"] * 60)
    assert humanize(text, max_chars=0) == text
    assert len(humanize(text, max_chars=0).split()) == 60


def test_the_bots_own_name_is_stripped_off_the_front_of_a_reply():
    from cs2bot.humanize import humanize

    assert humanize("Big Dog 99: push b now", max_chars=0, name="Big Dog 99") == "push b now"
    assert humanize("[big dog 99] - rotate", max_chars=0, name="Big Dog 99") == "rotate"
    kept = humanize("heads up: they are b", max_chars=0, name="Big Dog 99")
    assert kept == "heads up: they are b"


def test_spoken_lines_are_cut_after_the_sentence_limit():
    from cs2bot.humanize import first_sentences

    speech = "Push b now. They are all a! Trust me, I saw three. Go go go."
    assert first_sentences(speech, 2) == "Push b now. They are all a!"
    assert first_sentences(speech, 1) == "Push b now."
    assert first_sentences(speech, 0) == speech
    assert first_sentences("no punctuation at all", 1) == "no punctuation at all"


def test_spoken_sentence_cut_keeps_a_stub_with_what_follows():
    from cs2bot.humanize import first_sentences

    assert first_sentences("Nice! Rotate b now, he's one. Go go go.", 1) == "Nice! Rotate b now, he's one."
    assert first_sentences("Okay. Okay. Save this one.", 1) == "Okay. Okay. Save this one."


def test_spoken_lines_are_cut_after_the_word_limit():
    from cs2bot.humanize import first_words

    line = "Push b now, he's lit. Trust me I saw three of them go that way and nobody is a."
    assert first_words(line, 0) == line
    assert first_words(line, 40) == line
    assert first_words(line, 8) == "Push b now, he's lit."
    assert first_words("one two three four five six seven eight", 5) == "one two three four five..."
    assert first_words("one two three four, five six", 4) == "one two three four..."


def test_the_bot_never_bleeps_itself():
    from cs2bot.humanize import humanize, uncensor

    assert uncensor("what the f*** was that, s**t") == "what the fuck was that, shit"
    assert uncensor("F***ing hell [expletive] *sighs*") == "Fucking hell sighs"
    assert uncensor("no stars here") == "no stars here"
    assert humanize("holy s*** he *is* one", max_chars=0) == "holy shit he is one"


def test_spoken_lines_keep_full_words_and_drop_the_sign_off():
    from cs2bot.humanize import humanize, strip_own_name

    typed = humanize("You are right, go B now. SteamySlayer", max_chars=0, name="SteamySlayer")
    assert "SteamySlayer" not in typed
    spoken = humanize("You are right, go B now. - SteamySlayer", max_chars=0, name="SteamySlayer")
    assert spoken == "You are right, go B now."
    assert strip_own_name("SteamySlayer: nice one, SteamySlayer!", "SteamySlayer") == "nice one"
    assert strip_own_name("steamyslayer out", "SteamySlayer") == "steamyslayer out"


def test_dropped_gs_are_spelled_back_for_the_voice_engine():
    from cs2bot.humanize import for_speech

    assert (
        for_speech("we makin' a play, nothin to lose, goin' B")
        == "we making a play, nothing to lose, going B"
    )
    assert (
        for_speech("again Kevin, win the pin, join the main train")
        == "again Kevin, win the pin, join the main train"
    )
    assert for_speech("making it, Nothin'!") == "making it, Nothing!"


def test_leaked_template_markers_are_removed_whole_or_mangled():
    from cs2bot.llm.base import strip_special_tokens

    for leaked in [
        "nice shot </|im_end|",
        "nice shot <|im_end|>",
        "nice shot <|eot_id|>",
        "nice shot |im_end|>",
        "nice shot <|im_end",
        "nice shot </im_end|>",
        "nice shot <|",
        "nice shot <|im_start|>assistant",
    ]:
        assert strip_special_tokens(leaked).replace("assistant", "").strip() == "nice shot", leaked
    assert strip_special_tokens("push b | end of round, then rotate") == "push b | end of round, then rotate"
    assert strip_special_tokens("2 < 3 and a|b") == "2 < 3 and a|b"
    assert humanize("rotate B now </|im_end|", max_chars=0) == "rotate B now"
