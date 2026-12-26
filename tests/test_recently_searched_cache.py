import multiprocessing
import time
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

from quasarr.constants import SEARCH_CAT_MOVIES
from quasarr.providers import shared_state as shared_state_module
from quasarr.providers.utils import get_recently_searched
from quasarr.search.sources.templates.al import search as al


class _RecordingSharedState:
    def __init__(self, initial=None):
        self.values = dict(initial or {})
        self.updates = []

    def update(self, key, value):
        self.updates.append((key, dict(value) if isinstance(value, dict) else value))
        self.values[key] = value


class RecentlySearchedPruningTests(unittest.TestCase):
    def test_persists_pruned_expired_entries_and_skips_write_when_clean(self):
        now = datetime.now()
        state = _RecordingSharedState(
            {
                "recents_al": {
                    "https://source.invalid/old": {
                        "timestamp": now - timedelta(seconds=120),
                        "html": "<old>",
                    },
                    "https://source.invalid/fresh": {
                        "timestamp": now - timedelta(seconds=5),
                        "html": "<fresh>",
                    },
                }
            }
        )

        # First call prunes the expired entry and writes back once.
        pruned = get_recently_searched(state, "recents_al", 60)
        self.assertEqual(["https://source.invalid/fresh"], list(pruned.keys()))
        self.assertEqual(1, len(state.updates))
        self.assertEqual(
            ["https://source.invalid/fresh"], list(state.values["recents_al"].keys())
        )

        # Second call has nothing expired and must not write back.
        again = get_recently_searched(state, "recents_al", 60)
        self.assertEqual(["https://source.invalid/fresh"], list(again.keys()))
        self.assertEqual(1, len(state.updates))

    def test_pruned_entries_persist_in_manager_dict(self):
        prev_values = shared_state_module.values
        prev_lock = shared_state_module.lock
        now = datetime.now()
        try:
            with multiprocessing.Manager() as manager:
                shared_state_module.set_state(manager.dict(), manager.Lock())
                shared_state_module.update(
                    "recents_al",
                    {
                        "https://source.invalid/old": {
                            "timestamp": now - timedelta(seconds=120),
                            "html": "<old>",
                        },
                        "https://source.invalid/fresh": {
                            "timestamp": now - timedelta(seconds=5),
                            "html": "<fresh>",
                        },
                    },
                )

                pruned = get_recently_searched(shared_state_module, "recents_al", 60)
                self.assertEqual(["https://source.invalid/fresh"], list(pruned.keys()))
                self.assertEqual(
                    ["https://source.invalid/fresh"],
                    list(shared_state_module.values["recents_al"].keys()),
                )
        finally:
            shared_state_module.set_state(prev_values, prev_lock)


class AlRecentlySearchedCacheTests(unittest.TestCase):
    LISTING_HTML = """
    <div class="panel panel-default"><div class="panel-body">
      <h4 class="title-list"><a href="https://source.invalid/media/item-1">Invented Feature</a></h4>
      <div class="label-group"><a href="/anime-movies">Movie</a></div>
    </div></div>
    """
    DETAILS_HTML = """
    <div id="download_1"><table>
      <tr><th><i class="fa fa-info"></i></th><td>Invented.Feature.1080p.WEB-DL-GRP</td></tr>
      <tr><th><i class="fa fa-calendar-alt"></i></th><td class="modified">23.09.2025 14:15</td></tr>
      <tr><th><i class="fa fa-hdd"></i></th><td>1.5 GB</td></tr>
    </table></div>
    """

    class _Response:
        history = []

        def __init__(self, text):
            self.text = text
            self.content = text.encode()

        def raise_for_status(self):
            return None

    def _make_state(self, recents=None):
        return _RecordingSharedState(
            {
                "config": lambda section: {"al": "source.invalid"},
                "user_agent": "UA",
                "recents_al": dict(recents or {}),
            }
        )

    def test_cache_hit_does_not_rewrite_shared_state(self):
        state = self._make_state(
            {
                "https://source.invalid/media/item-1": {
                    "timestamp": datetime.now(),
                    "html": self.DETAILS_HTML,
                }
            }
        )
        fetched_urls = []

        def fake_fetch(_state, method, target_url, **_kwargs):
            fetched_urls.append(target_url)
            if "/search?" in target_url:
                return self._Response(self.LISTING_HTML)
            raise AssertionError(f"unexpected detail fetch: {target_url}")

        with (
            patch.object(al, "fetch_via_requests_session", fake_fetch),
            patch.object(al, "generate_download_link", return_value="synthetic-link"),
            patch.object(al, "clear_hostname_issue"),
            patch.object(al, "mark_hostname_issue"),
            patch.object(al, "invalidate_session"),
        ):
            releases = al.Source().search(
                state, time.time(), SEARCH_CAT_MOVIES, search_string="Invented Feature"
            )

        self.assertEqual(1, len(releases))
        self.assertEqual(1, len(fetched_urls))
        self.assertEqual([], state.updates)

    def test_cache_miss_persists_fetched_html_once(self):
        state = self._make_state()
        fetched_urls = []

        def fake_fetch(_state, method, target_url, **_kwargs):
            fetched_urls.append(target_url)
            if "/search?" in target_url:
                return self._Response(self.LISTING_HTML)
            return self._Response(self.DETAILS_HTML)

        with (
            patch.object(al, "fetch_via_requests_session", fake_fetch),
            patch.object(al, "generate_download_link", return_value="synthetic-link"),
            patch.object(al, "clear_hostname_issue"),
            patch.object(al, "mark_hostname_issue"),
            patch.object(al, "invalidate_session"),
        ):
            releases = al.Source().search(
                state, time.time(), SEARCH_CAT_MOVIES, search_string="Invented Feature"
            )

        self.assertEqual(1, len(releases))
        self.assertEqual(2, len(fetched_urls))
        self.assertEqual(1, len(state.updates))
        self.assertIn("https://source.invalid/media/item-1", state.values["recents_al"])


if __name__ == "__main__":
    unittest.main()
