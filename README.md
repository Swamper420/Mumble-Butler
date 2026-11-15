# Mumble Butler 🎩

A voice-activated AI butler for Mumble. Listens for a wake word, transcribes speech, processes requests with a local LLM, speaks back via TTS, and controls music — all on your own hardware.

## Features

| Category | Details |
|---|---|
| 🎙️ **Speech-to-Text** | External REST STT API (`POST /api/v1/transcribe`) serving Whisper / CTranslate2 models (e.g. `RASMUS/whisper-large-v3-turbo-finnish-ct2`) |
| 🔔 **Wake Word** | [openWakeWord](https://github.com/dscripka/openWakeWord) with real-time streaming detection |
| 🧠 **LLM API** | External [Ollama](https://ollama.com) API with streaming responses, `think` control + thinking-tag stripping (LFM3/Qwen3/R1 ready) |
| 🗣️ **Text-to-Speech** | OpenAI-compatible TTS API with custom voice selection and sentence-level streaming |
| 🎵 **Music** | YouTube playback, LLM DJ recommendations with best-match iTunes resolution, history-aware dedup with variety, instant fast-path for named tracks — all via [botamusique](https://github.com/azlux/botamusique) |
| 💬 **Dual Interface** | Full command set via both voice and Mumble text chat |
| 🕒 **Hourly Reports** | Context-aware room status updates based on who's present and recent conversation |
| ⏰ **Reminders** | Natural language spoken reminders (`remind me in 10 minutes about standup`) |
| 🌐 **Web Search** | Live DuckDuckGo web search integration to answer questions with real-time up-to-date internet info |

## Quick Start

```bash
# 1. Install (requires uv: https://docs.astral.sh/uv/ — Python 3.11 is pinned
#    in .python-version because openwakeword's tflite-runtime dependency has
#    no wheels for Python 3.12+)
uv sync                          # creates .venv and installs dependencies

# also needed: ffmpeg, a running Mumble server

# 2. Configure
cp .env.example .env              # edit with your server details + Ollama settings

# 3. Ensure Ollama is running and pull your preferred model
ollama pull lfm3             # Liquid AI LFM3-1.7B (~1 GB, 256K context, recommended)
# ollama run gemma4-e2b   # or any other Ollama model via OLLAMA_MODEL

# 4. Run
uv run python main.py
```

## Architecture

```
main.py → MadnessBot (bot.py)
├── Brain         — LLM inference, memory, music recommendations
├── Ear           — External STT REST API client
├── Voice         — External OpenAI-compatible TTS API
├── AudioManager  — Voice activity detection & per-user buffering
├── WakewordDetector — openWakeWord streaming detection
├── VoiceHandler  — Voice command routing
└── TextHandler   — Text chat command routing
```

**Async workers:** `tts_worker` (TTS queue → Mumble audio) · `audio_processing_worker` (voice clips → STT → command routing) · `hourly_report_worker` (periodic announcements)

## Commands

### Voice (say the wake word first)

| Command | Action |
|---|---|
| `<wake> <anything>` | Free-form LLM conversation |
| `<wake> play <query>` / `queue <query>` | YouTube playback (concrete tracks play verbatim; moods like "something chill" or "jazz" go to the DJ instead) |
| `<wake> music` | Random LLM-recommended song |
| `<wake> recommend <vibe>` | Curated recommendation |
| `<wake> more like this` / `surprise me` | Recommendation based on the last track / random pick |
| `<wake> stop` / `skip` / `repeat <n>` | Playback control |
| `<wake> volume <0-100>` / `mode <name>` | Volume & mode |
| `<wake> search <query>` | Live web search query |
| `<wake> remind me in <n> <unit> about <x>` | Spoken reminder |
| `<wake> forget` / `status` / `ping` | Memory, status, connectivity |
| `<wake> shut up` | Immediately stop speaking |

### Text Chat

| Command | Action |
|---|---|
| `?help` | List commands |
| `?status` | System health & uptime |
| `?search <query>` | Real-time web search summary |
| `?say <text>` | Speak arbitrary text |
| `?voice <name>` | Change TTS voice |
| `?prompt <text>` / `?prompt reset` | Dynamic system prompt |
| `?memory` / `?forget` / `?undo` | Memory controls |
| `?listen` | Toggle voice listening |
| `?play` `?stop` `?pause` `?resume` `?skip` `?clear` `?queue` `?now` | Music controls (`?play` with a mood/genre routes to the DJ) |
| `?volume <0-100>` / `?repeat <n>` / `?mode <name>` | Playback settings |
| `?recommend <vibe> [count]` | LLM music recommendation (up to 5 tracks queued) |
| `?surprise` / `?history` / `?dislike` | Random pick / recently played / skip + avoid last track |
| `?ping` | Pong! |

### TTS Voices

Dynamic voice IDs fetched via external TTS REST API (`GET /api/v1/voices`). Switch active voice using `?voice <name>`.

## Configuration

All settings via `.env` or environment variables. See [config.py](config.py) for defaults.

<details>
<summary><strong>Full variable reference</strong></summary>

| Variable | Default | Description |
|---|---|---|
| **Connection** | | |
| `MUMBLE_SERVER_IP` | `127.0.0.1` | Mumble server address |
| `MUMBLE_SERVER_PORT` | `64738` | Server port |
| `MUMBLE_BOT_USERNAME` | `Obama` | Bot display name |
| `MUMBLE_PASSWORD` | | Server password |
| `MUMBLE_TARGET_CHANNEL` | `General` | Channel to join |
| `MUMBLE_IGNORED_USERS` | `YoMusicBot` | Comma-separated ignore list |
| `MUMBLE_RECONNECT_DELAY` | `5` | Reconnect delay (seconds) |
| **LLM** | | |
| `OLLAMA_HOST` | `http://localhost:11434` | Ollama API endpoint address |
| `OLLAMA_MODEL` | `gemma4-e2b` | Ollama model name (`lfm3`, `qwen3:8b`, `deepseek-r1:8b`, …) |
| `LLM_DISABLE_THINKING` | `True` | Send `"think": false` to Ollama; strip `<think>` blocks from outputs |
| `OLLAMA_THINK` | | Explicit think override (`true`/`false`/`low`/`medium`/`high`/`max`); empty = derived from `LLM_DISABLE_THINKING` |
| `LLM_TOP_K` / `LLM_TOP_P` / `LLM_REPEAT_PENALTY` | | Sampling overrides (LFM3 defaults to `top_k=50`, `repeat_penalty=1.1` when empty) |
| `LLM_MAX_TOKENS` | `1024` | Max tokens per response |
| `LLM_CONTEXT_SIZE` | `2000` | Context window size (LFM3 supports up to 256K — raise if you have RAM/VRAM) |
| **Speech Recognition** | | |
| `STT_API_URL` | `http://localhost:8001` | STT REST API endpoint URL (`POST /api/v1/transcribe`) |
| `STT_BEAM_SIZE` | `5` | Beam size for search decoding |
| `STT_VAD_FILTER` | `True` | Enable VAD silence filtering |
| `STT_WORD_TIMESTAMPS` | `False` | Include word-level timestamps |
| `STT_INITIAL_PROMPT` | | Context or style prompt for transcription |
| `STT_TIMEOUT` | `15` | Request timeout in seconds |
| **Wake Word** | | |
| `WAKEWORD_LIBRARY` | `openwakeword` | Wake word engine |
| `WAKEWORD_MODEL_PATHS` | | Comma-separated custom model paths |
| `WAKEWORD_BUILTIN_MODELS` | `hey_jarvis` | Builtin openWakeWord models |
| `WAKEWORD_THRESHOLD` | `0.5` | Detection threshold |
| `ACTIVATION_KEYWORDS` | `obama,opama,opal,opa` | Keyword fallback list |
| **TTS & Voice API** | | |
| `TTS_API_URL` | `http://localhost:8000` | Base URL for external TTS server (`POST /api/v1/tts`) |
| `TTS_VOICE` | `mieto_fi` | Default voice identifier |
| `TTS_LANGUAGE` | `fi` | Target TTS synthesis language |
| `TTS_SPEED` | `1.0` | Speech playback rate multiplier |
| `TTS_NUM_STEP` | `32` | Diffusion synthesis step count |
| `TTS_GUIDANCE_SCALE` | `2.0` | Guidance scale multiplier |
| `TTS_RESPONSE_FORMAT` | `wav` | Returned audio format |
| `TTS_SEED` | `42` | Random seed for synthesis reproducible output |
| `TTS_TIMEOUT` | `30` | Request timeout in seconds |
| **Audio** | | |
| `SILENCE_THRESHOLD` | `0.5` | Silence gap to end clip (seconds) |
| `MIN_AUDIO_LENGTH` | `0.3` | Minimum clip length (seconds) |
| `POLL_RATE` | `0.1` | Audio poll interval (seconds) |
| `CHIME_FILE` | `chime.wav` | Activation chime sound |
| **Other** | | |
| `MEMORY_ENABLED` | `True` | Conversation memory |
| `SYSTEM_PROMPT` | *(see config.py)* | LLM system prompt |
| `MUSIC_HISTORY_FILE` | `data/music_history.json` | Recommendation history |
| `RECOMMENDER_MAX_HISTORY` | `50` | Max history entries |
| `RECOMMENDER_ITUNES_LIMIT` | `5` | iTunes candidates scored per query |
| `RECOMMENDER_ITUNES_TIMEOUT` | `5` | iTunes request timeout (seconds) |
| `RECOMMENDER_NUM_CANDIDATES` | `5` | LLM DJ candidates per recommendation |
| `RECOMMENDER_LLM_TOKENS` | `400` | Max tokens for the DJ prompt |
| `RECOMMENDER_LLM_TEMPERATURE` | `0.8` | DJ creativity |
| `RECOMMENDER_SHUFFLE` | `True` | Vary picks instead of always the first candidate |
| `RECOMMENDER_CACHE_TTL` | `3600` | iTunes verification cache TTL (seconds) |

</details>

## Music Integration

Requires [botamusique](https://github.com/azlux/botamusique) running in the same Mumble channel. The bot sends botamusique chat commands (`!yplay`, `!stop`, `!skip`, `!volume`, etc.) to control playback.

## Tests

```bash
uv run pytest tests/
```
