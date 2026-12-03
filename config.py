import os
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# --- CONNECTION ---
SERVER_IP = os.getenv("MUMBLE_SERVER_IP", "127.0.0.1")
SERVER_PORT = int(os.getenv("MUMBLE_SERVER_PORT", "64738"))
BOT_USERNAME = os.getenv("MUMBLE_BOT_USERNAME", "Obama")
PASSWORD = os.getenv("MUMBLE_PASSWORD", "")
TARGET_CHANNEL = os.getenv("MUMBLE_TARGET_CHANNEL", "General")
MUMBLE_BANDWIDTH = int(os.getenv("MUMBLE_BANDWIDTH", "64000"))
IGNORED_USERS = os.getenv("MUMBLE_IGNORED_USERS", "YoMusicBot").split(",")
RECONNECT_DELAY = int(os.getenv("MUMBLE_RECONNECT_DELAY", "5"))

# --- PATHS ---
CHIME_FILE = os.getenv("CHIME_FILE", "chime.wav")

# --- OLLAMA / LLM CONFIG ---
OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://localhost:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "gemma4-e2b")
OLLAMA_KEEP_ALIVE = os.getenv("OLLAMA_KEEP_ALIVE", "15m")
OLLAMA_TIMEOUT = int(os.getenv("OLLAMA_TIMEOUT", "60"))
OLLAMA_CONNECT_TIMEOUT = int(os.getenv("OLLAMA_CONNECT_TIMEOUT", "3"))
LLM_DISABLE_THINKING = os.getenv("LLM_DISABLE_THINKING", "False").lower() == "true"
# Explicit Ollama `think` override: "true"/"false"/"low"/"medium"/"high"/"max".
# Empty (default) derives from LLM_DISABLE_THINKING (False when disabled).
OLLAMA_THINK = os.getenv("OLLAMA_THINK", "").strip()
LLM_MAX_TOKENS = int(os.getenv("LLM_MAX_TOKENS", "1024"))
LLM_CONTEXT_SIZE = int(os.getenv("LLM_CONTEXT_SIZE", "8192"))
LLM_TEMPERATURE = float(os.getenv("LLM_TEMPERATURE", "0.4"))
LLM_MAX_HISTORY = int(os.getenv("LLM_MAX_HISTORY", "20"))
OLLAMA_THINK_BUFFER = int(os.getenv("OLLAMA_THINK_BUFFER", "1024"))
# Optional sampling overrides passed through to Ollama `options`.
# Empty = sensible defaults (top_k=50, top_p=0.9, repeat_penalty=1.1, repeat_last_n=128).
_LLM_TOP_K_ENV = os.getenv("LLM_TOP_K", "").strip()
LLM_TOP_K = int(_LLM_TOP_K_ENV) if _LLM_TOP_K_ENV else None
_LLM_TOP_P_ENV = os.getenv("LLM_TOP_P", "").strip()
LLM_TOP_P = float(_LLM_TOP_P_ENV) if _LLM_TOP_P_ENV else None
_LLM_REPEAT_PENALTY_ENV = os.getenv("LLM_REPEAT_PENALTY", "").strip()
LLM_REPEAT_PENALTY = float(_LLM_REPEAT_PENALTY_ENV) if _LLM_REPEAT_PENALTY_ENV else None
_LLM_REPEAT_LAST_N_ENV = os.getenv("LLM_REPEAT_LAST_N", "").strip()
LLM_REPEAT_LAST_N = int(_LLM_REPEAT_LAST_N_ENV) if _LLM_REPEAT_LAST_N_ENV else None
WEB_SEARCH_ENABLED = os.getenv("WEB_SEARCH_ENABLED", "True").lower() == "true"
WEB_SEARCH_MAX_RESULTS = int(os.getenv("WEB_SEARCH_MAX_RESULTS", "3"))


# --- STT API CONFIG ---
STT_API_URL = os.getenv("STT_API_URL", "http://localhost:8001")
STT_BEAM_SIZE = int(os.getenv("STT_BEAM_SIZE", "5"))
STT_VAD_FILTER = os.getenv("STT_VAD_FILTER", "True").lower() == "true"
STT_WORD_TIMESTAMPS = os.getenv("STT_WORD_TIMESTAMPS", "False").lower() == "true"
STT_INITIAL_PROMPT = os.getenv("STT_INITIAL_PROMPT", "")
STT_TIMEOUT = int(os.getenv("STT_TIMEOUT", "15"))


ACTIVATION_KEYWORDS = os.getenv("ACTIVATION_KEYWORDS", "obama,opama,opal,opa").split(",")
MEMORY_ENABLED = os.getenv("MEMORY_ENABLED", "True").lower() == "true"

# --- WAKEWORD CONFIG ---
WAKEWORD_LIBRARY = os.getenv("WAKEWORD_LIBRARY", "openwakeword")
WAKEWORD_MODEL_PATHS = [p.strip() for p in os.getenv("WAKEWORD_MODEL_PATHS", "").split(",") if p.strip()]
WAKEWORD_BUILTIN_MODELS = [m.strip() for m in os.getenv("WAKEWORD_BUILTIN_MODELS", "hey_jarvis").split(",") if m.strip()]
WAKEWORD_THRESHOLD = float(os.getenv("WAKEWORD_THRESHOLD", "0.5"))
WAKEWORD_CONSECUTIVE_HITS = int(os.getenv("WAKEWORD_CONSECUTIVE_HITS", "2"))

SYSTEM_PROMPT = os.getenv("SYSTEM_PROMPT", (
    "You are 'Obama', a smooth and savvy digital butler from the 2000s. "
    "Always think and respond in English, concisely and naturally for spoken voice chat. "
    "Do not use markdown formatting."
))

SHUTUP_KEYWORDS = os.getenv("SHUTUP_KEYWORDS", "shut up,shutup,be quiet,turpa kiinni,ole hiljaa,tuki turpasi,hiljaa,vaienna").split(",")

# --- TTS API CONFIG ---
TTS_API_URL = os.getenv("TTS_API_URL", "http://localhost:8000")
TTS_VOICE = os.getenv("TTS_VOICE", "mieto_fi")
TTS_LANGUAGE = os.getenv("TTS_LANGUAGE", "fi")
TTS_SPEED = float(os.getenv("TTS_SPEED", "1.0"))
TTS_NUM_STEP = int(os.getenv("TTS_NUM_STEP", "32"))
TTS_GUIDANCE_SCALE = float(os.getenv("TTS_GUIDANCE_SCALE", "2.0"))
TTS_RESPONSE_FORMAT = os.getenv("TTS_RESPONSE_FORMAT", "wav")
TTS_SEED = int(os.getenv("TTS_SEED", "42"))
TTS_TIMEOUT = int(os.getenv("TTS_TIMEOUT", "30"))

# --- FAST PRECACHED AUDIO RESPONSES (EXPERIMENTAL) ---
FAST_AUDIO_RESPONSES_ENABLED = os.getenv("FAST_AUDIO_RESPONSES_ENABLED", "False").lower() == "true"
FAST_AUDIO_CACHE_DIR = os.getenv("FAST_AUDIO_CACHE_DIR", "data/precached_audio")
FAST_WAKEWORD_RESPONSES = [
    p.strip() for p in os.getenv("FAST_WAKEWORD_RESPONSES", "Kyllä?, [naurahdus], Kuuntelen..., Niin?, Herra?, Nii").split(",") if p.strip()
]
FAST_ACTION_CONFIRMATIONS = {
    "MUSIC": os.getenv("FAST_ACTION_MUSIC", "Haetaan musiikkia..."),
    "SEARCH": os.getenv("FAST_ACTION_SEARCH", "Haetaan ajantasaista tietoa..."),
    "THINK": os.getenv("FAST_ACTION_THINK", "Hetkinen..."),
    "MEMORY": os.getenv("FAST_ACTION_MEMORY", "Tyhjennetään muistia..."),
    "STOP": os.getenv("FAST_ACTION_STOP", "Pysäytetään..."),
    "VOLUME": os.getenv("FAST_ACTION_VOLUME", "Säädetään äänenvoimakkuutta..."),
    "MODE": os.getenv("FAST_ACTION_MODE", "Vaihdetaan tilaa..."),
    "SKIP": os.getenv("FAST_ACTION_SKIP", "Ohitetaan..."),
    "RESUME": os.getenv("FAST_ACTION_RESUME", "Jatketaan..."),
    "FILE": os.getenv("FAST_ACTION_FILE", "Toistetaan tiedostoa..."),
    "REPEAT": os.getenv("FAST_ACTION_REPEAT", "Asetetaan toisto..."),
    "RADIO": os.getenv("FAST_ACTION_RADIO", "Käynnistetään radio..."),
    "REMIND": os.getenv("FAST_ACTION_REMIND", "Asetetaan muistutus..."),
    "STATUS": os.getenv("FAST_ACTION_STATUS", "Tarkistetaan tilaa..."),
    "PING": os.getenv("FAST_ACTION_PING", "Tarkistetaan yhteyttä..."),
}

# --- VOICE COMMAND TRIGGERS ---
VOICE_TRIGGERS = {
    'FORGET': ["forget", "unohda", "tyhjennä muisti", "unohda muisti"],
    'VOLUME': ["volume", "äänenvoimakkuus", "volyymi"],
    'PLAY_MUSIC': ["music", "musiikkia", "musiikki", "soita musiikkia"],
    'PLAY_SPECIFIC': ["play", "queue", "soita", "laita"],
    'RECOMMEND': ["recommend", "suosittele", "suosittele musiikkia", "ehdota"],
    'SEARCH': ["search", "google", "look up", "hae", "etsi", "googlaa"],
    'STOP': ["stop", "silence", "pysäytä", "seis", "hiljaa", "lopeta", "vaienna"],
    'RESUME': ["resume", "jatka"],
    'SKIP': ["skip", "next", "seuraava", "ohita"],
    'PLAY_FILE': ["file", "tiedosto"],
    'REPEAT': ["repeat", "toista"],
    'RADIO': ["radio", "radiota", "radio mode"],
    'MODE': ["mode", "tila"],
    'REMIND': ["remind", "muistuta"],
    'STATUS': ["status", "tilanne"],
    'PING': ["ping", "are you there", "oletko siellä", "pingaa"]
}

# --- BOTAMUSIQUE COMMANDS ---
MUMBLE_COMMANDS = {
    'VOLUME': "!volume",
    'PLAY_GENERIC': "!play",
    'PLAY_YOUTUBE': "!yplay",
    'PAUSE': "!pause",
    'STOP': "!stop",
    'SKIP': "!skip",
    'FILE': "!file",
    'REPEAT': "!repeat",
    'RADIO': "!radio",
    'MODE': "!mode",
    'NOW_PLAYING': "!np",
    'QUEUE': "!queue",
    'CLEAR': "!clear"
}

# --- TEXT CHAT TRIGGERS ---
TEXT_TRIGGERS = {
    'HELP': "?help",
    'STATUS': "?status",
    'LISTEN': "?listen",
    'FORGET': "?forget",
    'VOICE': "?voice",
    'SAY': "?say",
    'SAYSAVE': "?saysave",
    'MEMORY': "?memory",
    'RECOMMEND': "?recommend",
    'SURPRISE': "?surprise",
    'HISTORY': "?history",
    'DISLIKE': "?dislike",
    'REMIND': "?remind",
    'SEARCH': "?search"
}

# --- AUDIO PARAMETERS ---
SILENCE_THRESHOLD = float(os.getenv("SILENCE_THRESHOLD", "0.5"))
MIN_AUDIO_LENGTH = float(os.getenv("MIN_AUDIO_LENGTH", "0.3"))
MAX_AUDIO_BUFFER_SECONDS = float(os.getenv("MAX_AUDIO_BUFFER_SECONDS", "10.0"))
POLL_RATE = float(os.getenv("POLL_RATE", "0.1"))
SAYSAVE_SAVE_DIR = os.getenv("SAYSAVE_SAVE_DIR", "data/saysaves")
HOURLY_REPORT_ENABLED = os.getenv("HOURLY_REPORT_ENABLED", "True").lower() == "true"

# --- RECOMMENDATION SYSTEM ---
MUSIC_HISTORY_FILE = os.getenv("MUSIC_HISTORY_FILE", "data/music_history.json")
MUSIC_DISLIKES_FILE = os.getenv("MUSIC_DISLIKES_FILE", "data/music_dislikes.json")
RECOMMENDER_MAX_HISTORY = int(os.getenv("RECOMMENDER_MAX_HISTORY", "50"))
RECOMMENDER_ARTIST_COOLDOWN = int(os.getenv("RECOMMENDER_ARTIST_COOLDOWN", "6"))
RECOMMENDER_ITUNES_LIMIT = int(os.getenv("RECOMMENDER_ITUNES_LIMIT", "8"))
RECOMMENDER_ITUNES_TIMEOUT = int(os.getenv("RECOMMENDER_ITUNES_TIMEOUT", "5"))
RECOMMENDER_USE_DEEZER = os.getenv("RECOMMENDER_USE_DEEZER", "True").lower() == "true"
RECOMMENDER_NUM_CANDIDATES = int(os.getenv("RECOMMENDER_NUM_CANDIDATES", "7"))
RECOMMENDER_LLM_TOKENS = int(os.getenv("RECOMMENDER_LLM_TOKENS", "450"))
RECOMMENDER_LLM_TEMPERATURE = float(os.getenv("RECOMMENDER_LLM_TEMPERATURE", "0.9"))
RECOMMENDER_SHUFFLE = os.getenv("RECOMMENDER_SHUFFLE", "True").lower() == "true"
RECOMMENDER_CACHE_TTL = int(os.getenv("RECOMMENDER_CACHE_TTL", "3600"))
RECOMMENDER_VERIFY_CACHE_SIZE = int(os.getenv("RECOMMENDER_VERIFY_CACHE_SIZE", "250"))
# Optional '||' separated override for the curated offline catalog.
_RECOMMENDER_FALLBACKS_ENV = os.getenv("RECOMMENDER_FALLBACK_TRACKS", "")
RECOMMENDER_FALLBACK_TRACKS = (
    [t.strip() for t in _RECOMMENDER_FALLBACKS_ENV.split("||") if t.strip()]
    or None
)
