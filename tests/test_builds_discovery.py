"""Regression tests for selecting a PoB2 Builds directory."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from guide2pob import pobdata


class TestBuildsDiscovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.install = (self.home / '.var' / 'app' /
                        'community.pathofbuilding.PathOfBuilding' /
                        'data' / 'RustyPathOfBuilding2')
        (self.install / 'TreeData').mkdir(parents=True)
        self.associated = (self.install / 'userdata' /
                           'Path of Building (PoE2)' / 'Builds')
        self.associated.mkdir(parents=True)
        self.documents = (self.home / 'Documents' /
                          'Path of Building (PoE2)' / 'Builds')
        self.documents.mkdir(parents=True)
        for patcher in (
            patch.object(pobdata, '_DEFAULT_PATHS', [str(self.install)]),
            patch('guide2pob.pobdata.os.path.expanduser',
                  side_effect=lambda path: str(self.home) if path == '~' else path),
            patch.dict(os.environ, {'POB2_PATH': '', 'POB2_BUILDS_PATH': ''}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_autodetected_flatpak_wins_over_documents(self):
        self.assertEqual(pobdata.find_install(), str(self.install))
        self.assertEqual(pobdata.find_builds_dir(), str(self.associated))

    def test_selected_install_wins_over_default_install(self):
        other = self.home / 'other-install'
        associated = other / 'userdata' / 'Path of Building (PoE2)' / 'Builds'
        associated.mkdir(parents=True)
        self.assertEqual(pobdata.find_builds_dir(install=str(other)), str(associated))

    def test_environment_override_wins_over_associated_directory(self):
        with patch.dict(os.environ, {'POB2_BUILDS_PATH': str(self.documents)}):
            self.assertEqual(pobdata.find_builds_dir(), str(self.documents))

    def test_explicit_override_wins_over_environment(self):
        explicit = self.home / 'explicit'
        explicit.mkdir()
        with patch.dict(os.environ, {'POB2_BUILDS_PATH': str(self.documents)}):
            self.assertEqual(pobdata.find_builds_dir(str(explicit)), str(explicit))

    def test_missing_associated_directory_falls_back_to_documents(self):
        self.associated.rmdir()
        self.assertEqual(pobdata.find_builds_dir(), str(self.documents))

    def test_builds_discovery_without_install(self):
        with patch.object(pobdata, '_DEFAULT_PATHS', []):
            self.assertIsNone(pobdata.find_install())
            self.assertEqual(pobdata.find_builds_dir(), str(self.documents))

    def test_no_builds_directory(self):
        self.associated.rmdir()
        self.documents.rmdir()
        self.assertIsNone(pobdata.find_builds_dir())


if __name__ == '__main__':
    unittest.main()
