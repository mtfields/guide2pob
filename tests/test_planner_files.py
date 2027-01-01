"""Safe per-guide folder names, collisions, and managed reimport cleanup."""
import json
from pathlib import Path
import tempfile
import unittest

from guide2pob.planner_files import MANIFEST, write_guide_buildfiles


class TestPlannerFiles(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / 'Imported Guides' / 'guide'

    def write(self, *labels, slug='guide', source='source', kind='merged'):
        return [Path(p) for p in write_guide_buildfiles(
            self.root, slug, [(label, {'name': label}) for label in labels],
            source=source, kind=kind)]

    def test_per_guide_folder_and_short_names(self):
        self.assertEqual(self.write('Damage First', 'Movement Speed Early'),
                         [self.folder / 'Damage First.build',
                          self.folder / 'Movement Speed Early.build'])
        self.assertEqual(json.loads((self.folder / 'Damage First.build').read_text())['name'],
                         'Damage First')
        self.assertTrue((self.folder / MANIFEST).is_file())
        self.assertEqual(self.write('Damage First'), [self.folder / 'Damage First.build'])
        self.assertFalse((self.folder / 'Movement Speed Early.build').exists())

    def test_duplicate_and_invalid_labels_get_portable_unique_names(self):
        paths = self.write('A:B', 'a?b', 'CON', '..', 'A:B')
        self.assertEqual([p.name for p in paths],
                         ['A_B.build', 'a_b (2).build', '_CON.build',
                          'Build.build', 'A_B (3).build'])
        self.assertEqual(self.write('A:B', 'a?b', 'CON', '..', 'A:B'), paths)
        self.assertEqual(self.write('Campaign', slug='..')[0].parent,
                         self.root / 'Imported Guides' / 'Build')

    def test_preserves_existing_manual_and_edited_files(self):
        self.folder.mkdir(parents=True)
        manual = self.folder / 'Campaign.build'
        manual.write_text('manual', encoding='utf-8')
        path, stale = self.write('Campaign', 'Other')
        self.assertEqual(path.name, 'Campaign (2).build')
        stale.write_text('edited', encoding='utf-8')
        path.write_text('also edited', encoding='utf-8')
        new, = self.write('Campaign')
        self.assertEqual(new.name, 'Campaign (3).build')
        self.assertEqual(manual.read_text(), 'manual')
        self.assertEqual(stale.read_text(), 'edited')
        self.assertEqual(path.read_text(), 'also edited')
        self.assertEqual(self.write('Campaign'), [new])

    def test_never_cleans_other_source_or_individual_variants(self):
        merged, stale = self.write('Campaign', 'Alternative')
        variant, = self.write('Campaign', kind='variant-0')
        other, = self.write('Campaign', source='another-source')
        self.assertEqual(len({merged, stale, variant, other}), 4)
        self.write('Campaign')
        self.assertFalse(stale.exists())
        self.assertTrue(variant.exists())
        self.assertTrue(other.exists())
        self.write('New variant', kind='variant-0')
        self.assertTrue(merged.exists())
        self.assertTrue(variant.exists())

    def test_empty_export_does_not_remove_existing_routes(self):
        paths = self.write('Campaign', 'Alternative')
        with self.assertRaisesRegex(ValueError, 'No Build Planner documents'):
            self.write()
        self.assertTrue(all(p.exists() for p in paths))

    def test_invalid_manifest_does_not_overwrite_files(self):
        self.folder.mkdir(parents=True)
        (self.folder / MANIFEST).write_text('broken', encoding='utf-8')
        manual = self.folder / 'Campaign.build'
        manual.write_text('manual', encoding='utf-8')
        with self.assertRaises(ValueError):
            self.write('Campaign')
        self.assertEqual(manual.read_text(), 'manual')


if __name__ == '__main__':
    unittest.main()
