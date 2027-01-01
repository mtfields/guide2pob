"""Tests for the automatically managed Imported Guides save folder."""
import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from guide2pob.cli import _build_parser, _output


class TestImportedGuidesFolder(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.builds = self.root / 'Builds'
        self.builds.mkdir()
        self.import_dir = self.builds / 'Imported Guides'
        self.args = _build_parser().parse_args([
            'guide.html', '-o', str(self.root / 'output.txt')])
        self.args._pob_builds_dir = str(self.builds)
        self.meta = {'code': 'import-code', 'xml': '<PathOfBuilding2/>'}

    def save(self, idx=None, label=None, game='poe2'):
        with contextlib.redirect_stderr(io.StringIO()):
            _output(self.meta, 'guide', idx, self.args, None,
                    game=game, label=label)

    def test_creates_folder_and_saves_build(self):
        self.assertFalse(self.import_dir.exists())
        with patch('guide2pob.cli._emit_buildfile') as emit:
            self.save()
        emit.assert_not_called()
        self.assertEqual((self.import_dir / 'guide.xml').read_text(encoding='utf-8'),
                         self.meta['xml'])

    def test_reuses_folder_and_does_not_move_existing_builds(self):
        previous = self.builds / 'guide.xml'
        previous.write_text('previous build', encoding='utf-8')
        self.save()
        self.meta['xml'] = '<PathOfBuilding2><Build/></PathOfBuilding2>'
        self.save()
        self.assertEqual(previous.read_text(encoding='utf-8'), 'previous build')
        self.assertEqual(list(self.import_dir.glob('*.xml')),
                         [self.import_dir / 'guide.xml'])
        self.assertEqual((self.import_dir / 'guide.xml').read_text(encoding='utf-8'),
                         self.meta['xml'])

    def test_explicit_txt_path_remains_compatible(self):
        self.save()
        self.assertEqual((self.root / 'output.txt').read_text(), self.meta['code'])
        self.assertEqual((self.root / 'output.xml').read_text(), self.meta['xml'])

    def test_untracked_native_copy_requires_force_unless_identical(self):
        self.import_dir.mkdir()
        native = self.import_dir / 'guide.xml'
        native.write_text('manual', encoding='utf-8')
        self.save()
        self.assertEqual(native.read_text(), 'manual')
        self.args.force = True
        self.save()
        self.assertEqual(native.read_text(), self.meta['xml'])
        self.args.force = False
        self.meta['xml'] = '<PathOfBuilding2><Build/></PathOfBuilding2>'
        self.save()
        self.assertEqual(native.read_text(), self.meta['xml'])

    def test_identical_native_copy_can_be_adopted_without_rewrite(self):
        self.import_dir.mkdir()
        native = self.import_dir / 'guide.xml'
        native.write_text(self.meta['xml'], encoding='utf-8')
        before = native.stat().st_mtime_ns
        self.save()
        self.assertEqual(native.stat().st_mtime_ns, before)
        self.meta['xml'] = '<PathOfBuilding2><Build/></PathOfBuilding2>'
        self.save()
        self.assertEqual(native.read_text(), self.meta['xml'])

    def test_separate_variant_names_retained(self):
        self.save(idx=0, label='Act 1')
        self.save(idx=1)
        self.assertEqual({f.name for f in self.import_dir.glob('*.xml')},
                         {'guide-Act-1.xml', 'guide-v1.xml'})

    def test_no_save_pob_does_not_create_folder(self):
        self.args.save_pob = False
        self.args.buildfile = True
        with patch('guide2pob.cli._emit_buildfile') as emit:
            self.save()
        emit.assert_called_once()
        self.assertFalse(self.import_dir.exists())
        self.assertTrue((self.root / 'output.txt').is_file())
        self.assertTrue((self.root / 'output.xml').is_file())

    def test_poe1_does_not_use_poe2_builds_folder(self):
        self.args.buildfile = True
        with patch('guide2pob.cli._emit_buildfile') as emit:
            self.save(game='poe1')
        emit.assert_not_called()
        self.assertFalse(self.import_dir.exists())

    def test_in_game_export_receives_portable_path(self):
        self.args.buildfile = True
        with patch('guide2pob.cli._emit_buildfile') as emit:
            self.save()
        emit.assert_called_once_with(self.meta['xml'],
                                     str(self.root / 'output.xml'), self.args,
                                     planner_source=None, guide_slug='guide',
                                     guide_name='guide', variant_index=None, variant_label=None,
                                     export_dir=str(self.root))


if __name__ == '__main__':
    unittest.main()
