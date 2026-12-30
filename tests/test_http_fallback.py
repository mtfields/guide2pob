"""Offline tests for the optional Mobalytics HTTP client and local saves."""
from io import BytesIO
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch
from urllib.error import HTTPError, URLError

from guide2pob.cli import _mobalytics_slug
from guide2pob.pobdata import find_builds_dir
from guide2pob.scrape import fetch_html, ScrapeError


URL = 'https://mobalytics.gg/poe-2/profile/example/builds/example-guide'


def http_error(code):
    return HTTPError(URL, code, 'HTTP error', None, BytesIO(b''))


class TestHttpFallback(unittest.TestCase):

    def test_standard_client_success_does_not_need_optional_dependency(self):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'<html>guide</html>'
        with patch('guide2pob.scrape.urllib.request.urlopen',
                   return_value=response) as urlopen, patch.dict(
                       'sys.modules', {'curl_cffi': None}):
            self.assertEqual(fetch_html(URL, timeout=12), '<html>guide</html>')
        urlopen.assert_called_once()
        self.assertEqual(urlopen.call_args.kwargs['timeout'], 12)

    def test_403_uses_optional_client_once(self):
        requests = Mock()
        requests.get.return_value.text = '<html>guide</html>'
        with patch('guide2pob.scrape.urllib.request.urlopen',
                   side_effect=http_error(403)) as urlopen, patch.dict(
                       'sys.modules', {'curl_cffi': SimpleNamespace(requests=requests)}):
            self.assertEqual(fetch_html(URL, timeout=12), '<html>guide</html>')
        urlopen.assert_called_once()
        requests.get.assert_called_once_with(URL, impersonate='chrome', timeout=12)
        requests.get.return_value.raise_for_status.assert_called_once_with()

    def test_missing_dependency_reports_install_instruction(self):
        with patch('guide2pob.scrape.urllib.request.urlopen',
                   side_effect=http_error(403)), patch.dict(
                       'sys.modules', {'curl_cffi': None}):
            with self.assertRaisesRegex(ScrapeError, 'python -m pip install curl_cffi'):
                fetch_html(URL)

    def test_other_failures_do_not_retry(self):
        for error in (http_error(401), http_error(404), http_error(429),
                      http_error(503), URLError('network unavailable')):
            with self.subTest(error=error):
                requests = Mock()
                with patch('guide2pob.scrape.urllib.request.urlopen',
                           side_effect=error), patch.dict(
                               'sys.modules', {'curl_cffi': SimpleNamespace(requests=requests)}):
                    with self.assertRaises(ScrapeError):
                        fetch_html(URL)
                requests.get.assert_not_called()

    def test_fallback_failure_is_reported_without_another_retry(self):
        requests = Mock()
        requests.get.return_value.raise_for_status.side_effect = RuntimeError('HTTP 403')
        with patch('guide2pob.scrape.urllib.request.urlopen',
                   side_effect=http_error(403)), patch.dict(
                       'sys.modules', {'curl_cffi': SimpleNamespace(requests=requests)}):
            with self.assertRaisesRegex(ScrapeError, 'optional HTTP client: HTTP 403'):
                fetch_html(URL)
        requests.get.assert_called_once()

    def test_unrelated_host_is_rejected(self):
        with patch('guide2pob.scrape.urllib.request.urlopen') as urlopen:
            with self.assertRaisesRegex(ScrapeError, 'not a mobalytics URL'):
                fetch_html('https://example.com/mobalytics.gg')
        urlopen.assert_not_called()


class TestLocalSave(unittest.TestCase):

    def test_descriptive_input_filename(self):
        self.assertEqual(_mobalytics_slug('/tmp/sunder-titan.html', 'Starter'),
                         'sunder-titan')

    def test_generic_filename_uses_guide_name(self):
        self.assertEqual(_mobalytics_slug('/tmp/build.json', 'Sunder Titan Starter'),
                         'Sunder-Titan-Starter')

    def test_url_slug_unchanged(self):
        self.assertEqual(_mobalytics_slug(URL, 'Starter'), 'example-guide')

    def test_flatpak_builds_directory_detection(self):
        with tempfile.TemporaryDirectory() as home:
            builds = (Path(home) / '.var' / 'app' /
                      'community.pathofbuilding.PathOfBuilding' / 'data' /
                      'RustyPathOfBuilding2' / 'userdata' /
                      'Path of Building (PoE2)' / 'Builds')
            builds.mkdir(parents=True)
            override = Path(home) / 'OtherBuilds'
            override.mkdir()
            with patch('guide2pob.pobdata.os.path.expanduser', return_value=home), patch.dict(
                    'os.environ', {'POB2_BUILDS_PATH': ''}):
                self.assertEqual(find_builds_dir(), str(builds))
                self.assertEqual(find_builds_dir(str(override)), str(override))
                with patch.dict('os.environ', {'POB2_BUILDS_PATH': str(override)}):
                    self.assertEqual(find_builds_dir(), str(override))


if __name__ == '__main__':
    unittest.main()
