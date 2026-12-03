"""Catalog-first music recommendation and verification engine.

Guarantees
----------
1. **Real songs always**: Every track returned by this module comes from a
   verified live music catalog (iTunes Search API / Deezer Public API) or
   the curated real-song catalog in :mod:`modules.music_catalog`. Unverified
   LLM hallucinations and raw mood phrases are strictly rejected—never echoed
   back as tracks.
2. **High variance**: Combines multi-source catalog discovery (Deezer search,
   Deezer related-artist graphs, Deezer charts, iTunes search with randomized
   offsets), rotating exploration seeds, track history cooldown, artist
   cooldown, dislike blocklisting, and diversity-aware sampling.
"""

from dataclasses import dataclass
import json
import os
import random
import re
import threading
import time
import unicodedata

import requests

import config
from modules.music_catalog import (
    CURATED_CATALOG,
    EXPLORATION_SEEDS,
    FAVORITE_ARTISTS,
    FAVORITE_SEED_TAGS,
    QUERY_EXPANSIONS,
)


# --- Normalization & filtering patterns ------------------------------------

SQUARE_BRACKETS_RE = re.compile(r'\[.*?\]')
NOISE_PARENS_RE = re.compile(
    r'\((?:[^\)]*(?:remaster|remix|live|deluxe|version|edition|feat|ft|audio|video|'
    r'edit|mix|official|lyric|visualizer|extended|radio|single|album|bonus|'
    r'explicit|acoustic|instrumental|karaoke|mono|stereo|anniversary)[^\)]*)\)',
    re.IGNORECASE,
)
TRAILING_REMASTER_RE = re.compile(
    r'\s*[-–—]\s*(?:\d{4}\s+)?(?:remaster(?:ed)?|radio edit|single version|'
    r'album version|original mix|mono|stereo|deluxe).*$',
    re.IGNORECASE,
)
FEAT_CLAUSE_RE = re.compile(
    r'\b(?:featuring|feat|ft)\.?\s+[^\s\-,;]+(?:\s+[^\s\-,;&]+){0,3}',
    re.IGNORECASE,
)
NON_ALPHANUM_RE = re.compile(r'[^a-z0-9\s]')
DASH_RE = re.compile(r'[–—−]')

SIMILAR_PREFIX_RE = re.compile(
    r'^(?:more\s+like|similar\s+to|like|songs?\s+like|tracks?\s+like|'
    r'samanlaista\s+kuin|lisää\s+tämän\s+tapaista\s+kuin)\s+(.+)$',
    re.IGNORECASE,
)

#: Queries that carry no musical information on their own.
GENERIC_TERMS = frozenset({
    "random music", "music", "song", "songs", "tune", "tunes",
    "satunnainen musiikki", "musiikki", "musiikkia", "biisi", "kappale",
    "jotain", "jotain hyvää", "jotain hyvaa", "something", "anything",
    "whatever", "surprise me", "yllätä minut", "yllata minut", "yllätä", "yllata",
    "recommend", "recommend a song", "recommend music", "recommend a good song",
    "recommend a good song for the room", "play music", "good music",
})

#: Substrings that indicate karaoke/tribute/spam tracks rather than real originals.
JUNK_MARKERS = (
    "karaoke",
    "backing track",
    "in the style of",
    "made famous by",
    "originally performed by",
    "tribute to",
    "tribute band",
    "ringtone",
    "lullaby rendition",
    "lullaby version",
    "rockabye baby",
    "music box version",
    "8-bit",
    "8 bit",
    "chiptune",
    "sped up",
    "slowed + reverb",
    "slowed and reverb",
    "nightcore",
    "track commentary",
    "audio commentary",
    "interview",
    "sound effect",
    "workout mix",
    "megamix",
    "non-stop mix",
    "instrumental tribute",
)

#: Backward-compatible list of canonical fallback strings.
CURATED_FALLBACKS = [f"{artist} - {title}" for artist, title, _ in CURATED_CATALOG]

_GENERIC_NORMALIZED = None


def _strip_accents(text: str) -> str:
    """Fold Unicode diacritics to plain ASCII equivalents for matching."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _generic_normalized():
    global _GENERIC_NORMALIZED
    if _GENERIC_NORMALIZED is None:
        _GENERIC_NORMALIZED = set()
        for term in GENERIC_TERMS:
            folded = _strip_accents(term.lower())
            norm = NON_ALPHANUM_RE.sub(' ', folded).strip()
            _GENERIC_NORMALIZED.add(' '.join(norm.split()))
    return _GENERIC_NORMALIZED


@dataclass(frozen=True)
class Track:
    """A verified real music track from a catalog source."""

    artist: str
    title: str
    source: str = "catalog"  # "itunes", "deezer", "verified_llm", "curated"
    genre: str = ""
    popularity: int = 0
    duration_sec: int = 0
    weight: float = 1.0

    @property
    def canonical(self) -> str:
        return f"{self.artist} - {self.title}"


class MusicRecommender:
    """Catalog-first music verifier, discoverer, and diversity-aware selector."""

    ITUNES_SEARCH_URL = "https://itunes.apple.com/search"
    DEEZER_API_BASE = "https://api.deezer.com"

    def __init__(self, history_file=None, max_history=None, dislikes_file=None):
        self.history_file = history_file or config.MUSIC_HISTORY_FILE
        self.max_history = max_history or config.RECOMMENDER_MAX_HISTORY
        if dislikes_file is not None:
            self.dislikes_file = dislikes_file
        elif history_file is not None:
            stem, ext = os.path.splitext(history_file)
            self.dislikes_file = f"{stem}_dislikes{ext or '.json'}"
        else:
            self.dislikes_file = getattr(
                config, "MUSIC_DISLIKES_FILE", "data/music_dislikes.json"
            )

        self.lock = threading.RLock()
        self._history = []
        self._normalized_set = set()
        self.history = self._load_history()

        self._disliked = self._load_dislikes()
        self._recent_seed_indices = []

        self.session = requests.Session()
        self.session.headers.setdefault("User-Agent", "MumbleButler/2.0")

        # Cache: key -> (value, timestamp)
        self._verify_cache = {}
        self._cache_order = []

    # --- History & dislikes persistence ------------------------------------

    @property
    def history(self):
        return self._history

    @history.setter
    def history(self, value):
        self._history = list(value or [])
        self._normalized_set = {self._normalize_track(h) for h in self._history}

    def _load_history(self):
        if os.path.exists(self.history_file):
            try:
                with open(self.history_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                if isinstance(data, list):
                    tracks = []
                    for entry in data:
                        t = entry.get("track") if isinstance(entry, dict) else entry
                        if isinstance(t, str) and t.strip():
                            tracks.append(t.strip())
                    return tracks[-self.max_history:]
            except Exception as e:
                print(f"⚠️ Error loading music history: {e}")
        return []

    def _save_history(self):
        try:
            directory = os.path.dirname(self.history_file)
            if directory:
                os.makedirs(directory, exist_ok=True)
            tmp_path = self.history_file + ".tmp"
            with open(tmp_path, 'w', encoding='utf-8') as f:
                json.dump(self.history, f, ensure_ascii=False)
            os.replace(tmp_path, self.history_file)
        except Exception as e:
            print(f"⚠️ Error saving music history: {e}")

    def _load_dislikes(self):
        if self.dislikes_file and os.path.exists(self.dislikes_file):
            try:
                with open(self.dislikes_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                if isinstance(data, list):
                    return {
                        self._normalize_track(t)
                        for t in data
                        if isinstance(t, str) and t.strip()
                    }
            except Exception as e:
                print(f"⚠️ Error loading music dislikes: {e}")
        return set()

    def _save_dislikes(self):
        if not self.dislikes_file:
            return
        try:
            directory = os.path.dirname(self.dislikes_file)
            if directory:
                os.makedirs(directory, exist_ok=True)
            tmp_path = self.dislikes_file + ".tmp"
            with open(tmp_path, 'w', encoding='utf-8') as f:
                json.dump(sorted(self._disliked), f, ensure_ascii=False)
            os.replace(tmp_path, self.dislikes_file)
        except Exception as e:
            print(f"⚠️ Error saving music dislikes: {e}")

    def _refresh_index(self):
        self._normalized_set = {self._normalize_track(h) for h in self._history}

    def add_to_history(self, track_name):
        """Append a track (MRU). Thread-safe, dedups case/noise-insensitively."""
        if not track_name or not track_name.strip():
            return
        track_name = track_name.strip()
        with self.lock:
            norm = self._normalize_track(track_name)
            self._history = [
                h for h in self._history if self._normalize_track(h) != norm
            ]
            self._history.append(track_name)
            if len(self._history) > self.max_history:
                self._history = self._history[-self.max_history:]
            self._refresh_index()
            self._save_history()

    def remove_from_history(self, track_name):
        """Remove a track from history. Returns True if it was present."""
        if not track_name:
            return False
        with self.lock:
            norm = self._normalize_track(track_name)
            before = len(self._history)
            self._history = [
                h for h in self._history if self._normalize_track(h) != norm
            ]
            if len(self._history) != before:
                self._refresh_index()
                self._save_history()
                return True
            return False

    def dislike_track(self, track_name):
        """Blocklist a track so the recommender avoids suggesting it again."""
        if not track_name or not track_name.strip():
            return False
        norm = self._normalize_track(track_name)
        if not norm:
            return False
        with self.lock:
            self._disliked.add(norm)
            self._save_dislikes()
            return True

    def is_disliked(self, track_name) -> bool:
        norm = self._normalize_track(track_name)
        if not norm:
            return False
        with self.lock:
            return norm in self._disliked

    def clear_history(self):
        with self.lock:
            self._history = []
            self._normalized_set = set()
            self._save_history()

    def get_history(self, count=None):
        """Most recent tracks first (for ?history)."""
        with self.lock:
            hist = list(reversed(self._history))
        return hist[:count] if count else hist

    def get_recent_artists(self, window=None):
        """Return set of normalized artist names from the most recent tracks."""
        if window is None:
            window = getattr(config, 'RECOMMENDER_ARTIST_COOLDOWN', 6)
        window = max(0, int(window))
        if window == 0:
            return set()
        with self.lock:
            recent = self._history[-window:]
        artists = set()
        for entry in recent:
            artist, _ = self._split_artist_title(entry)
            norm_a = self._normalize_track(artist)
            if norm_a:
                artists.add(norm_a)
        return artists

    @property
    def last_played(self):
        with self.lock:
            return self._history[-1] if self._history else None

    # --- Normalization & text helpers --------------------------------------

    def _normalize_track(self, track_name):
        if not track_name:
            return ""
        text = DASH_RE.sub('-', str(track_name)).lower().strip()
        text = SQUARE_BRACKETS_RE.sub('', text)
        text = NOISE_PARENS_RE.sub('', text)
        text = TRAILING_REMASTER_RE.sub('', text)
        text = FEAT_CLAUSE_RE.sub('', text)
        text = _strip_accents(text)
        text = NON_ALPHANUM_RE.sub(' ', text)
        return ' '.join(text.split())

    def _clean_display_title(self, title: str) -> str:
        """Clean noisy remaster/deluxe suffixes from catalog titles for display."""
        if not title:
            return ""
        cleaned = SQUARE_BRACKETS_RE.sub('', title).strip()
        cleaned = NOISE_PARENS_RE.sub('', cleaned).strip()
        cleaned = TRAILING_REMASTER_RE.sub('', cleaned).strip()
        cleaned = re.sub(r'\s{2,}', ' ', cleaned).strip()
        return cleaned if len(cleaned) >= 2 else title.strip()

    def _split_artist_title(self, track_str):
        """Split 'Artist - Title' (any dash variant) or 'Title by Artist'."""
        if not track_str:
            return "", ""
        cleaned = DASH_RE.sub('-', track_str).strip().strip('"\'“”‘’')
        if ' - ' in cleaned:
            artist, _, title = cleaned.partition(' - ')
            return artist.strip(), title.strip()
        m = re.match(r'^\s*(.+?)\s+by\s+(.+?)\s*$', cleaned, re.IGNORECASE)
        if m:
            return m.group(2).strip(), m.group(1).strip()
        return "", cleaned.strip()

    def is_generic_query(self, track_str):
        if not track_str:
            return True
        norm = self._normalize_track(track_str)
        return not norm or norm in _generic_normalized()

    def is_in_history(self, track_name):
        return self._normalize_track(track_name) in self._normalized_set

    def _is_junk_track(self, artist: str, title: str, duration_sec: int = 0,
                       query_hint: str = "") -> bool:
        """Return True if track looks like karaoke/tribute/ringtone/spam."""
        combined = f"{artist} {title}".lower()
        hint_lower = (query_hint or "").lower()
        for marker in JUNK_MARKERS:
            if marker in combined and marker not in hint_lower:
                return True
        if duration_sec and duration_sec > 0:
            if duration_sec < 45:
                return True
            if duration_sec > 900 and "classical" not in hint_lower and "ambient" not in hint_lower:
                return True
        return False

    # --- Caching -----------------------------------------------------------

    def _cache_get(self, key):
        with self.lock:
            entry = self._verify_cache.get(key)
            if not entry:
                return None, False
            value, ts = entry
            ttl = getattr(config, 'RECOMMENDER_CACHE_TTL', 3600)
            if value is None and (time.time() - ts) > min(ttl, 300):
                self._verify_cache.pop(key, None)
                return None, False
            if value is not None and (time.time() - ts) > ttl:
                self._verify_cache.pop(key, None)
                return None, False
            return value, True

    def _cache_put(self, key, value):
        max_size = getattr(config, 'RECOMMENDER_VERIFY_CACHE_SIZE', 250)
        with self.lock:
            if key not in self._verify_cache:
                self._cache_order.append(key)
                while len(self._cache_order) > max_size:
                    oldest = self._cache_order.pop(0)
                    self._verify_cache.pop(oldest, None)
            self._verify_cache[key] = (value, time.time())

    # --- Strict verification scoring ---------------------------------------

    def _token_overlap(self, query_tokens: set, cand_tokens: set) -> float:
        if not query_tokens or not cand_tokens:
            return 0.0
        return len(query_tokens & cand_tokens) / len(query_tokens)

    def _strict_match_score(self, query: str, artist: str, title: str) -> float:
        """Strict match score between a query and a catalog candidate.

        Returns 0.0 when the candidate does NOT genuinely match the query
        (preventing hallucinated titles from matching another song by the
        same artist).
        """
        q_artist, q_title = self._split_artist_title(query)
        cand_artist_norm = self._normalize_track(artist)
        cand_title_norm = self._normalize_track(title)
        if not cand_artist_norm or not cand_title_norm:
            return 0.0

        cand_artist_tokens = set(cand_artist_norm.split())
        cand_title_tokens = set(cand_title_norm.split())
        cand_all_tokens = cand_artist_tokens | cand_title_tokens

        if q_artist and q_title:
            qa_norm = self._normalize_track(q_artist)
            qt_norm = self._normalize_track(q_title)
            qa_tokens = set(qa_norm.split())
            qt_tokens = set(qt_norm.split())
            if not qa_tokens or not qt_tokens:
                return 0.0

            artist_ov = self._token_overlap(qa_tokens, cand_artist_tokens)
            title_ov = self._token_overlap(qt_tokens, cand_title_tokens)

            # Allow substring match for short/compound artist or title names
            artist_sub = (qa_norm in cand_artist_norm or cand_artist_norm in qa_norm)
            title_sub = (qt_norm in cand_title_norm or cand_title_norm in qt_norm)

            artist_ok = (artist_ov >= 0.6) or artist_sub
            title_ok = (title_ov >= 0.6) or title_sub
            if not (artist_ok and title_ok):
                return 0.0

            score = artist_ov + title_ov
            if qa_norm == cand_artist_norm:
                score += 0.5
            if qt_norm == cand_title_norm:
                score += 0.5
            return score

        # Single-string query without ' - ' / 'by'
        q_norm = self._normalize_track(query)
        q_tokens = set(q_norm.split())
        if not q_tokens:
            return 0.0
        all_ov = self._token_overlap(q_tokens, cand_all_tokens)
        title_ov = self._token_overlap(q_tokens, cand_title_tokens)
        if all_ov < 0.75 or title_ov < 0.4:
            return 0.0
        score = all_ov + 0.5 * title_ov
        if q_norm == cand_title_norm or q_norm == f"{cand_artist_norm} {cand_title_norm}":
            score += 0.5
        return score

    # --- Catalog backends: iTunes & Deezer ---------------------------------

    def _http_get_json(self, url, params=None, timeout=None):
        if timeout is None:
            timeout = getattr(config, 'RECOMMENDER_ITUNES_TIMEOUT', 5)
        response = self.session.get(url, params=params, timeout=timeout)
        response.raise_for_status()
        return response.json()

    def search_itunes(self, query: str, limit: int = 20, offset: int = 0,
                      country: str = None) -> list:
        """Search iTunes for real songs. Returns a list of Track objects."""
        if not query or not query.strip():
            return []
        params = {
            "term": query.strip(),
            "limit": max(1, min(50, int(limit))),
            "entity": "song",
            "media": "music",
        }
        if offset and offset > 0:
            params["offset"] = int(offset)
        if country:
            params["country"] = country

        try:
            data = self._http_get_json(self.ITUNES_SEARCH_URL, params=params)
        except Exception as e:
            print(f"⚠️ iTunes search error for '{query}': {e}")
            return []

        results = data.get("results") or []
        tracks = []
        for item in results:
            if not isinstance(item, dict):
                continue
            kind = (item.get("kind") or "song").lower()
            if kind and kind != "song":
                continue
            artist = (item.get("artistName") or "").strip()
            raw_title = (item.get("trackName") or "").strip()
            if not artist or not raw_title:
                continue
            duration_ms = item.get("trackTimeMillis") or 0
            duration_sec = int(duration_ms // 1000) if duration_ms else 0
            if self._is_junk_track(artist, raw_title, duration_sec, query_hint=query):
                continue
            title = self._clean_display_title(raw_title)
            tracks.append(Track(
                artist=artist,
                title=title,
                source="itunes",
                genre=(item.get("primaryGenreName") or "").strip(),
                popularity=0,
                duration_sec=duration_sec,
            ))
        return tracks

    def search_deezer(self, query: str, limit: int = 20, index: int = 0) -> list:
        """Search Deezer public API for real songs. Returns a list of Track objects."""
        if not query or not query.strip():
            return []
        params = {
            "q": query.strip(),
            "limit": max(1, min(50, int(limit))),
        }
        if index and index > 0:
            params["index"] = int(index)

        try:
            data = self._http_get_json(
                f"{self.DEEZER_API_BASE}/search/track", params=params
            )
        except Exception as e:
            print(f"⚠️ Deezer search error for '{query}': {e}")
            return []

        items = data.get("data") or []
        return self._parse_deezer_tracks(items, query_hint=query)

    def _parse_deezer_tracks(self, items, query_hint: str = "") -> list:
        tracks = []
        for item in items or []:
            if not isinstance(item, dict):
                continue
            artist_obj = item.get("artist") or {}
            artist = (artist_obj.get("name") or "").strip()
            raw_title = (item.get("title") or "").strip()
            if not artist or not raw_title:
                continue
            duration_sec = int(item.get("duration") or 0)
            if self._is_junk_track(artist, raw_title, duration_sec, query_hint=query_hint):
                continue
            title = self._clean_display_title(raw_title)
            tracks.append(Track(
                artist=artist,
                title=title,
                source="deezer",
                genre="",
                popularity=int(item.get("rank") or 0),
                duration_sec=duration_sec,
            ))
        return tracks

    def discover_similar_tracks(self, seed_query: str, limit: int = 25) -> list:
        """Discover real songs by related artists using Deezer's artist graph."""
        if not seed_query or not seed_query.strip():
            return []
        artist_seed, _ = self._split_artist_title(seed_query)
        artist_query = artist_seed or seed_query.strip()

        tracks = []
        try:
            artist_data = self._http_get_json(
                f"{self.DEEZER_API_BASE}/search/artist",
                params={"q": artist_query, "limit": 3},
            )
            artists = artist_data.get("data") or []
            if artists and isinstance(artists[0], dict) and artists[0].get("id"):
                artist_id = artists[0]["id"]
                rel_data = self._http_get_json(
                    f"{self.DEEZER_API_BASE}/artist/{artist_id}/related",
                    params={"limit": 15},
                )
                related = [
                    a for a in (rel_data.get("data") or [])
                    if isinstance(a, dict) and a.get("id")
                ]
                if related:
                    sample_n = min(4, len(related))
                    chosen = random.sample(related, sample_n)
                    for rel_artist in chosen:
                        top_data = self._http_get_json(
                            f"{self.DEEZER_API_BASE}/artist/{rel_artist['id']}/top",
                            params={"limit": 8},
                        )
                        tracks.extend(
                            self._parse_deezer_tracks(
                                top_data.get("data") or [], query_hint=seed_query
                            )
                        )
        except Exception as e:
            print(f"⚠️ Deezer related-artist discovery error for '{seed_query}': {e}")

        if not tracks:
            # Fallback: search iTunes for the seed artist/track to find genre & peers
            itunes_hits = self.search_itunes(artist_query, limit=10)
            genres = [t.genre for t in itunes_hits if t.genre]
            if genres:
                offset = random.choice([0, 10, 20])
                tracks = self.search_itunes(genres[0], limit=limit, offset=offset)
                if not tracks and offset > 0:
                    tracks = self.search_itunes(genres[0], limit=limit, offset=0)

        return tracks[:limit]

    def discover_chart_tracks(self, limit: int = 30) -> list:
        """Fetch real tracks from Deezer global charts with random offset."""
        index = random.choice([0, 15, 30, 50])
        try:
            data = self._http_get_json(
                f"{self.DEEZER_API_BASE}/chart/0/tracks",
                params={"limit": max(1, min(50, int(limit))), "index": index},
            )
            tracks = self._parse_deezer_tracks(data.get("data") or [])
            if not tracks and index > 0:
                data = self._http_get_json(
                    f"{self.DEEZER_API_BASE}/chart/0/tracks",
                    params={"limit": max(1, min(50, int(limit))), "index": 0},
                )
                tracks = self._parse_deezer_tracks(data.get("data") or [])
            return tracks
        except Exception as e:
            print(f"⚠️ Deezer chart discovery error: {e}")
            return []

    # --- Strict track verification -----------------------------------------

    def verify_track_on_itunes(self, track_str):
        """Strictly verify a track against iTunes. Returns 'Artist - Title' or None."""
        if not track_str or self.is_generic_query(track_str):
            return None
        term = DASH_RE.sub('-', track_str).strip().strip('"\'“”‘’')
        if not term:
            return None

        cache_key = f"itunes:{self._normalize_track(term)}"
        cached, hit = self._cache_get(cache_key)
        if hit:
            return cached

        limit = getattr(config, 'RECOMMENDER_ITUNES_LIMIT', 8)
        candidates = self.search_itunes(term, limit=limit, offset=0)
        best, best_score = None, 0.0
        for track in candidates:
            score = self._strict_match_score(term, track.artist, track.title)
            if score > best_score:
                best, best_score = track, score

        verified = best.canonical if best and best_score > 0.0 else None
        self._cache_put(cache_key, verified)
        return verified

    def verify_track_on_deezer(self, track_str):
        """Strictly verify a track against Deezer. Returns 'Artist - Title' or None."""
        if not track_str or self.is_generic_query(track_str):
            return None
        term = DASH_RE.sub('-', track_str).strip().strip('"\'“”‘’')
        if not term:
            return None

        cache_key = f"deezer:{self._normalize_track(term)}"
        cached, hit = self._cache_get(cache_key)
        if hit:
            return cached

        q_artist, q_title = self._split_artist_title(term)
        deezer_q = f'artist:"{q_artist}" track:"{q_title}"' if (q_artist and q_title) else term
        candidates = self.search_deezer(deezer_q, limit=8, index=0)
        if not candidates and q_artist and q_title:
            candidates = self.search_deezer(f"{q_artist} {q_title}", limit=8, index=0)

        best, best_score = None, 0.0
        for track in candidates:
            score = self._strict_match_score(term, track.artist, track.title)
            if score > best_score:
                best, best_score = track, score

        verified = best.canonical if best and best_score > 0.0 else None
        self._cache_put(cache_key, verified)
        return verified

    def verify_track(self, track_str):
        """Strictly verify a track against iTunes, falling back to Deezer."""
        verified = self.verify_track_on_itunes(track_str)
        if verified:
            return verified
        if getattr(config, 'RECOMMENDER_USE_DEEZER', True):
            return self.verify_track_on_deezer(track_str)
        return None

    def resolve_track(self, query):
        """Canonicalize a concrete track query to verified 'Artist - Title' or None.

        Unlike the old implementation, this NEVER echoes unverified text back.
        """
        if not query or self.is_generic_query(query):
            return None
        cleaned = DASH_RE.sub('-', query).strip().strip('"\'“”‘’')
        cleaned = re.sub(r'\s+', ' ', cleaned)
        if not cleaned:
            return None
        try:
            return self.verify_track(cleaned)
        except Exception:
            return None

    # --- Query expansion & exploration seeds -------------------------------

    def _expand_query_terms(self, query: str) -> list:
        """Expand a user vibe/genre phrase (English or Finnish) into search terms."""
        if not query or self.is_generic_query(query):
            return []
        cleaned = DASH_RE.sub('-', query).strip().strip('"\'“”‘’')
        low = cleaned.lower()
        terms = []

        # Check multi-word expansions first
        for phrase, expanded in QUERY_EXPANSIONS.items():
            if " " in phrase and phrase in low:
                for item in expanded:
                    if item not in terms:
                        terms.append(item)

        words = re.findall(r"[\w]+", low)
        for w in words:
            for item in QUERY_EXPANSIONS.get(w, []):
                if item not in terms:
                    terms.append(item)

        if cleaned and cleaned.lower() not in [t.lower() for t in terms]:
            terms.insert(0, cleaned)
        return terms

    def _pick_exploration_seed(self):
        """Pick a weighted random exploration seed avoiding recently used ones."""
        total = len(EXPLORATION_SEEDS)
        with self.lock:
            recent = set(self._recent_seed_indices[-8:])
            available = [i for i in range(total) if i not in recent]
            if not available:
                available = list(range(total))
            weights = [
                3.5 if EXPLORATION_SEEDS[i][2] in FAVORITE_SEED_TAGS else 1.0
                for i in available
            ]
            idx = random.choices(available, weights=weights, k=1)[0]
            self._recent_seed_indices.append(idx)
            if len(self._recent_seed_indices) > 16:
                self._recent_seed_indices = self._recent_seed_indices[-16:]
        return EXPLORATION_SEEDS[idx]

    def search_deezer_playlists(self, query: str, limit: int = 25) -> list:
        """Discover real tracks from human-curated Deezer playlists matching *query*.

        Unlike track-title search (which returns spam tracks literally named
        after a genre like 'Hyperpop' or 'Finnish Music'), playlists contain
        genuine songs by real artists in that genre/mood.
        """
        if not query or not query.strip():
            return []
        try:
            data = self._http_get_json(
                f"{self.DEEZER_API_BASE}/search/playlist",
                params={"q": query.strip(), "limit": 8},
            )
        except Exception as e:
            print(f"⚠️ Deezer playlist search error for '{query}': {e}")
            return []

        playlists = [
            p for p in (data.get("data") or [])
            if isinstance(p, dict) and p.get("id") and (p.get("nb_tracks") or 0) >= 10
        ]
        if not playlists:
            playlists = [
                p for p in (data.get("data") or [])
                if isinstance(p, dict) and p.get("id") and (p.get("nb_tracks") or 0) > 0
            ]
        if not playlists:
            return []

        # Sample 1-2 playlists from the top 5 matches for variance
        top_pls = playlists[:5]
        chosen = random.sample(top_pls, min(2, len(top_pls)))
        per_pl = max(10, limit // len(chosen))
        tracks = []
        for pl in chosen:
            nb = int(pl.get("nb_tracks") or 0)
            max_offset = max(0, min(nb - per_pl, 120))
            index = random.randint(0, max_offset) if max_offset > 0 else 0
            try:
                pl_data = self._http_get_json(
                    f"{self.DEEZER_API_BASE}/playlist/{pl['id']}/tracks",
                    params={"limit": per_pl, "index": index},
                )
                items = pl_data.get("data") or []
                if not items and index > 0:
                    pl_data = self._http_get_json(
                        f"{self.DEEZER_API_BASE}/playlist/{pl['id']}/tracks",
                        params={"limit": per_pl, "index": 0},
                    )
                    items = pl_data.get("data") or []
                tracks.extend(self._parse_deezer_tracks(items, query_hint=query))
            except Exception as e:
                print(f"⚠️ Deezer playlist track fetch error for '{query}': {e}")
        return tracks[:limit]

    def _score_curated_for_texts(self, texts: list) -> list:
        """Score curated tracks against a list of query strings."""
        tokens = set()
        for t in texts:
            low = _strip_accents(t.lower())
            tokens.update(re.findall(r"[a-z0-9]+", low))
            stripped = low.strip()
            if stripped:
                tokens.add(stripped)
        if not tokens:
            return []

        scored = []
        for artist, title, tags in CURATED_CATALOG:
            norm_tags = {_strip_accents(tag.lower()) for tag in tags if tag != "favorite"}
            tag_words = set()
            for tag in norm_tags:
                tag_words.update(tag.split())
            overlap = len(tokens & norm_tags) * 2 + len(tokens & tag_words)
            if overlap > 0:
                scored.append((
                    overlap,
                    Track(
                        artist=artist,
                        title=title,
                        source="curated",
                        weight=3.0 if "favorite" in tags else 1.0,
                    ),
                ))
        if not scored:
            return []
        scored.sort(key=lambda pair: pair[0], reverse=True)
        max_ov = scored[0][0]
        # Keep only the high-relevance matches so a specific request like
        # "finnish music" isn't diluted by incidental tag overlaps.
        cutoff = max(1, max_ov - 1) if max_ov >= 3 else 1
        return [track for ov, track in scored if ov >= cutoff]

    def has_direct_catalog_match(self, query: str) -> bool:
        """True when *query* directly maps to our catalog/similar-artist discovery."""
        if not query or not query.strip():
            return False
        cleaned = query.strip()
        if SIMILAR_PREFIX_RE.match(cleaned):
            return True
        if self.is_generic_query(cleaned):
            return False
        return bool(
            self._score_curated_for_texts([cleaned] + self._expand_query_terms(cleaned))
        )

    def _curated_tracks_for_query(self, query: str = "", seed_queries=None) -> list:
        """Return matching real Track objects from the built-in curated catalog."""
        fallback_override = getattr(config, 'RECOMMENDER_FALLBACK_TRACKS', None)
        if fallback_override:
            tracks = []
            for item in fallback_override:
                artist, title = self._split_artist_title(item)
                if artist and title:
                    tracks.append(Track(artist=artist, title=title, source="curated"))
            return tracks

        # 1. Anchor strictly on the user's own query first (if non-generic)
        if query and not self.is_generic_query(query):
            user_texts = [query] + self._expand_query_terms(query)
            matched = self._score_curated_for_texts(user_texts)
            if matched:
                return matched

        # 2. Otherwise try LLM/seed queries
        seed_texts = []
        for sq in (seed_queries or []):
            if sq and not self.is_generic_query(sq):
                seed_texts.append(sq)
                seed_texts.extend(self._expand_query_terms(sq))
        if seed_texts:
            matched = self._score_curated_for_texts(seed_texts)
            if matched:
                return matched

        # 3. Open / generic fallback: full curated catalog with favorite weighting
        return [
            Track(
                artist=a,
                title=t,
                source="curated",
                weight=3.0 if "favorite" in tags else 1.0,
            )
            for a, t, tags in CURATED_CATALOG
        ]

    # --- Live multi-source discovery ---------------------------------------

    def discover_tracks(self, query: str = "", search_queries=None, limit: int = 30) -> tuple:
        """Discover a diverse pool of 100% real tracks from live catalogs.

        Uses human-curated Deezer playlists and Deezer's related-artist graph
        for genre/mood/open discovery (avoiding spammy track-title matches).
        Returns ``(tracks, vibe_hint)``.
        """
        pool = []
        vibe_hint = ""
        use_deezer = getattr(config, 'RECOMMENDER_USE_DEEZER', True)
        clean_query = (query or "").strip()

        # 1. "More like <track/artist>" -> related-artist graph discovery
        sim_match = SIMILAR_PREFIX_RE.match(clean_query)
        if sim_match:
            seed = sim_match.group(1).strip()
            if seed and not self.is_generic_query(seed):
                pool.extend(self.discover_similar_tracks(seed, limit=limit))
                vibe_hint = f"Similar to {seed}"
                if pool:
                    return pool, vibe_hint

        # 2. Build playlist & artist-graph queries anchored on the user's request
        playlist_queries = []
        curated_anchor_query = ""
        if clean_query and not self.is_generic_query(clean_query) and not sim_match:
            expanded = self._expand_query_terms(clean_query)
            # Prefer expanded canonical terms (e.g. 'suomipop', 'suomirock')
            # before the raw phrase ('finnish music').
            if len(expanded) > 1:
                playlist_queries.extend(expanded[1:3])
            else:
                playlist_queries.append(expanded[0] if expanded else clean_query)
            curated_anchor_query = clean_query
        else:
            # Open / random / "surprise me" -> weighted rotating exploration seed
            seed_q, seed_vibe, seed_tag = self._pick_exploration_seed()
            playlist_queries.append(seed_q)
            vibe_hint = seed_vibe
            curated_anchor_query = seed_tag

        # Only blend in an LLM search query if the user's query had no direct
        # curated tag match (e.g. a nuanced vibe like "rainy sunday morning").
        has_direct_curated = bool(
            curated_anchor_query
            and self._score_curated_for_texts(
                [curated_anchor_query] + self._expand_query_terms(curated_anchor_query)
            )
        )
        if not has_direct_curated:
            for sq in (search_queries or []):
                if isinstance(sq, str) and sq.strip() and not self.is_generic_query(sq):
                    if sq.strip().lower() not in [q.lower() for q in playlist_queries]:
                        playlist_queries.append(sq.strip())
                    if len(playlist_queries) >= 2:
                        break

        # 3. Live discovery via Deezer Playlists + Related-Artist Graph
        if use_deezer:
            for pq in playlist_queries[:2]:
                pool.extend(self.search_deezer_playlists(pq, limit=limit // 2 + 5))

            # Also pull related artists from a random matching curated seed artist
            if curated_anchor_query:
                seed_matches = self._score_curated_for_texts(
                    [curated_anchor_query] + self._expand_query_terms(curated_anchor_query)
                )
                if seed_matches:
                    seed_track = random.choice(seed_matches)
                    pool.extend(
                        self.discover_similar_tracks(seed_track.artist, limit=15)
                    )

        # 4. Fallback to direct iTunes/Deezer track search ONLY if playlists +
        #    artist graph returned nothing (e.g. niche query or mocked tests).
        if not pool and playlist_queries:
            q0 = playlist_queries[0]
            if use_deezer:
                pool.extend(self.search_deezer(q0, limit=15, index=0))
            pool.extend(self.search_itunes(q0, limit=15, offset=0))

        return pool, vibe_hint

    # --- Verification & diversity-aware selection --------------------------

    def _verify_candidates(self, candidates) -> list:
        """Strictly verify + dedupe candidate strings. Unverified ones are DROPPED."""
        seen = set()
        verified_tracks = []
        checked = 0
        for raw in candidates or []:
            if checked >= 5:
                break
            if not isinstance(raw, str) or not raw.strip():
                continue
            cleaned = raw.strip()
            if self.is_generic_query(cleaned):
                continue
            checked += 1
            try:
                verified = self.verify_track(cleaned)
            except Exception:
                verified = None
            if not verified:
                continue
            norm = self._normalize_track(verified)
            if not norm or norm in seen:
                continue
            seen.add(norm)
            artist, title = self._split_artist_title(verified)
            verified_tracks.append(Track(artist=artist, title=title, source="verified_llm"))
        return verified_tracks

    def _dedupe_tracks(self, tracks: list) -> list:
        seen = set()
        unique = []
        for t in tracks:
            if not isinstance(t, Track) or not t.artist or not t.title:
                continue
            norm = self._normalize_track(t.canonical)
            if not norm or norm in seen:
                continue
            seen.add(norm)
            unique.append(t)
        return unique

    def _history_recency_index(self, track_canonical: str) -> int:
        """Return index in history (0 = oldest, len-1 = most recent), or -1 if absent."""
        norm = self._normalize_track(track_canonical)
        with self.lock:
            for idx, h in enumerate(self._history):
                if self._normalize_track(h) == norm:
                    return idx
        return -1

    def _order_tier(self, tier: list, shuffle: bool) -> list:
        if not shuffle or len(tier) <= 1:
            return list(tier)
        # Weighted shuffle: verified LLM & live catalog tracks get a gentle
        # boost over fallback tracks while still preserving strong variance.
        weighted = []
        for t in tier:
            base = 1.0
            if t.source == "verified_llm":
                base = 1.6
            elif t.source in ("deezer", "itunes"):
                # Gently favor recognizable tracks over obscure zero-rank uploads
                if t.popularity >= 400000:
                    base = 1.5
                elif t.popularity >= 150000:
                    base = 1.25
                elif t.popularity > 0:
                    base = 0.85
                else:
                    base = 1.15
            base *= max(0.25, float(t.weight or 1.0))
            if t.weight == 1.0 and t.artist.lower() in FAVORITE_ARTISTS:
                base *= 2.0
            # Exponential key for smooth weighted random permutation
            key = random.random() ** (1.0 / base)
            weighted.append((key, t))
        weighted.sort(key=lambda pair: pair[0], reverse=True)
        return [t for _, t in weighted]

    def select_tracks(self, tracks: list, count: int = 1,
                      allow_history_override: bool = False) -> list:
        """Select up to *count* diverse, real tracks from a verified Track pool."""
        count = max(1, int(count or 1))
        unique = self._dedupe_tracks(tracks)
        if not unique:
            return []

        if not allow_history_override:
            not_disliked = [t for t in unique if not self.is_disliked(t.canonical)]
            if not_disliked:
                unique = not_disliked

        shuffle = getattr(config, 'RECOMMENDER_SHUFFLE', True)

        if allow_history_override:
            ordered = self._order_tier(unique, shuffle=shuffle)
        else:
            recent_artists = self.get_recent_artists()
            tier_ideal = []
            tier_recent_artist = []
            tier_stale = []

            for t in unique:
                rec_idx = self._history_recency_index(t.canonical)
                if rec_idx >= 0:
                    tier_stale.append((rec_idx, t))
                else:
                    norm_artist = self._normalize_track(t.artist)
                    if norm_artist and norm_artist in recent_artists:
                        tier_recent_artist.append(t)
                    else:
                        tier_ideal.append(t)

            # Least-recently played first among stale tracks
            tier_stale.sort(key=lambda pair: pair[0])
            stale_tracks = [t for _, t in tier_stale]

            ordered = (
                self._order_tier(tier_ideal, shuffle=shuffle)
                + self._order_tier(tier_recent_artist, shuffle=shuffle)
                + stale_tracks
            )

        # Pick with unique artists in the batch whenever possible
        selected = []
        used_artists = set()
        deferred = []
        for t in ordered:
            norm_artist = self._normalize_track(t.artist)
            if norm_artist and norm_artist in used_artists:
                deferred.append(t)
                continue
            selected.append(t)
            if norm_artist:
                used_artists.add(norm_artist)
            if len(selected) >= count:
                break

        if len(selected) < count:
            for t in deferred:
                selected.append(t)
                if len(selected) >= count:
                    break

        canonicals = [t.canonical for t in selected]
        for track_str in canonicals:
            self.add_to_history(track_str)
        return canonicals

    # --- Public recommendation APIs ----------------------------------------

    def recommend(self, query: str = "", count: int = 1, llm_candidates=None,
                  search_queries=None, allow_history_override: bool = False) -> tuple:
        """Full catalog-first recommendation pipeline.

        Returns ``(tracks_list, vibe_hint)`` where every track is guaranteed
        to be a real song.
        """
        count = max(1, int(count or 1))
        pool = []
        vibe_hint = ""

        # 1. Strictly verify any LLM-suggested candidates (drop hallucinations)
        if llm_candidates:
            pool.extend(self._verify_candidates(llm_candidates))

        # 2. Live catalog discovery (unless SPECIFIC override already has enough)
        need_discovery = (
            not allow_history_override
            or len(pool) < count
        )
        if need_discovery:
            discovered, vibe_hint = self.discover_tracks(
                query=query,
                search_queries=search_queries,
                limit=max(25, count * 8),
            )
            pool.extend(discovered)

        # 3. Supplement with tag-matched curated real songs if pool is thin
        fresh_in_pool = [
            t for t in self._dedupe_tracks(pool)
            if not self.is_in_history(t.canonical) and not self.is_disliked(t.canonical)
        ]
        if len(fresh_in_pool) < max(count, 3):
            pool.extend(self._curated_tracks_for_query(query, search_queries))

        selected = self.select_tracks(
            pool, count=count, allow_history_override=allow_history_override
        )
        return selected, vibe_hint

    def get_recommendations(self, candidates, count=1, allow_history_override=False):
        """Strictly verify *candidates* and select up to *count* diverse tracks.

        Unverified / hallucinated candidates are dropped. Returns [] if none
        of *candidates* verify as real songs.
        """
        count = max(1, int(count or 1))
        verified_tracks = self._verify_candidates(candidates)
        if not verified_tracks:
            return []
        return self.select_tracks(
            verified_tracks,
            count=count,
            allow_history_override=allow_history_override,
        )

    def get_recommendation(self, candidates, allow_history_override=False):
        """Return a single verified real track string (never a hallucination)."""
        selected = self.get_recommendations(
            candidates,
            count=1,
            allow_history_override=allow_history_override,
        )
        if selected:
            return selected[0]
        return self.recommend_fallback()

    def recommend_fallback(self, exclude_history=True, query: str = ""):
        """Pick a guaranteed-real track from the curated catalog with variety."""
        tracks = self._curated_tracks_for_query(query)
        if not tracks:
            return None
        selected = self.select_tracks(
            tracks,
            count=1,
            allow_history_override=not exclude_history,
        )
        return selected[0] if selected else None
