"""Comprehensive tests for the ground-up catalog-first music recommender."""
import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import config
from modules.music_catalog import CURATED_CATALOG, EXPLORATION_SEEDS
from modules.recommender import MusicRecommender, Track


def _isolated_recommender(**kwargs):
    fd, path = tempfile.mkstemp(suffix=".json")
    os.close(fd)
    os.unlink(path)
    kwargs.setdefault("history_file", path)
    kwargs.setdefault("max_history", 50)
    rec = MusicRecommender(**kwargs)
    rec.history = []
    return rec


def _itunes_payload(*tracks):
    results = []
    for item in tracks:
        if len(item) == 2:
            artist, title = item
            extra = {}
        else:
            artist, title, extra = item
        entry = {
            "kind": "song",
            "artistName": artist,
            "trackName": title,
            "trackTimeMillis": 210000,
        }
        entry.update(extra)
        results.append(entry)
    return {"results": results}


def _deezer_payload(*tracks):
    data = []
    for item in tracks:
        if len(item) == 2:
            artist, title = item
            extra = {}
        else:
            artist, title, extra = item
        entry = {
            "title": title,
            "duration": 215,
            "rank": 750000,
            "artist": {"id": 100, "name": artist},
        }
        entry.update(extra)
        data.append(entry)
    return {"data": data}


def _mock_session_get(recommender, payload=None, exc=None, side_effect=None):
    if side_effect is not None:
        recommender.session.get = MagicMock(side_effect=side_effect)
    elif exc is not None:
        recommender.session.get = MagicMock(side_effect=exc)
    else:
        mock_response = MagicMock()
        mock_response.json.return_value = payload if payload is not None else {"results": [], "data": []}
        recommender.session.get = MagicMock(return_value=mock_response)
    return recommender.session.get


def _make_brain(llm_mock=None, offline=False):
    from modules import brain as brain_mod
    with patch.object(brain_mod, "LLM_AVAILABLE", not offline):
        with patch.object(brain_mod.Brain, "check_connection", return_value=True):
            brain = brain_mod.Brain()
    brain.recommender = _isolated_recommender()
    if llm_mock is not None:
        brain.llm = llm_mock
    elif offline:
        brain.llm = None
    return brain


class TestCatalogIntegrity(unittest.TestCase):
    def test_curated_catalog_has_broad_real_diversity(self):
        self.assertGreaterEqual(len(CURATED_CATALOG), 100)
        seen = set()
        artists = set()
        for artist, title, tags in CURATED_CATALOG:
            self.assertTrue(artist.strip())
            self.assertTrue(title.strip())
            self.assertTrue(len(tags) >= 1)
            key = f"{artist.lower()} - {title.lower()}"
            self.assertNotIn(key, seen, f"Duplicate curated track: {key}")
            seen.add(key)
            artists.add(artist.lower())
        # Broad artist diversity
        self.assertGreaterEqual(len(artists), 90)
        self.assertGreaterEqual(len(EXPLORATION_SEEDS), 25)


class TestNormalizeTrack(unittest.TestCase):
    def test_normalize_track_strips_noise_and_accents(self):
        recommender = _isolated_recommender()
        self.assertEqual(
            recommender._normalize_track("Queen - Bohemian Rhapsody [Official Video]"),
            "queen bohemian rhapsody",
        )
        self.assertEqual(
            recommender._normalize_track("Daft Punk - One More Time (Remastered 2021)"),
            "daft punk one more time",
        )
        self.assertEqual(
            recommender._normalize_track("Kavinsky - Nightcall (feat. Lovefoxxx)"),
            "kavinsky nightcall",
        )
        self.assertEqual(
            recommender._normalize_track("Röyksopp - Eple"),
            "royksopp eple",
        )

    def test_normalize_handles_dashes_and_empty(self):
        recommender = _isolated_recommender()
        self.assertEqual(
            recommender._normalize_track("Queen – Bohemian Rhapsody"),
            recommender._normalize_track("Queen - Bohemian Rhapsody"),
        )
        self.assertEqual(recommender._normalize_track(""), "")


class TestStrictVerification(unittest.TestCase):
    def test_verify_itunes_returns_canonical_form(self):
        recommender = _isolated_recommender()
        _mock_session_get(recommender, _itunes_payload(("Queen", "Bohemian Rhapsody")))
        res = recommender.verify_track_on_itunes("Queen - Bohemian Rhapsody")
        self.assertEqual(res, "Queen - Bohemian Rhapsody")

    def test_verify_rejects_hallucinated_title_by_real_artist(self):
        """A fake song by a real artist must NOT match another song by that artist."""
        recommender = _isolated_recommender()
        _mock_session_get(
            recommender,
            _itunes_payload(
                ("Daft Punk", "Around the World"),
                ("Daft Punk", "One More Time"),
            ),
        )
        res = recommender.verify_track_on_itunes("Daft Punk - Quantum Midnight Laser")
        self.assertIsNone(res)

    def test_verify_rejects_junk_karaoke_and_tributes(self):
        recommender = _isolated_recommender()
        _mock_session_get(
            recommender,
            _itunes_payload(
                ("Karaoke All Stars", "Bohemian Rhapsody (Karaoke Version)"),
                ("Tribute Band", "Bohemian Rhapsody (In the Style of Queen)"),
                ("Queen", "Bohemian Rhapsody"),
            ),
        )
        res = recommender.verify_track_on_itunes("Queen - Bohemian Rhapsody")
        self.assertEqual(res, "Queen - Bohemian Rhapsody")

    def test_verify_rejects_short_ringtone_clips(self):
        recommender = _isolated_recommender()
        _mock_session_get(
            recommender,
            _itunes_payload(("Queen", "Bohemian Rhapsody", {"trackTimeMillis": 15000})),
        )
        self.assertIsNone(recommender.verify_track_on_itunes("Queen - Bohemian Rhapsody"))

    def test_verify_generic_query_short_circuits_without_http(self):
        recommender = _isolated_recommender()
        mock_get = _mock_session_get(recommender, _itunes_payload(("X", "Y")))
        self.assertIsNone(recommender.verify_track_on_itunes("random music"))
        self.assertIsNone(recommender.verify_track_on_itunes("musiikkia"))
        mock_get.assert_not_called()

    def test_verify_picks_best_match_not_first(self):
        recommender = _isolated_recommender()
        _mock_session_get(
            recommender,
            _itunes_payload(
                ("Some Random Band", "Nightcall Cover"),
                ("Kavinsky", "Nightcall"),
            ),
        )
        res = recommender.verify_track_on_itunes("Kavinsky - Nightcall")
        self.assertEqual(res, "Kavinsky - Nightcall")

    def test_verify_caches_repeat_queries(self):
        recommender = _isolated_recommender()
        mock_get = _mock_session_get(
            recommender, _itunes_payload(("Queen", "Bohemian Rhapsody"))
        )
        first = recommender.verify_track_on_itunes("Queen - Bohemian Rhapsody")
        second = recommender.verify_track_on_itunes("Queen - Bohemian Rhapsody")
        self.assertEqual(first, second)
        mock_get.assert_called_once()

    def test_verify_falls_back_to_deezer_when_itunes_misses(self):
        recommender = _isolated_recommender()

        def fake_get(url, params=None, timeout=None):
            resp = MagicMock()
            if "itunes.apple.com" in url:
                resp.json.return_value = {"results": []}
            else:
                resp.json.return_value = _deezer_payload(("Kavinsky", "Nightcall"))
            return resp

        _mock_session_get(recommender, side_effect=fake_get)
        self.assertEqual(recommender.verify_track("Kavinsky - Nightcall"), "Kavinsky - Nightcall")

    def test_resolve_track_never_echoes_unverified_fake_track(self):
        recommender = _isolated_recommender()
        _mock_session_get(recommender, {"results": [], "data": []})
        self.assertIsNone(recommender.resolve_track("Nonexistent Band - Fake Song 999"))
        self.assertIsNone(recommender.resolve_track("musiikkia"))
        self.assertIsNone(recommender.resolve_track(""))


class TestDiscovery(unittest.TestCase):
    def test_discover_similar_tracks_uses_deezer_related_artists(self):
        recommender = _isolated_recommender()

        def fake_get(url, params=None, timeout=None):
            resp = MagicMock()
            if "/search/artist" in url:
                resp.json.return_value = {"data": [{"id": 27, "name": "Daft Punk"}]}
            elif "/artist/27/related" in url:
                resp.json.return_value = {
                    "data": [
                        {"id": 101, "name": "Justice"},
                        {"id": 102, "name": "Kavinsky"},
                    ]
                }
            elif "/artist/101/top" in url:
                resp.json.return_value = _deezer_payload(("Justice", "D.A.N.C.E."))
            elif "/artist/102/top" in url:
                resp.json.return_value = _deezer_payload(("Kavinsky", "Nightcall"))
            else:
                resp.json.return_value = {"data": [], "results": []}
            return resp

        _mock_session_get(recommender, side_effect=fake_get)
        tracks = recommender.discover_similar_tracks("Daft Punk - One More Time")
        canonicals = {t.canonical for t in tracks}
        self.assertIn("Justice - D.A.N.C.E.", canonicals)
        self.assertIn("Kavinsky - Nightcall", canonicals)

    def test_finnish_query_expansion(self):
        recommender = _isolated_recommender()
        terms = recommender._expand_query_terms("rentoa koodaus")
        self.assertIn("chill", terms)
        self.assertIn("coding", terms)


class TestHistoryDislikesAndDiversity(unittest.TestCase):
    def test_history_assignment_keeps_dedup_index_in_sync(self):
        recommender = _isolated_recommender()
        recommender.history = ["Queen - Bohemian Rhapsody"]
        self.assertTrue(recommender.is_in_history("Queen - Bohemian Rhapsody [Official Video]"))
        self.assertFalse(recommender.is_in_history("ABBA - Dancing Queen"))

    def test_add_and_remove_history(self):
        recommender = _isolated_recommender()
        recommender.add_to_history("Queen - Bohemian Rhapsody")
        recommender.add_to_history("Queen - Bohemian Rhapsody [Official Video]")
        self.assertEqual(len(recommender.history), 1)
        self.assertTrue(recommender.remove_from_history("queen - bohemian rhapsody"))
        self.assertFalse(recommender.is_in_history("Queen - Bohemian Rhapsody"))
        self.assertFalse(recommender.remove_from_history("Queen - Bohemian Rhapsody"))

    def test_disliked_track_is_excluded_from_selection(self):
        recommender = _isolated_recommender()
        recommender.dislike_track("Queen - Bohemian Rhapsody")
        pool = [
            Track("Queen", "Bohemian Rhapsody", "itunes"),
            Track("ABBA", "Dancing Queen", "itunes"),
        ]
        with patch.object(config, "RECOMMENDER_SHUFFLE", False):
            selected = recommender.select_tracks(pool, count=1)
        self.assertEqual(selected, ["ABBA - Dancing Queen"])

    def test_artist_cooldown_avoids_back_to_back_same_artist(self):
        recommender = _isolated_recommender()
        recommender.history = ["Queen - Bohemian Rhapsody"]
        pool = [
            Track("Queen", "Under Pressure", "itunes"),
            Track("Fleetwood Mac", "Dreams", "itunes"),
        ]
        with patch.object(config, "RECOMMENDER_SHUFFLE", False):
            selected = recommender.select_tracks(pool, count=1)
        self.assertEqual(selected, ["Fleetwood Mac - Dreams"])

    def test_multi_track_batch_enforces_unique_artists(self):
        recommender = _isolated_recommender()
        pool = [
            Track("Queen", "Bohemian Rhapsody", "itunes"),
            Track("Queen", "Under Pressure", "itunes"),
            Track("ABBA", "Dancing Queen", "itunes"),
            Track("Toto", "Africa", "itunes"),
        ]
        with patch.object(config, "RECOMMENDER_SHUFFLE", False):
            selected = recommender.select_tracks(pool, count=3)
        artists = [s.split(" - ")[0] for s in selected]
        self.assertEqual(len(set(artists)), 3)

    def test_hallucinated_candidates_are_dropped_not_echoed(self):
        recommender = _isolated_recommender()
        _mock_session_get(recommender, {"results": [], "data": []})
        # get_recommendations must return [] for unverified hallucinations
        self.assertEqual(
            recommender.get_recommendations(["Fake Artist - Hallucinated Song"]),
            [],
        )
        # get_recommendation falls back to a real curated song, never the fake one
        song = recommender.get_recommendation(["Fake Artist - Hallucinated Song"])
        self.assertIsNotNone(song)
        self.assertNotEqual(song, "Fake Artist - Hallucinated Song")
        self.assertIn(" - ", song)

    def test_repeated_recommendations_have_strong_variance_offline(self):
        """Even completely offline, 25 consecutive calls yield 25 unique real songs."""
        recommender = _isolated_recommender()
        _mock_session_get(recommender, exc=ConnectionError("offline"))
        curated_set = {f"{a} - {t}" for a, t, _ in CURATED_CATALOG}

        picked = []
        for _ in range(25):
            tracks, _ = recommender.recommend(query="random music", count=1)
            self.assertEqual(len(tracks), 1)
            self.assertIn(tracks[0], curated_set)
            picked.append(tracks[0])

        self.assertEqual(len(set(picked)), 25)
        artists = {p.split(" - ")[0] for p in picked}
        self.assertGreaterEqual(len(artists), 20)


class TestParseDJResponse(unittest.TestCase):
    def test_parse_dj_response_with_search_queries(self):
        brain = _make_brain(offline=True)
        llm_output = """
        [INTENT]
        GENRE_MOOD
        [VIBE]
        Upbeat 80s Synthwave
        [SEARCH_QUERIES]
        1. 80s synthwave retrowave
        2. french electro night drive
        [RECOMMENDATIONS]
        1. Kavinsky - Nightcall
        - College - A Real Hero
        * Com Truise - Brokendate
        """
        intent, vibe, queries, recommendations = brain.parse_dj_response(llm_output)
        self.assertEqual(intent, "GENRE_MOOD")
        self.assertEqual(vibe, "Upbeat 80s Synthwave")
        self.assertEqual(queries, ["80s synthwave retrowave", "french electro night drive"])
        self.assertEqual(
            recommendations,
            ["Kavinsky - Nightcall", "College - A Real Hero", "Com Truise - Brokendate"],
        )

    def test_parse_tolerates_markdown_and_by_format(self):
        brain = _make_brain(offline=True)
        llm_output = """
        [intent]
        specific
        [vibe]
        "Chill coding music"
        [recommendations]
        1. **Tycho – A Walk**
        2. A Walk by Tycho
        """
        intent, vibe, recommendations = brain.parse_recommendation_output(llm_output)
        self.assertEqual(intent, "SPECIFIC")
        self.assertEqual(vibe, "Chill coding music")
        self.assertIn("Tycho - A Walk", recommendations)

    def test_parse_freeform_without_headers(self):
        brain = _make_brain(offline=True)
        llm_output = "Here are my picks:\nKavinsky - Nightcall\nBonobo - Kerala\nHave fun!"
        _, _, recommendations = brain.parse_recommendation_output(llm_output)
        self.assertEqual(recommendations, ["Kavinsky - Nightcall", "Bonobo - Kerala"])


class TestBrainRecommendIntegration(unittest.TestCase):
    def test_offline_mood_never_echoes_raw_mood_as_song(self):
        brain = _make_brain(offline=True)
        _mock_session_get(brain.recommender, exc=ConnectionError("offline"))
        song, vibe = brain.recommend_song("chill jazz", return_meta=True)
        self.assertIsNotNone(song)
        self.assertNotEqual(song.lower(), "chill jazz")
        self.assertIn(" - ", song)
        self.assertTrue(vibe)

    def test_llm_hallucinations_replaced_by_real_catalog_songs(self):
        llm_mock = MagicMock()
        llm_mock.create_chat_completion.return_value = {
            "choices": [{
                "message": {
                    "content": (
                        "[INTENT]\nGENRE_MOOD\n"
                        "[VIBE]\nDreamy synthwave\n"
                        "[SEARCH_QUERIES]\n1. synthwave\n"
                        "[RECOMMENDATIONS]\n"
                        "1. Fake Synth Artist - Nonexistent Neon Dream 999\n"
                    )
                }
            }]
        }
        brain = _make_brain(llm_mock=llm_mock)

        def fake_get(url, params=None, timeout=None):
            resp = MagicMock()
            q = (params or {}).get("term") or (params or {}).get("q") or ""
            if "Nonexistent" in q:
                resp.json.return_value = {"results": [], "data": []}
            elif "deezer" in url:
                resp.json.return_value = _deezer_payload(("The Midnight", "Sunset"))
            else:
                resp.json.return_value = _itunes_payload(("Kavinsky", "Nightcall"))
            return resp

        _mock_session_get(brain.recommender, side_effect=fake_get)
        song, vibe = brain.recommend_song("neon cyberpunk highway chase", return_meta=True)
        valid_songs = {"The Midnight - Sunset", "Kavinsky - Nightcall"} | {
            f"{a} - {t}" for a, t, _ in CURATED_CATALOG
        }
        self.assertNotEqual(song, "Fake Synth Artist - Nonexistent Neon Dream 999")
        self.assertIn(song, valid_songs)
        self.assertEqual(vibe, "Dreamy synthwave")

    def test_finnish_music_stays_strictly_finnish_offline(self):
        brain = _make_brain(offline=True)
        _mock_session_get(brain.recommender, exc=ConnectionError("offline"))
        finnish_tracks = {
            f"{a} - {t}" for a, t, tags in CURATED_CATALOG if "finnish" in tags
        }
        for q in ("finnish music", "suomalaista musiikkia", "suomirock"):
            song = brain.recommend_song(q)
            self.assertIn(song, finnish_tracks, f"{q!r} returned non-Finnish track {song!r}")

    def test_explicit_verified_track_fast_path_skips_llm(self):
        llm_mock = MagicMock()
        brain = _make_brain(llm_mock=llm_mock)
        with patch.object(
            brain.recommender, "resolve_track", return_value="Queen - Bohemian Rhapsody"
        ):
            song, vibe = brain.recommend_song("Queen - Bohemian Rhapsody", return_meta=True)
        llm_mock.create_chat_completion.assert_not_called()
        self.assertEqual(song, "Queen - Bohemian Rhapsody")
        self.assertIn("Queen - Bohemian Rhapsody", vibe)

    def test_prompt_includes_recent_history_to_avoid_repetition(self):
        brain = _make_brain(offline=True)
        brain.recommender.history = ["Queen - Bohemian Rhapsody", "Toto - Africa"]
        _, user_prompt = brain._build_dj_prompt("rock", "No recent messages.")
        self.assertIn("Queen - Bohemian Rhapsody", user_prompt)
        self.assertIn("Toto - Africa", user_prompt)


class TestVoiceMusicRouting(unittest.TestCase):
    def _make_handler(self):
        from handlers.voice import VoiceHandler
        bot = MagicMock()
        bot.chime_pcm = None
        bot.mumble = None
        bot.listening_enabled = True
        return VoiceHandler(bot), bot

    def test_specific_play_stays_direct(self):
        handler, bot = self._make_handler()
        result = handler.handle("Tester", "obama play hotel california")
        self.assertTrue(result)
        bot.play.assert_called_once_with("hotel california")
        bot.say_stream.assert_not_called()

    def test_vague_play_routes_to_recommendation(self):
        handler, bot = self._make_handler()
        bot.brain.recommend_song.return_value = ("Tycho - A Walk", "Chill vibes")
        result = handler.handle("Tester", "obama play something chill for coding")
        self.assertTrue(result)
        bot.brain.recommend_song.assert_called_once()
        bot.play.assert_called_once_with("Tycho - A Walk")

    def test_generic_soita_musiikkia_recommends(self):
        handler, bot = self._make_handler()
        bot.brain.recommend_song.return_value = ("ABBA - Dancing Queen", "Poppia")
        result = handler.handle("Tester", "obama soita musiikkia")
        self.assertTrue(result)
        bot.brain.recommend_song.assert_called_once()
        bot.play.assert_called_once_with("ABBA - Dancing Queen")

    def test_surprise_me_recommends(self):
        handler, bot = self._make_handler()
        bot.brain.recommend_song.return_value = ("Toto - Africa", "Yllätys")
        result = handler.handle("Tester", "obama surprise me")
        self.assertTrue(result)
        bot.brain.recommend_song.assert_called_once()
        bot.play.assert_called_once_with("Toto - Africa")
        bot.say_async.assert_called_once_with("Jonossa: Toto - Africa", user="Tester")

    def test_text_announce_tracks_omits_vibe_blurb(self):
        from handlers.text import TextHandler
        bot = MagicMock()
        handler = TextHandler(bot)
        handler._announce_tracks(["Toto - Africa"], "80s upbeat pop rock")
        bot.send_chat.assert_called_once_with("🎵 <b>Queued:</b> Toto - Africa")


if __name__ == '__main__':
    unittest.main()
