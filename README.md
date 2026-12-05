# CS2 Chatbot

A Counter-Strike 2 teammate that actually talks. It reads in-game chat, thinks with a **local
Llama 3 8B** running on your own machine, and types replies back into the game. You control who it
is, how smart it sounds, and what it is allowed to say from a control panel in your browser.

No account, no API key, no subscription. Nothing you type leaves your computer.

---

## Just want to use it?

**[Download the latest release](https://github.com/Oopsiez/cs2-llama-chatbot/releases/latest)** →
grab **`CS2 Chatbot Setup.exe`** → run it → click **Install**. You get a Start Menu and desktop
shortcut; open it and your browser lands on the control panel. No Python, no admin password, no
commands. Uninstall it like any other program from Add/Remove Programs.

Windows will warn that the publisher is unknown (the installer is not code-signed) - click *More
info* → *Run anyway*.

Prefer not to install anything? The same release also has a standalone **`CS2 Chatbot.exe`** you can
double-click from anywhere. Or download this repository as a ZIP (green **Code** button →
*Download ZIP*), unzip it, and double-click **`Start CS2 Chatbot.bat`**, which sets Python up for you
on first run.

### Then, three things inside CS2

1. **Add `-condebug` to the launch options.** Steam → right-click Counter-Strike 2 → Properties →
   Launch Options → type `-condebug`. This makes CS2 write the chat log the bot reads.
   If `-condebug` makes CS2 close mid-match on your PC, use `+con_logfile cs2bot_chat.log`
   instead - the bot finds that file on its own.
2. **Bind a key.** Open the developer console in CS2 and paste: `bind p "exec message.cfg"`
   (any key works - just set the same one in the panel).
3. **Press *Install GSI config*** on the panel's Game tab, then restart CS2. That is what lets the
   bot know whether you are alive, what round it is, and where you are standing. CS2 only reads
   that config when it starts, so the restart is not optional. **Check GSI** on the same tab says
   what is wrong if the header still reads *gsi: waiting*.

Press **Start bot** and play. The panel shows every message it sees, every reply, and the reason it
stayed quiet when it did.

### Which brain to use

| Option | What you need | Notes |
| ------ | ------------- | ----- |
| **Mock** | nothing | Canned replies. Good for trying the panel out. |
| **Ollama** | [Ollama](https://ollama.com) + `ollama pull llama3.2:3b-instruct-q4_K_M` | Easiest real option. Can run on **another computer** - see below. |
| **llama.cpp** | a `.gguf` model file | Fastest, no extra program running. |

The model runs next to CS2 and competes with it for memory, so pick one that fits - the **Model**
tab has a *What can this machine run?* button that reads your card and says which of the models
below fit, which spill into system memory, and which only run on the CPU. See
[Which model, and what it costs](#which-model-and-what-it-costs).

---

## What it can do

- **Be anyone.** Presets for Cheeky Teammate, Calm IGL, Silver Enjoyer, Deadpan Bot, **Coach**
  (volunteers pointers), **Gaming Therapist** (counsels you through being bad at the game) and
  **Angry and Toxic** - plus a **Custom prompt** box you can type into mid-match and save under
  any name for next time.
- **Two dials, 0-100.** *Literacy* is how well it writes; *Game IQ* is how good its Counter-Strike
  thinking is. They are independent, so a smart player who types like a goblin - or a well-spoken
  fool - are both one slider apart.
- **Know who is dead.** It reads the `[DEAD]` tag on chat, remembers who died for the rest of the
  round, and knows whether *you* are alive. All four combinations get a different kind of reply.
- **Know when you are being talked to.** Your name at the start of a line, `@name`, a nickname, or
  a "you" right after it spoke - all count, and can jump the queue past the cooldown.
- **Know who you are, on any account.** Leave *Your in-game name* blank and it asks CS2 itself -
  it runs the `name` command every couple of minutes and reads the answer out of the console - so
  a different Steam account, or a rename mid-session, is picked up on its own. *Ask CS2 my name
  now* on the **Game** tab does it immediately.
- **Snitch on you.** Ask "where are you?" in chat and it answers honestly with your callout, health,
  weapon or the bomb state. It can also drop your position on a timer or when you die. It only ever
  describes **you** - see [Is this a cheat?](#is-this-a-cheat) below.
- **Call an actual strat.** Type `strat?` (or `!strat b`) in chat and it answers with a real call
  for the map and side you are on - see [Calling strats](#calling-strats).
- **Hear the team talk.** Turn on the **Voice** tab and it listens to what your speakers are
  playing, transcribes it locally and answers in team chat - see [Hearing voice comms](#hearing-voice-comms).
- **Never repeat itself.** A reply too close to a recent one is thrown away and regenerated; if
  every attempt is a rerun, it stays quiet instead.
- **Answer at human speed.** A delay slider, or a checkbox that makes it read the message and then
  take as long as actually typing the reply would.

## Calling strats

Ask for a plan in chat and the bot answers with a genuine call - an execute, a default or a CT
setup - chosen for the map you are on and the side you are playing, off a fixed playbook built from
how the round is actually played at a high level. The model never invents tactics: it is handed the
call and, at most, allowed to say it in its own voice, so the utility and the site it names are the
ones written down.

Every call is five jobs, one per player: where you start, what you throw, who you entry or trade,
who plants and what you hold after it. Nobody is told to "smoke something" - the line has a name on
it. A strat does not fit in CS2's ~220 character chat line, so it goes out one player per line:

```
Mirage T: A execute
Gavin ramp: smoke jungle, entry ramp on the palace flash, take ticket
kenny ramp: trade the ramp entry, molly stairs, then clear triple and sandwich
P3 palace: smoke CT and stairs, flash over palace on the count
P4 palace: entry from palace behind the flash, plant default at ticket
P5 connector: hold connector against the mid rotate, fall back to jungle post-plant
```

The names come from your team chat - anyone who has talked there this map is a teammate, newest
voice first - and everyone else is `P3`, `P4`, `P5`. All chat is ignored for this on purpose:
putting an enemy's name on a job is worse than a slot number.

The **Strats** tab in the panel controls it:

| Setting | What it does |
| --- | --- |
| *Take orders from* | All chat, team chat, or both. Separate from where it chats normally, so it can banter in all chat but only take orders from your team. |
| *Call in* | Team chat, all chat, or wherever it was asked. |
| *Call every round* | Off by default. On, it calls one strat in freezetime, once per round, without being asked. |
| *Only near round start* | Ignores strat requests once the round is underway. |
| *Chat lines per strat* | How many lines it is allowed to spend. Six - a header plus five players - says all of it; anything that does not fit is folded into the last line rather than dropped. |
| *Give the jobs to teammates by name* | On by default. Off, everyone is `P1`-`P5`. |
| *Let players control the personality in chat* | On by default. Anyone in the chat it listens to can swap the persona with `!persona <name>`, or just tell it what it is now: "you are now a friendly operator", "from now on talk like a pirate". |
| *Ask phrases* | The words it listens for. `strat`, `strats`, `what's the plan`, `call it`, `what do we do` by default. |

In chat:

- `strat?`, `strats`, `what's the plan`, `call it` - give me a call.
- `!strat a`, `!strat b`, `!strat mid` - a call for that site, if the map has one.
- `!quiet` - shut up for two minutes. `!talk` - come back.
- `!persona toxic`, `!persona coach`, `bot be the therapist` - change its personality on the spot.
  Anything that is not a known name becomes the persona verbatim: "you are now a friendly operator
  who never swears" makes it exactly that, keeping the current style and game awareness.
  `!persona` on its own lists what it can be. Presets and anything you saved on the **Persona**
  tab count, and nicknames (`toxic`, `igl`, `silver`, `deadpan`) find the obvious one. Orders come
  from the same chat as the strat orders, and *Let players control the personality in chat* on the
  **Strats** tab turns it off.

The map and side come from Game State Integration, so install the GSI config (**Game** tab) or it
falls back to the side you picked in the panel and to map-agnostic calls. GSI is Valve's own API
and works in Premier and other official matches: it reports your map, side, round phase and health,
which is everything the strats and the dead-chat rules need. The one thing official matches hold
back is your position - CS2 only sends that while you are spectating - so callouts fill in after
you die rather than while you are alive. Covered maps are the
current Premier and FACEIT active duty pool: **Mirage, Inferno, Dust 2, Anubis, Ancient, Nuke,
Cache**. Anything else - workshop maps, deathmatch servers - gets calls that hold on any map.

## Cheater check

Off by default; switch it on in the **Cheaters** tab. The bot asks CS2 who is in the match
(`status_json` / `status` in the console log, plus Game State Integration while spectating), drops
your own account, and looks everyone else up on:

- **Steam** - VAC and game bans, account age, CS2 hours (free Steam Web API key)
- **Leetify** - Aim, Time to Damage, Head Accuracy and the bans it knows of (key optional; Data Provided by Leetify)
- **FACEIT** - cheating bans on the linked account (free FACEIT API key)
- **CSRep** - its 0-100 Trust Score, autoflag and the cheating bans it records (API key from csrep.gg)

Each source is one vote, and the list goes to all chat one line per player, e.g.
`bob: cheating per 3/4 sources (VAC ban 40d ago, Leetify Aim 98, CSRep Trust 12)`. It is posted when someone types
`!cheaters`, from **Post list in all chat**, or on its own once per match with **Auto-post**.
**Check players** shows who was found and what each source said without posting anything.
A flag from a stat site is not proof that someone cheats.

## Hearing voice comms

The **Voice** tab makes the bot listen to your speakers - the same mix you hear - transcribe it
with a local Whisper model and answer in **team chat**. Nothing is spoken back: there is no
text-to-speech and no virtual microphone, and your own microphone is never opened.

- **It is off by default.** Tick *Listen to voice comms*, pick your speakers (blank = default),
  and save.
- **The speech model downloads once.** `small.en` is about 500 MB and is fetched the first time
  somebody talks; the tab says whether it is ready, downloading, or failed. Everything else ships
  inside the Windows installer - no `pip install` required.
- **Pick what it answers.** *Everything it hears* (the default), *Only questions*, or *Only
  speech with a trigger word* such as "bot". Questions are answered even during the cooldown;
  everything else follows the reply-chance and wait-between-answers settings.
- **Starting conversations (optional).** *Talk on its own* on the Behaviour tab makes the bot chime
  in unprompted - at round start, after it dies, or when nobody has said anything for a while -
  in whatever persona it is currently playing, with a minimum gap between lines and a chance per
  occasion so it never monologues. It goes out by text, voice or both like any other team reply.
- **Talking back (optional).** *Respond with* on the Voice tab picks how team replies go out:
  text (typed in team chat), voice (spoken), or all (both); all-chat replies are always typed.
  Spoken replies use a natural neural voice - Piper (instant) or Kokoro (most human, 1-3 s a line), both on the CPU and downloaded once; the Windows speech engine is the fallback - chosen on the Speech tab played into a virtual microphone while the bot
  holds your push-to-talk key. One-time setup: press *Install the virtual
  microphone* on the Voice tab (it downloads [VB-Audio Cable](https://vb-audio.com/Cable/), the
  one piece the installer cannot bundle because it is a signed driver, and runs its setup - accept
  the prompt and restart Windows), press *Use CABLE Input*, and in CS2 → Settings → Audio set
  the microphone to *CABLE Output* with push-to-talk on the same key as the panel's *Push-to-talk
  key*. "Say mic check now" proves the chain before a match. Nothing is injected into the game:
  it is a real key press and a real microphone, just one only the bot talks into.
- **Radio commands are ignored.** "Enemy spotted", "Need backup", "Affirmative" and the rest of
  the radio and ping wheels are played through the speakers and printed in the log as `(RADIO)`
  lines; the bot recognises them (`cs2bot/radio.py`) and does not answer them, typed or heard.
- **Replies always go to team chat**, whatever the reply-channel settings say, because voice comms
  are team-only.
- **It cannot tell who spoke.** A speaker mix carries voices, gunfire and the bomb, with no names
  attached - so transcripts are rougher than chat, nobody gets credited with a line, and a voice
  transcript never earns a teammate a job in a strat.
- **Spoken orders work too.** `strat?`, "what's the plan", "bot shut up" - unticking *Follow spoken
  orders* turns that off.

The *Say this out loud* box on the tab runs a transcript through the whole path without a
microphone, which is the quickest way to see what it would answer.

Speech recognition runs on the CPU on purpose: the GPU is CS2's and the chat model's, and a
`small.en` model keeps up in real time on the CPU. If a build ever tries the GPU and Windows says
`cublas64_12.dll is not found`, the bot falls back to the CPU on its own and says so in the Voice
status.

## Teaching it callouts

CS2 tells the bot your coordinates, not that you are standing in banana. So you teach it once per
map: stand somewhere, type the name on the **Snitch** tab, and press *Record where I am standing*.
Anything within about 400 units of that point is then called by that name. Until you record
something it just says it does not know the callout - health and bomb state still work.

## Which model, and what it costs

Chat replies are one or two sentences, so a small instruct model is not much of a compromise: the
8B models are funnier, not necessary. These are the ones the panel offers, with the 4-bit quant
download size, what it takes to keep the whole model on the GPU **beside CS2** (the panel reserves
2GB for the game), and what it takes to run it on the CPU instead:

| Model | Download | VRAM (with CS2) | RAM (CPU only) |
| --- | --- | --- | --- |
| Llama 3.2 1B Instruct | 0.8GB | 1.5GB | 4GB |
| Qwen2.5 1.5B Instruct | 1.0GB | 2GB | 4GB |
| Llama 3.2 3B Instruct | 2.0GB | 3.5GB | 8GB |
| Phi-3.5 Mini Instruct | 2.2GB | 4GB | 8GB |
| Mistral 7B Instruct | 4.4GB | 6.5GB | 16GB |
| Llama 3 8B Lexi Uncensored (default) | 4.9GB | 7GB | 16GB |

Limitations worth knowing before you blame the bot:

- **A model that does not fit still runs, badly.** Layers that miss the card spill into system
  memory; a reply that took 300ms takes several seconds, and the bot misses the conversation.
- **CPU-only works.** A 1-3B model on a modern CPU answers in a second or two, which is fine for
  chat and too slow for a strat mid-round. Bump *Reply delay* rather than fighting it.
- **CS2 wants the card too.** On a 6GB GPU, a 3B model is the ceiling if you do not want the game
  to stutter; on 8GB you can run the 7-8B models.
- **Nothing is bundled.** Model weights are gigabytes and are not in the installer - the panel
  gives you the exact `ollama pull` line, or you point llama.cpp at a `.gguf` you downloaded.
- **Not enough machine for any of it?** Point the bot at Ollama on another computer (below), or
  leave it on the mock backend, which needs nothing.

## The PC froze on the first reply

That is the model being loaded onto the graphics card in the middle of a round, while CS2 already
holds most of it. Three things now stop it:

- **It loads while you are in the menu.** The model is warmed as soon as the panel starts
  (`llm.warm_on_start`); the status line says "loading the model…" and chat is skipped until it is
  ready, instead of the first reply paying the cost mid-fight.
- **It leaves half the CPU to the game.** Local inference uses half the cores by default and runs
  at a lower priority on Windows. Set `llm.n_threads` to override.
- **It will not overfill the card.** With `llm.gpu_auto` on (the default), a GGUF model goes on the
  GPU only when it fits beside CS2's 2 GB; otherwise it runs on the CPU. Ollama places its own
  models - pick a smaller one on the Model tab if it is tight.

The **GPU** tab shows what is sitting on the card right now - models Ollama still has loaded (it
keeps them for a while after use, and other assistants that start with Windows hold theirs) and
every process using GPU memory (NVIDIA only; needs `nvidia-smi`). Unload a model or end a process
there before a match. CS2, Steam, the bot itself and Windows system processes are never offered.

## Clean slate and teammates

The **Clean slate** preset is a persona that does not know it is in a game: no map, round, or
dead/alive context goes into the prompt, it just chats. Untick *Knows it is in a CS2 match* on any
persona for the same effect.

Everyone who has spoken in team chat or on voice counts as a teammate. Under **Teammates** on the
Personality tab, pick whether the bot treats them the same as everyone else, is always friendly to
them even as a toxic persona, or follows your own instructions for them.

## Running the model on another computer

A spare PC on the same network (anything with 16 GB RAM; a GPU with 8 GB makes it quick) can be
the brain, so nothing fights CS2 for the graphics card. On that PC run **CS2 Chatbot Server
Setup.exe** from the release: it installs Ollama if needed, sets it to listen on the LAN, adds a
Windows Firewall rule for TCP 11434 on the *private* network profile only, pulls the default model
and prints the address to use. On the gaming PC, Model tab → *Use a server on my network* → paste
that address. Uninstalling the server package removes the firewall rule and puts Ollama back to
localhost only. Ollama's tray app starts with Windows, so the server comes back by itself after a
reboot.

The server installer also puts **CS2 Chatbot Server** in the Start menu: a small window with an on/off switch for the AI models, the address the gaming PC should use (and the port, which updates the firewall rule), and who is connected right now.

It also installs a small **update agent** (TCP 11435, private network only). On the gaming PC, *Test server* on the Model tab shows which release the server is on; when the server is behind, an **Update server** button has it download and silently install the matching `CS2.Chatbot.Server.Setup.exe` from GitHub - so only the gaming PC needs a manual install from then on.

## Is this a cheat?

**No, and deliberately so.** The bot never touches the game's memory or process. It reads a log file
CS2 writes itself, receives the official Game State Integration feed Valve provides, and sends a
keystroke that runs an ordinary console command.

The snitch feature only ever reveals **your own** position, because that is the only thing Game
State Integration reports while you are playing. Wiring in a memory-reading tool to see other
players was considered and rejected - that would make this a cheat client and get you VAC-banned.

## Trying it without CS2

```bash
python scripts/fake_match.py /tmp/console.log      # writes fake chat lines
CS2BOT_CONFIG=/tmp/cs2bot.json cs2bot              # point the log path at /tmp/console.log
```

The *Test* tab also parses pasted log lines and generates one-off replies with no game involved.

## It is not seeing any chat

Open the *Test* tab and press **Refresh log**. It shows the path, whether the file is growing, and
every line the bot has read, with the ones it understood as chat marked.

- Nothing at all, or the file is missing: CS2 is not writing that file - check `-condebug` is in
  the launch options, restart the game, and make sure the path on the *Game* tab is the
  `console.log` next to your CS2 install.
- Lines appear but none are marked as chat: that is a parsing gap - open an issue with a couple of
  those lines.

## It writes a reply but nothing is said in game

Focus CS2, then press **Test typing into CS2** on the *Game* tab. It makes the game echo a word and
watches the console log for it, so the three failures look different:

- *the keypress did not leave Windows*: input is being refused. Usually CS2 runs as administrator
  and the bot does not - **Restart as administrator** next to the test fixes that.
- *CS2 did not run it*: the keypress landed but the key is not bound. In the game console run
  `bind "p" "exec message.cfg"` (or whichever key the panel is set to).
- *the game ran it*: delivery works, so a missing reply is the bot deciding not to speak - the
  activity feed says which rule stopped it.

---

## For developers

```bash
pip install -e ".[dev]"        # add [llama] for llama.cpp, [voice] to hear voice comms
cs2bot                         # panel on http://127.0.0.1:8420
pytest -q && ruff check . && mypy cs2bot
python scripts/build_exe.py    # one-file executable (run this on Windows)
iscc /DAppVersion=1.6.0 installer\cs2-chatbot.iss   # then wrap it in the installer
```

Settings live in `config.json` in the per-user config directory (override with `CS2BOT_CONFIG`).

| Path | Purpose |
| ---- | ------- |
| `cs2bot/engine.py` | the loop: read chat, decide, generate, send |
| `cs2bot/logtail.py` | incremental `console.log` follower (append, truncate, relaunch) |
| `cs2bot/parser.py` | chat line → `ChatMessage` (channel, sender, dead/alive, team) |
| `cs2bot/identity.py` | your name: detection, aliases, and "is this aimed at me?" |
| `cs2bot/echo.py` | recognises the bot's own lines coming back, so it cannot talk to itself |
| `cs2bot/gamestate.py` | Game State Integration listener + cfg generator |
| `cs2bot/liveness.py` | per-round memory of who is dead |
| `cs2bot/rules.py` | who may be answered, and why not |
| `cs2bot/persona.py` | prompt construction (persona + dials + live game context) |
| `cs2bot/humanize.py` | dials → sampling and post-processing |
| `cs2bot/novelty.py` | similarity check that keeps replies from repeating |
| `cs2bot/snitch.py` | what the bot is willing to give away about you |
| `cs2bot/callouts.py` | recorded map positions and nearest-spot lookup |
| `cs2bot/llm/` | llama.cpp / Ollama / mock backends |
| `cs2bot/voice/` | speaker loopback capture, speech segmenting, local Whisper |
| `cs2bot/output/` | delivery: Windows `message.cfg` + keypress, or dry run |
| `cs2bot/web/` | FastAPI panel and static UI |
