import json
import re
import threading
from datetime import datetime
import config
from modules.recommender import MusicRecommender
from modules.search import WebSearcher

try:
    import requests
    LLM_AVAILABLE = True
except ImportError:
    LLM_AVAILABLE = False


# Tags used by reasoning models (DeepSeek-R1, Qwen3, LFM3, ...) to wrap
# internal thinking. LFM3 uses <think>...</think>; cover common variants and
# be tolerant of split/case differences because streaming chunks can cut a
# tag in half and Liquid notes think-disable can be inconsistent.
_THINK_TAGS = ("think", "thinking", "reasoning", "thought")
_THINK_BLOCK_RE = re.compile(
    r"<\s*(?:think|thinking|reasoning|thought)\b[^>]*>.*?</\s*(?:think|thinking|reasoning|thought)\s*>",
    re.IGNORECASE | re.DOTALL,
)
_THINK_OPEN_RE = re.compile(
    r"<\s*(?:think|thinking|reasoning|thought)\b[^>]*>", re.IGNORECASE
)
_THINK_CLOSE_RE = re.compile(
    r"</\s*(?:think|thinking|reasoning|thought)\s*>", re.IGNORECASE
)
_THINK_TRAIL_RE = re.compile(
    r"<\s*(?:think|thinking|reasoning|thought)\b[^>]*>.*$",
    re.IGNORECASE | re.DOTALL,
)
_LONE_THINK_TAG_RE = re.compile(
    r"</?\s*(?:think|thinking|reasoning|thought)\b[^>]*>", re.IGNORECASE
)


def _is_lfm_model(model_name: str) -> bool:
    """True when the configured Ollama model is in the LFM family (LFM3+)."""
    return "lfm" in (model_name or "").lower()


def _think_param(disable_thinking=None):
    """Resolve the Ollama ``think`` request parameter.

    Per-call ``disable_thinking`` wins when explicitly passed.
    Next, ``OLLAMA_THINK`` wins when set (true/false/low/medium/high/max).
    Otherwise ``LLM_DISABLE_THINKING=True`` maps to ``False``; when thinking is
    enabled, returns ``True``.
    """
    if disable_thinking is not None:
        return not bool(disable_thinking)
    override = getattr(config, 'OLLAMA_THINK', '') or ''
    override = str(override).strip().lower()
    if override in ('false', '0', 'no', 'off', 'none', 'disable', 'disabled'):
        return False
    if override in ('true', '1', 'yes', 'on', 'enable', 'enabled'):
        return True
    if override in ('low', 'medium', 'high', 'max'):
        return override
    if getattr(config, 'LLM_DISABLE_THINKING', False):
        return False
    return True


def _model_options(temperature=None):
    """Build the Ollama ``options`` dict with anti-repetition & LFM3-friendly defaults."""
    options = {
        "num_predict": None,  # filled in by caller
        "num_ctx": getattr(config, 'LLM_CONTEXT_SIZE', 8192),
        "temperature": temperature
        if temperature is not None
        else getattr(config, 'LLM_TEMPERATURE', 0.4),
    }
    top_k = getattr(config, 'LLM_TOP_K', None)
    if top_k is None:
        top_k = 50
    options["top_k"] = top_k

    top_p = getattr(config, 'LLM_TOP_P', None)
    if top_p is None:
        top_p = 0.9
    options["top_p"] = top_p

    repeat_penalty = getattr(config, 'LLM_REPEAT_PENALTY', None)
    if repeat_penalty is None:
        repeat_penalty = 1.1
    options["repeat_penalty"] = repeat_penalty

    repeat_last_n = getattr(config, 'LLM_REPEAT_LAST_N', None)
    if repeat_last_n is None:
        repeat_last_n = 128
    options["repeat_last_n"] = repeat_last_n
    return options


def strip_thinking(text: str) -> str:
    """Remove reasoning blocks (``<think>...</think>`` etc.) from LLM output.

    Always strips (not gated on config) so a model that ignores the
    ``think: false`` request flag—or emits a draft followed by a stray
    closing ``</think>`` and then repeats the answer (as LFM3 does under
    ``think: false``)—can never leak chain-of-thought or duplicate text
    into chat/TTS.
    """
    if not text:
        return ""
    cleaned = _THINK_BLOCK_RE.sub("", text)
    # Handle stray closing tags (e.g. "draft...</think>final answer"):
    # keep the final answer after the last closing tag if non-empty,
    # otherwise fall back to what came before it.
    if _THINK_CLOSE_RE.search(cleaned):
        parts = _THINK_CLOSE_RE.split(cleaned)
        after = parts[-1].strip()
        before = " ".join(p.strip() for p in parts[:-1] if p.strip()).strip()
        cleaned = after if after else before
    # Drop a trailing unclosed block (truncated stream / missing close tag).
    cleaned = _THINK_TRAIL_RE.sub("", cleaned)
    # Remove any lone leftover tags.
    cleaned = _LONE_THINK_TAG_RE.sub("", cleaned)
    return cleaned.strip()


class _ThinkingFilter:
    """Stateful streaming filter that suppresses ``<think>`` blocks.

    Tags may be split across chunks, so raw tokens are buffered and only
    visible text is emitted. Thinking content (including partial tags) is
    held back until a closing tag either completes or is proven absent at
    end-of-stream.
    """

    def __init__(self):
        self._buf = ""
        self._in_think = False

    def _partial_tag_tail(self, s: str) -> int:
        """Length of a trailing fragment that could become a think tag."""
        lt = s.rfind("<")
        if lt == -1:
            return 0
        tail = s[lt:]
        # A complete tag in the tail is handled by the regexes, not here.
        if ">" in tail:
            return 0
        probe = (tail + ">>>>>>>>").lower()
        for tag in _THINK_TAGS:
            if (f"<{tag}".startswith(tail.lower())
                    or f"</{tag}".startswith(tail.lower())
                    or probe.startswith(f"<{tag}")
                    or probe.startswith(f"</{tag}")):
                return len(tail)
        # Bare "<" or "</" could still start a tag in the next chunk.
        if tail in ("<", "</"):
            return len(tail)
        return 0

    def feed(self, token: str) -> str:
        self._buf += token or ""
        out = []
        while True:
            if not self._in_think:
                m = _THINK_OPEN_RE.search(self._buf)
                if m:
                    out.append(self._buf[:m.start()])
                    self._buf = self._buf[m.end():]
                    self._in_think = True
                    continue
                hold = self._partial_tag_tail(self._buf)
                if hold:
                    out.append(self._buf[:-hold])
                    self._buf = self._buf[-hold:]
                else:
                    out.append(self._buf)
                    self._buf = ""
                break
            else:
                m = _THINK_CLOSE_RE.search(self._buf)
                if m:
                    self._buf = self._buf[m.end():]
                    self._in_think = False
                    continue
                hold = self._partial_tag_tail(self._buf)
                if hold and hold < len(self._buf):
                    # Keep only a possible closing-tag prefix; the rest is
                    # thinking content and is discarded.
                    self._buf = self._buf[-hold:]
                elif not hold:
                    self._buf = ""
                break
        return "".join(out)

    def flush(self) -> str:
        """End-of-stream: emit visible remainder, drop unclosed thinking."""
        if self._in_think:
            return ""
        remainder = self._buf
        self._buf = ""
        return _LONE_THINK_TAG_RE.sub("", remainder)


class Brain:
    def __init__(self):
        self.llm = None
        self.lock = threading.Lock()
        self.history = []
        self.session = requests.Session() if LLM_AVAILABLE else None
        self.recommender = MusicRecommender()
        self.searcher = WebSearcher()
        self.last_recommendation = None

        # Initialize memory state from config (defaults to False if not set)
        self.memory_enabled = getattr(config, 'MEMORY_ENABLED', False)
        self.dynamic_prompt = None
        self._think_param_supported = None

        if LLM_AVAILABLE:
            self.check_connection()

    def check_connection(self):
        """Check if external Ollama API is reachable."""
        try:
            host = getattr(config, 'OLLAMA_HOST', 'http://localhost:11434').rstrip('/')
            url = f"{host}/api/tags"
            timeout = getattr(config, 'OLLAMA_CONNECT_TIMEOUT', 3)
            res = (self.session or requests).get(url, timeout=timeout)
            if res.status_code == 200:
                print("🧠 Connected to Ollama API.")
                self.llm = True
                return True
        except Exception as e:
            print(f"❌ Ollama API Error: {e}")
        self.llm = None
        return False

    def toggle_memory(self):
        with self.lock:
            self.memory_enabled = not self.memory_enabled
            if not self.memory_enabled:
                self.history = []
            return self.memory_enabled





    @staticmethod
    def _clean_response_text(text: str) -> str:
        """Strip thinking blocks/stray close tags, chat template tokens, and speaker prefixes."""
        cleaned = strip_thinking(text)
        for tok in (
            "<|im_start|>", "<|im_end|>", "<|startoftext|>",
            "<start_of_turn>", "<end_of_turn>",
        ):
            cleaned = cleaned.replace(tok, "")
        cleaned = cleaned.strip()
        cleaned = re.sub(r'^(?:Obama|Assistant)\s*:\s*', '', cleaned, flags=re.IGNORECASE)
        return cleaned.strip().replace('"', '')

    def _build_ollama_payload(
        self,
        messages,
        max_tokens=None,
        temperature=None,
        stop=None,
        stream=False,
        disable_thinking=None,
    ):
        """Construct a consistent Ollama /api/chat payload with thinking budget & sampling options."""
        if max_tokens is None:
            max_tokens = getattr(config, 'LLM_MAX_TOKENS', 512)

        think_val = _think_param(disable_thinking=disable_thinking)
        think_buffer = getattr(config, 'OLLAMA_THINK_BUFFER', 1024)
        if think_val is False:
            num_predict = max_tokens
        else:
            num_predict = max_tokens + think_buffer if think_buffer else max_tokens

        keep_alive = getattr(config, 'OLLAMA_KEEP_ALIVE', '15m')
        options = _model_options(temperature)
        options["num_predict"] = num_predict
        if stop:
            options["stop"] = stop

        payload = {
            "model": getattr(config, 'OLLAMA_MODEL', 'gemma4-e2b'),
            "messages": messages,
            "stream": stream,
            "keep_alive": keep_alive,
            "options": options,
        }
        # Only send explicit "think" when disabling or using a level override,
        # and skip if we already discovered this model rejects "think" (HTTP 400).
        if self._think_param_supported is not False:
            if think_val is False or isinstance(think_val, str):
                payload["think"] = think_val

        return payload

    def _post_ollama(self, payload, stream=False):
        """POST to Ollama /api/chat, retrying without 'think' on HTTP 400."""
        host = getattr(config, 'OLLAMA_HOST', 'http://localhost:11434').rstrip('/')
        url = f"{host}/api/chat"
        timeout = getattr(config, 'OLLAMA_TIMEOUT', 60)
        client = self.session or requests

        response = client.post(url, json=payload, stream=stream, timeout=timeout)
        if response.status_code == 400 and "think" in payload:
            response.close()
            self._think_param_supported = False
            fallback_payload = dict(payload)
            fallback_payload.pop("think", None)
            response = client.post(url, json=fallback_payload, stream=stream, timeout=timeout)
        response.raise_for_status()
        return response

    def _chat_completion(
        self,
        messages,
        max_tokens=None,
        temperature=None,
        stop=None,
        disable_thinking=None,
    ):
        """Send chat completion request to Ollama API or handle test mocks.

        Supports three backends (checked in order):
        1. Objects exposing ``create_chat_completion`` (llama.cpp style).
        2. Plain callables (used by tests: ``llm(messages=..., max_tokens=...)``).
        3. The external Ollama HTTP API (when ``self.llm`` is a simple flag).
        """
        if max_tokens is None:
            max_tokens = getattr(config, 'LLM_MAX_TOKENS', 512)

        create_fn = getattr(self.llm, 'create_chat_completion', None)
        if callable(create_fn):
            # A bare MagicMock auto-creates this attribute; if its return value
            # was never configured but the mock itself is callable with a dict
            # return_value, prefer the callable path (test compatibility).
            try:
                from unittest.mock import MagicMock as _MagicMock
                _auto_mocked = (
                    isinstance(self.llm, _MagicMock)
                    and isinstance(getattr(create_fn, 'return_value', None), _MagicMock)
                    and isinstance(getattr(self.llm, 'return_value', None), dict)
                )
            except Exception:
                _auto_mocked = False
            if not _auto_mocked:
                kwargs = {
                    'messages': messages,
                    'max_tokens': max_tokens
                }
                if stop is not None:
                    kwargs['stop'] = stop
                if temperature is not None:
                    kwargs['temperature'] = temperature
                result = create_fn(**kwargs)
                if isinstance(result, dict) and 'choices' in result:
                    return result
                # Unexpected shape (e.g. unconfigured mock): fall through
                # to the callable / HTTP paths instead of crashing.
                if not callable(self.llm):
                    return result

        if callable(self.llm):
            return self.llm(messages=messages, max_tokens=max_tokens)

        payload = self._build_ollama_payload(
            messages=messages,
            max_tokens=max_tokens,
            temperature=temperature,
            stop=stop,
            stream=False,
            disable_thinking=disable_thinking,
        )

        response = self._post_ollama(payload, stream=False)
        try:
            data = response.json()
        finally:
            response.close()
        # NB: when thinking is enabled Ollama returns it separately in
        # message["thinking"]; only message["content"] is the answer.
        content = data.get("message", {}).get("content", "")
        content = strip_thinking(content)
        return {"choices": [{"message": {"content": content}}]}

    def _build_search_context(self, user_prompt: str, search_context: str = None) -> str:
        """Helper to fetch or format web search results if needed."""
        if search_context:
            return search_context

        if self.searcher.should_search(user_prompt):
            print(f"🌐 Performing web search for prompt: '{user_prompt}'")
            results = self.searcher.search(user_prompt)
            if results:
                return self.searcher.format_search_context(user_prompt, results)
        return ""

    def _build_chat_messages(self, user_prompt: str, search_context: str = None):
        now = datetime.now().strftime('%H:%M')
        base_system = self.dynamic_prompt or config.SYSTEM_PROMPT

        if _think_param() is False:
            base_system += " Never output thinking blocks or chain-of-thought; answer directly."

        web_context = self._build_search_context(user_prompt, search_context)
        if web_context:
            full_system = f"{base_system}\nContext: The time is {now}.\n\n{web_context}"
        else:
            full_system = f"{base_system}\nContext: The time is {now}."

        messages = [
            {"role": "system", "content": full_system}
        ]
        if self.memory_enabled:
            with self.lock:
                for msg in self.history:
                    if msg.get("content"):
                        messages.append({"role": msg["role"], "content": msg["content"]})

        messages.append({"role": "user", "content": user_prompt})
        return messages

    def generate_response(self, user_prompt: str, max_tokens=None, stop=None, search_context=None) -> str:
        if not self.llm: return "My brain is offline."

        if max_tokens is None:
            max_tokens = getattr(config, 'LLM_MAX_TOKENS', 512)

        messages = self._build_chat_messages(user_prompt, search_context)

        try:
            output = self._chat_completion(
                messages=messages,
                max_tokens=max_tokens,
                stop=stop
            )

            text = output['choices'][0]['message']['content']
            response = self._clean_response_text(text)

            self._update_history(user_prompt, response)
            return response
        except Exception as e:
            return f"Thinking error: {e}"

    def generate_response_stream(self, user_prompt: str, max_tokens=None, stop=None, search_context=None):
        if not self.llm:
            yield "My brain is offline."
            return

        if max_tokens is None:
            max_tokens = getattr(config, 'LLM_MAX_TOKENS', 512)

        messages = self._build_chat_messages(user_prompt, search_context)

        try:
            raw_chunks = []

            if hasattr(self.llm, 'create_chat_completion'):
                output = self.llm.create_chat_completion(
                    messages=messages,
                    max_tokens=max_tokens,
                    stop=stop,
                    stream=True
                )
                for chunk in output:
                    choices = chunk.get('choices', [])
                    if not choices:
                        continue
                    delta = choices[0].get('delta', {})
                    token = delta.get('content', '')
                    if token:
                        raw_chunks.append(token)
            else:
                payload = self._build_ollama_payload(
                    messages=messages,
                    max_tokens=max_tokens,
                    stop=stop,
                    stream=True,
                )

                response = self._post_ollama(payload, stream=True)
                try:
                    for line in response.iter_lines():
                        if not line:
                            continue
                        try:
                            chunk = json.loads(line.decode('utf-8'))
                        except Exception:
                            continue
                        # Thinking arrives separately in message["thinking"] when
                        # enabled; only message["content"] is the spoken answer.
                        token = chunk.get('message', {}).get('content', '')
                        if token:
                            raw_chunks.append(token)
                finally:
                    response.close()

            final = self._clean_response_text("".join(raw_chunks))
            if final:
                self._update_history(user_prompt, final)
                yield final
        except Exception as e:
            yield f"Thinking error: {e}"

    def generate_response_stream_async(self, user_prompt: str, queue, loop, search_context=None):
        """Runs in a background thread, puts tokens into the queue."""
        try:
            generator = self.generate_response_stream(user_prompt, search_context=search_context)
            for token in generator:
                loop.call_soon_threadsafe(queue.put_nowait, token)
        except Exception as e:
            loop.call_soon_threadsafe(queue.put_nowait, f"Thinking error: {e}")
        finally:
            loop.call_soon_threadsafe(queue.put_nowait, None)

    def _update_history(self, user, ai):
        if not self.memory_enabled:
            return
        if not user or not ai or not str(ai).strip():
            return
        ai_clean = str(ai).strip()
        if ai_clean.startswith(("Thinking error:", "Virhe ajattelussa:")):
            return

        max_hist = getattr(config, 'LLM_MAX_HISTORY', 20)
        context_size = getattr(config, 'LLM_CONTEXT_SIZE', 8192)
        max_hist_chars = max(1000, int(context_size * 1.5))

        with self.lock:
            self.history.append({"role": "user", "content": user})
            self.history.append({"role": "assistant", "content": ai_clean})
            if len(self.history) > max_hist:
                self.history = self.history[-max_hist:]
            while len(self.history) > 2 and sum(len(m["content"]) for m in self.history) > max_hist_chars:
                self.history = self.history[2:]

    def reset_memory(self):
        with self.lock:
            self.history = []

    def undo_last_memory(self):
        """Removes the last interaction (user + assistant) from memory."""
        with self.lock:
            if len(self.history) >= 2:
                self.history = self.history[:-2]
                return True
            elif len(self.history) == 1:
                self.history = []
                return True
            return False

    def parse_recommendation_output(self, llm_output: str):
        """Parse the LLM DJ response into (intent, vibe, recommendations).

        Tolerant by design: section headers are matched case-insensitively
        (``[intent]`` / ``Intent:`` / ``**RECOMMENDATIONS**`` …), markdown
        bullets/numbering/quotes are stripped, en/em dashes are treated as
        ``" - "``, and ``"Title by Artist"`` lines are flipped to
        ``"Artist - Title"``. Free-form answers without any headers are
        scanned for ``Artist - Title`` lines as a last resort.
        """
        intent = "OPEN"
        vibe = ""
        recommendations = []

        if not llm_output:
            return intent, vibe, recommendations

        llm_output = strip_thinking(llm_output)
        if not llm_output:
            return intent, vibe, recommendations

        text = llm_output.strip().replace('```', '')
        lines = text.split('\n')

        header_re = re.compile(
            r'^\s*\**\s*\[?\s*(intent|vibe|recommendations)\s*\]?\s*:?\s*\**\s*(.*)$',
            re.IGNORECASE,
        )
        current_section = None
        vibe_lines = []
        rec_lines = []
        intent_lines = []
        for line in lines:
            m = header_re.match(line.strip())
            if m:
                current_section = m.group(1).lower()
                inline = (m.group(2) or "").strip()
                if inline:
                    if current_section == "intent":
                        intent_lines.append(inline)
                    elif current_section == "vibe":
                        vibe_lines.append(inline)
                    elif current_section == "recommendations":
                        rec_lines.append(inline)
                continue
            if current_section == "intent":
                intent_lines.append(line.strip())
            elif current_section == "vibe":
                vibe_lines.append(line.strip())
            elif current_section == "recommendations":
                stripped = line.strip()
                if rec_lines and re.match(r'^(note|revised|final|explanation)\b', stripped, re.IGNORECASE):
                    break
                rec_lines.append(line)
            # Lines before any header are ignored (preamble).

        if intent_lines:
            raw_intent = " ".join(t for t in intent_lines if t).upper()
            if "SPECIFIC" in raw_intent or "EXACT" in raw_intent or "REQUEST" in raw_intent:
                intent = "SPECIFIC"
            elif "GENRE" in raw_intent or "MOOD" in raw_intent or "VIBE" in raw_intent:
                intent = "GENRE_MOOD"
            elif "OPEN" in raw_intent or "RANDOM" in raw_intent or "CONTEXT" in raw_intent:
                intent = "OPEN"
            elif raw_intent:
                intent = raw_intent.split()[0]

        vibe = " ".join(t for t in vibe_lines if t).strip().strip('"\'“”‘’')
        if len(vibe) > 200:
            vibe = vibe[:200].rsplit(' ', 1)[0]

        if rec_lines:
            for line in rec_lines:
                cleaned = self._clean_recommendation_line(line)
                if cleaned:
                    recommendations.append(cleaned)

        if not recommendations:
            # Fallback: scan the whole output for 'Artist - Title' lines.
            for line in lines:
                if header_re.match(line.strip()):
                    continue
                cleaned = self._clean_recommendation_line(line)
                if cleaned and cleaned not in recommendations:
                    recommendations.append(cleaned)

        # Final safety net: keep order, drop exact duplicates.
        seen = set()
        unique = []
        for r in recommendations:
            key = r.lower()
            if key not in seen:
                seen.add(key)
                unique.append(r)
        return intent, vibe, unique

    def _clean_recommendation_line(self, line: str):
        """Normalize one candidate line to 'Artist - Title' or ''."""
        if not line:
            return ""
        s = line.strip()
        # Strip markdown bullets / numbering / quotes / checkboxes.
        s = re.sub(r'^[\s\-\*•·–>]+', '', s).strip()
        s = re.sub(r'^\d+[\.\)\:\-–\s]+', '', s).strip()
        s = re.sub(r'^\[\s*[xX ]\s*\]\s*', '', s).strip()
        s = s.strip(' "\'“”‘’`').strip()
        s = s.replace('–', '-').replace('—', '-').replace('−', '-')
        if not s or len(s) < 3:
            return ""
        if ' - ' not in s:
            # 'Title by Artist' -> 'Artist - Title'
            m = re.match(r'^\s*(.+?)\s+by\s+(.+?)\s*$', s, re.IGNORECASE)
            if m and len(m.group(1).strip()) >= 2 and len(m.group(2).strip()) >= 2:
                s = f"{m.group(2).strip()} - {m.group(1).strip()}"
            else:
                return ""
        # Drop trailing parenthetical noise the LLM sometimes adds, keep core.
        s = re.sub(r'\s{2,}', ' ', s).strip()
        artist, _, title = s.partition(' - ')
        if len(artist.strip()) < 2 or len(title.strip()) < 2:
            return ""
        return f"{artist.strip()} - {title.strip()}"

    def _is_generic_description(self, description):
        if not description:
            return True
        return self.recommender.is_generic_query(description)

    def _extract_explicit_track(self, description):
        """Return 'Artist - Title' if the user named a concrete track, else None."""
        if not description:
            return None
        s = description.strip().strip('"\'“”‘’')
        if self.recommender.is_generic_query(s):
            return None
        artist, title = self.recommender._split_artist_title(s)
        if artist and title and len(artist) >= 2 and len(title) >= 2:
            # Guard against sentences that merely contain ' - ' or 'by'.
            if len(s.split()) <= 12:
                return f"{artist} - {title}"
        return None

    def _describe_chat_context(self, chat_context, max_items=8, max_chars=800):
        if not chat_context:
            return "No recent messages."
        recent = chat_context[-max_items:]
        parts = []
        for t in recent:
            try:
                user = t.get('user', '?')
                text = str(t.get('text', ''))[:120]
                parts.append(f"{user}: {text}")
            except Exception:
                continue
        context_str = " | ".join(parts) or "No recent messages."
        return context_str[:max_chars]

    def _build_dj_prompt(self, description, context_str, num_candidates=5):
        system_content = (
            "You are an expert music DJ and recommendation engine for a voice-chat butler.\n"
            "Analyze the recent room chat context and the user's request to recommend songs.\n"
            f"Always give {num_candidates} different, real, existing songs in 'Artist - Title' form.\n"
            "Never invent songs. Prefer well-known, playable tracks.\n"
            "Reply strictly in the following format, with no markdown or preamble:\n\n"
            "[INTENT]\n"
            "<SPECIFIC if the user asked for a specific song/artist, GENRE_MOOD if they asked for a genre/mood, or OPEN if random/contextual>\n\n"
            "[VIBE]\n"
            "<A concise 1-sentence summary of the music vibe in English, e.g. 'Energetic 80s synthwave for late-night coding'>\n\n"
            "[RECOMMENDATIONS]\n"
            "1. Artist Name - Song Title\n"
            "2. Artist Name - Song Title\n"
            "3. Artist Name - Song Title\n"
            "4. Artist Name - Song Title\n"
            "5. Artist Name - Song Title\n"
        )
        user_content = (
            f"Recent chat context: {context_str}\n"
            f"User request: {description or 'Recommend a good song for the room'}\n"
            f"Create matching recommendations."
        )
        return system_content, user_content

    def recommend_song(self, description, chat_context=None, return_meta=False, count=1):
        """
        Fully LLM-driven music recommendation:
        1. Fast path: explicit 'Artist - Title' requests resolve via iTunes
           without any LLM call (low latency, no hallucination).
        2. Contextual LLM DJ generates candidate songs + vibe summary.
        3. iTunes verification & standardization with best-match scoring.
        4. History filtering with variety (shuffled, not always first pick).

        Returns a single track string, or (track, vibe) when return_meta
        is True. With count > 1, use recommend_songs() instead.
        """
        if count is not None and int(count) > 1:
            songs, vibe = self.recommend_songs(
                description, chat_context=chat_context, count=int(count))
            song = songs[0] if songs else None
            return (song, vibe) if return_meta else song

        desc = (description or "").strip().strip('"\'“”‘’')

        # --- Fast path: the user named a concrete track -------------------
        explicit = self._extract_explicit_track(desc)
        if explicit:
            final = self.recommender.resolve_track(explicit) or explicit
            self.recommender.add_to_history(final)
            self.last_recommendation = {"track": final, "vibe": "", "query": desc}
            vibe_summary = f"Requested track: {final}"
            return (final, vibe_summary) if return_meta else final

        num_candidates = getattr(config, 'RECOMMENDER_NUM_CANDIDATES', 5)

        # --- Offline path: curated catalog, no LLM -------------------------
        if not self.llm:
            print("🧠 LLM is offline. Selecting from curated fallback catalog.")
            is_generic = self._is_generic_description(desc)
            if not is_generic:
                # A mood/genre phrase ("chill jazz") is still a useful seed.
                candidate_list = [desc]
            else:
                candidate_list = []
            song = self.recommender.get_recommendation(candidate_list) \
                if candidate_list else self.recommender.recommend_fallback()
            vibe_summary = (f"Curated pick for '{desc}'"
                            if not is_generic else "Curated classic vibe")
            if song:
                self.last_recommendation = {"track": song, "vibe": vibe_summary, "query": desc}
            return (song, vibe_summary) if return_meta else song

        # --- LLM DJ path ----------------------------------------------------
        context_str = self._describe_chat_context(chat_context)
        system_content, user_content = self._build_dj_prompt(
            desc or 'Recommend a good song for the room',
            context_str, num_candidates=num_candidates)
        messages = [
            {"role": "system", "content": system_content},
            {"role": "user", "content": user_content}
        ]

        try:
            output = self._chat_completion(
                messages=messages,
                max_tokens=getattr(config, 'RECOMMENDER_LLM_TOKENS', 400),
                temperature=getattr(config, 'RECOMMENDER_LLM_TEMPERATURE', 0.8),
                disable_thinking=True,
            )

            llm_text = strip_thinking(output['choices'][0]['message']['content']).strip()
            intent, vibe, recommendations = self.parse_recommendation_output(llm_text)

            print(f"🎵 Recommendation Intent: {intent}, Vibe: {vibe}")
            print(f"🎵 LLM Recommendations: {recommendations}")

            if not recommendations:
                print("⚠️ LLM didn't return formatted recommendations. Trying fallback track list.")
                candidate_list = [] if self._is_generic_description(desc) else [desc]
                song = (self.recommender.get_recommendation(candidate_list)
                        if candidate_list else self.recommender.recommend_fallback())
                vibe_summary = vibe or "Picked for the vibe"
                if song:
                    self.last_recommendation = {"track": song, "vibe": vibe_summary, "query": desc}
                return (song, vibe_summary) if return_meta else song

            is_specific = (intent == "SPECIFIC")
            selected_track = self.recommender.get_recommendation(
                recommendations,
                allow_history_override=is_specific
            )
            vibe_summary = vibe or "Picked for the vibe"
            if selected_track:
                self.last_recommendation = {
                    "track": selected_track, "vibe": vibe_summary, "query": desc}

            return (selected_track, vibe_summary) if return_meta else selected_track

        except Exception as e:
            print(f"⚠️ Recommendation error: {e}. Using fallback track selection.")
            song = self.recommender.recommend_fallback()
            if song:
                self.last_recommendation = {
                    "track": song, "vibe": "Fallback vibe", "query": desc}
            return (song, "Fallback vibe") if return_meta else song

    def recommend_songs(self, description, chat_context=None, count=3):
        """Recommend up to *count* tracks. Returns (tracks_list, vibe)."""
        count = max(1, min(5, int(count or 1)))
        desc = (description or "").strip().strip('"\'“”‘’')

        explicit = self._extract_explicit_track(desc)
        if explicit:
            final = self.recommender.resolve_track(explicit) or explicit
            self.recommender.add_to_history(final)
            vibe = f"Requested track: {final}"
            return [final], vibe

        if not self.llm:
            tracks = self.recommender.get_recommendations(
                [] if self._is_generic_description(desc) else [desc],
                count=count) or []
            while len(tracks) < count:
                extra = self.recommender.recommend_fallback()
                if not extra or extra in tracks:
                    break
                tracks.append(extra)
            vibe = (f"Curated pick for '{desc}'"
                    if desc and not self._is_generic_description(desc)
                    else "Curated classic vibe")
            return tracks, vibe

        context_str = self._describe_chat_context(chat_context)
        system_content, user_content = self._build_dj_prompt(
            desc or 'Recommend a good song for the room',
            context_str,
            num_candidates=max(getattr(config, 'RECOMMENDER_NUM_CANDIDATES', 5), count))
        try:
            output = self._chat_completion(
                messages=[
                    {"role": "system", "content": system_content},
                    {"role": "user", "content": user_content}],
                max_tokens=getattr(config, 'RECOMMENDER_LLM_TOKENS', 400),
                temperature=getattr(config, 'RECOMMENDER_LLM_TEMPERATURE', 0.8),
                disable_thinking=True)
            llm_text = strip_thinking(output['choices'][0]['message']['content']).strip()
            intent, vibe, recommendations = self.parse_recommendation_output(llm_text)
            tracks = self.recommender.get_recommendations(
                recommendations, count=count,
                allow_history_override=(intent == "SPECIFIC"))
            if not tracks:
                tracks = [self.recommender.recommend_fallback()]
                tracks = [t for t in tracks if t]
            return tracks, (vibe or "Picked for the vibe")
        except Exception as e:
            print(f"⚠️ Multi-recommendation error: {e}.")
            track = self.recommender.recommend_fallback()
            return ([track] if track else [], "Fallback vibe")


    def generate_hourly_report(self, active_users, recent_transcripts):
        if not self.llm: return None

        now = datetime.now().strftime('%H:%M')
        transcript_text = ""
        if recent_transcripts:
            transcript_text = "\n".join([f"- {t['user']}: {t['text']}" for t in recent_transcripts])
        else:
            transcript_text = "Nobody has spoken recently."

        users_text = ", ".join(active_users) if active_users else "Nobody else is here."

        system_content = (
            f"{config.SYSTEM_PROMPT} "
            f"The time is currently {now}. You give a regular hourly status update to the room. "
            f"Mention the current time, note who is in the room ({users_text}), "
            f"and briefly summarize or comment on the vibe based on the last few minutes of conversation, if any.\n"
            f"Keep it short (under 4 sentences), witty, and butler-like, in English."
        )
        user_content = f"Recent conversation:\n{transcript_text}\n\nGive the status update."
        messages = [
            {"role": "system", "content": system_content},
            {"role": "user", "content": user_content}
        ]

        try:
            output = self._chat_completion(
                messages=messages,
                max_tokens=350
            )
            return strip_thinking(output['choices'][0]['message']['content']).strip().replace('"', '')
        except Exception as e:
            print(f"Report generation error: {e}")
            return f"The time is {now}. Unable to assess the situation due to a processing error."
