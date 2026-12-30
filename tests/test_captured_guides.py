"""Captured-guide regression cases and tests of the fixture preparation utility."""
import io
import json
import sys
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from scripts.prepare_fixture import (
    FIXTURE_ROOT, PROVIDERS, capture_case, load_fixture, minimize_maxroll,
    minimize_mobalytics, prepare_case, run_fixture,
)
from tests.test_import_integration import (
    MAXROLL_URL, PLANNER_URL, MOBALYTICS_URL, campaign_document,
    campaign_planner, maxroll_html, mobalytics_html,
)


def captured_cases():
    # A partially added case must fail, not disappear from discovery.
    return sorted(path for provider in PROVIDERS
                  for path in (FIXTURE_ROOT / provider).glob('*') if path.is_dir())


class TestCapturedGuides(unittest.TestCase):
    maxDiff = 8000

    def test_captured_guides(self):
        cases = captured_cases()
        if not cases:
            self.skipTest('No reviewed real-guide captures committed yet; see tests/fixtures/README.md')
        for case in cases:
            with self.subTest(fixture=str(case.relative_to(FIXTURE_ROOT))):
                manifest, pages = load_fixture(case)
                self.assertEqual(manifest['provider'], case.parent.name)
                expected = case / 'expected.json'
                self.assertTrue(expected.is_file(),
                                'Review and accept expected.candidate.json before committing')
                self.assertEqual(run_fixture(manifest, pages),
                                 json.loads(expected.read_text(encoding='utf-8')))


class TestPrepareFixture(unittest.TestCase):
    def test_maxroll_capture_round_trip(self):
        guide = '<a href="' + PLANNER_URL + '">Planner</a><p>Unrelated article</p>'
        raw = maxroll_html(campaign_planner())
        # Include unrelated state and confirm it does not enter the fixture.
        raw = raw.replace('"state":', '"accessToken":"do-not-store","state":', 1)
        with tempfile.TemporaryDirectory() as tmp:
            dest = prepare_case(Path(tmp), 'maxroll', 'example', MAXROLL_URL,
                                guide, planner_html=raw, captured_on='2026-01-01')
            self.assertNotIn('Unrelated article', (dest / 'guide.html').read_text())
            self.assertNotIn('do-not-store', (dest / 'planner.html').read_text())
            self.assertFalse((dest / 'expected.json').exists())
            manifest, pages = load_fixture(dest)
            expected = json.loads((dest / 'expected.candidate.json').read_text())
            self.assertEqual(manifest['captured_on'], '2026-01-01')
            self.assertEqual(run_fixture(manifest, pages), expected)
            self.assertEqual(len(expected['tree_specs']), 5)
            self.assertEqual(len(expected['skill_sets']), 5)
            self.assertEqual(len(expected['item_sets']), 2)
            with self.assertRaisesRegex(ValueError, 'already exists'):
                prepare_case(Path(tmp), 'maxroll', 'example', MAXROLL_URL,
                             guide, planner_html=raw)

    def test_mobalytics_capture_preserves_envelope_tabs_and_priorities(self):
        raw = mobalytics_html(campaign_document())
        raw = raw.replace('"poe2State":', '"email":"private@example.test","poe2State":', 1)
        with tempfile.TemporaryDirectory() as tmp:
            dest = prepare_case(Path(tmp), 'mobalytics', 'example', MOBALYTICS_URL,
                                raw, ascendancy='Lich')
            minimized = (dest / 'guide.html').read_text(encoding='utf-8')
            self.assertNotIn('private@example.test', minimized)
            self.assertIn('userGeneratedDocumentBySlugifiedName', minimized)
            self.assertIn('data-key="late"', minimized)
            manifest, pages = load_fixture(dest)
            expected = json.loads((dest / 'expected.candidate.json').read_text())
            self.assertEqual(run_fixture(manifest, pages), expected)
            self.assertEqual([s['title'] for s in expected['tree_specs']], ['Act 1', 'Act 3'])
            final = expected['tree_specs'][1]
            self.assertEqual(final['weapon_sets'], {'1': ['111'], '2': ['222']})
            self.assertEqual(final['node_notes']['111'], 'Passive priority 2')
            passives = {p['id']: p for p in expected['buildfile']['passives']}
            self.assertEqual(passives['fixture-node-222']['weapon_set'], 2)

    def test_bad_capture_and_paths_rejected(self):
        with self.assertRaises(ValueError):
            minimize_mobalytics('<html>not a guide</html>')
        with self.assertRaises(ValueError):
            minimize_maxroll('<html>no planner</html>', '')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(ValueError):
                prepare_case(root, 'mobalytics', '../escape', MOBALYTICS_URL,
                             '', ascendancy='Lich')
            with self.assertRaises(ValueError):
                prepare_case(root, 'mobalytics', 'example',
                             MOBALYTICS_URL + '?token=secret', '', ascendancy='Lich')
            self.assertEqual(list(root.iterdir()), [])


class TestCaptureFromSource(unittest.TestCase):
    def test_maxroll_url_automatically_fetches_linked_planner(self):
        guide = '<a href="' + PLANNER_URL + '">Planner</a>'
        pages = {MAXROLL_URL: guide, PLANNER_URL: maxroll_html(campaign_planner())}

        def respond(req, *args, **kwargs):
            return io.BytesIO(pages[req.full_url].encode('utf-8'))

        # Patch the transport, not the fetcher: run_fixture installs its own
        # transport mock during replay and must exercise the real fetcher.
        with tempfile.TemporaryDirectory() as tmp, \
                patch('urllib.request.urlopen', side_effect=respond) as fetch:
            dest = capture_case(Path(tmp), MAXROLL_URL)
            self.assertEqual(dest, Path(tmp) / 'maxroll' / 'synthetic-campaign')
            self.assertEqual([args[0].full_url for args, _ in fetch.call_args_list],
                             [MAXROLL_URL, PLANNER_URL])
            manifest, pages = load_fixture(dest)
            self.assertEqual(manifest['planner_url'], PLANNER_URL)
            self.assertEqual(run_fixture(manifest, pages), json.loads(
                (dest / 'expected.candidate.json').read_text(encoding='utf-8')))

    def test_mobalytics_url_uses_existing_403_fallback(self):
        requests = Mock()
        requests.get.return_value.text = mobalytics_html(campaign_document())
        with tempfile.TemporaryDirectory() as tmp, \
                patch('urllib.request.urlopen', side_effect=HTTPError(
                    MOBALYTICS_URL, 403, 'Forbidden', None, io.BytesIO(b''))) as fetch, \
                patch.dict(sys.modules, {'curl_cffi': SimpleNamespace(requests=requests)}):
            dest = capture_case(Path(tmp), MOBALYTICS_URL, ascendancy='Lich')
            self.assertEqual(dest, Path(tmp) / 'mobalytics' / 'synthetic-mobalytics')
            fetch.assert_called_once()
            requests.get.assert_called_once_with(MOBALYTICS_URL, impersonate='chrome', timeout=30)
            requests.get.return_value.raise_for_status.assert_called_once_with()
            self.assertTrue((dest / 'expected.candidate.json').is_file())
            self.assertFalse((dest / 'expected.json').exists())

    def test_local_maxroll_capture_never_calls_network_fetchers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            guide, planner = root / 'guide.html', root / 'planner.html'
            guide.write_text('<a href="' + PLANNER_URL + '">Planner</a>', encoding='utf-8')
            planner.write_text(maxroll_html(campaign_planner()), encoding='utf-8')
            # run_fixture exercises these fetchers with mocked HTTP, so check
            # that every call to urllib is confined to the replay.
            with patch('urllib.request.urlopen', side_effect=AssertionError('Unexpected live request')) as live, \
                    patch('scripts.prepare_fixture.run_fixture', wraps=run_fixture) as replay:
                dest = capture_case(root, MAXROLL_URL, guide_path=guide, planner_path=planner)
            live.assert_not_called()
            self.assertEqual(replay.call_count, 2)
            self.assertTrue((dest / 'planner.html').is_file())

    def test_invalid_capture_options_and_existing_destinations_fail_before_fetch(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch('scripts.prepare_fixture.scrape.fetch_html') as mob_fetch, \
                patch('scripts.prepare_fixture.scrape_maxroll.fetch_html') as max_fetch:
            root = Path(tmp)
            for url, kwargs in [
                (MOBALYTICS_URL, {}),
                (MAXROLL_URL, {'guide_path': root / 'guide.html'}),
                (MAXROLL_URL, {'planner_path': root / 'planner.html'}),
                (MAXROLL_URL, {'name': '../escape'}),
                (MAXROLL_URL + '?token=private', {}),
                (MAXROLL_URL, {'captured_on': 'bad'}),
                (MOBALYTICS_URL, {'provider': 'maxroll'}),
            ]:
                with self.subTest(url=url, kwargs=kwargs), self.assertRaises(ValueError):
                    capture_case(root, url, **kwargs)
            (root / 'maxroll' / 'synthetic-campaign').mkdir(parents=True)
            with self.assertRaisesRegex(ValueError, 'already exists'):
                capture_case(root, MAXROLL_URL)
            mob_fetch.assert_not_called()
            max_fetch.assert_not_called()


if __name__ == '__main__':
    unittest.main()

