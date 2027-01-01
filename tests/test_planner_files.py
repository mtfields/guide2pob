"""Safe per-guide folder names, collisions, and managed reimport cleanup."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest

from guide2pob.planner_files import ExportManifest, MANIFEST, write_guide_buildfiles


class TestPlannerFiles(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / 'guide'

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
                         self.root / 'Build')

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

    def test_split_reimport_replaces_only_unchanged_managed_campaign(self):
        previous, other = self.write('Campaign', 'Endgame')
        previous_bytes = previous.read_bytes()
        manual = self.folder / 'Manual.build'
        manual.write_text('manual', encoding='utf-8')
        paths = self.write('Campaign 1-30', 'Campaign 31+', 'Endgame')
        self.assertFalse(previous.exists())
        self.assertIn(other, paths)
        self.assertEqual(manual.read_text(encoding='utf-8'), 'manual')
        self.write('Campaign', 'Endgame')
        previous.write_bytes(previous_bytes + b'\n')
        paths = self.write('Campaign 1-30', 'Campaign 31+', 'Endgame')
        self.assertEqual(previous.read_bytes(), previous_bytes + b'\n')
        self.assertTrue(all(path.exists() for path in paths))

    def test_invalid_batch_does_not_touch_existing_exports(self):
        paths = self.write('Campaign', 'Alternative')
        before = {p.name: p.read_bytes() for p in self.folder.iterdir()}
        with self.assertRaisesRegex(ValueError, 'inventory'):
            write_guide_buildfiles(self.root, 'guide', [
                ('New', {'name': 'New'}),
                ('Broken', {'name': 'Broken',
                            'inventory_slots': [{'inventory_id': 'Helm'}]}),
            ], source='source')
        self.assertEqual({p.name: p.read_bytes() for p in self.folder.iterdir()}, before)
        self.assertTrue(all(p.exists() for p in paths))

    def test_empty_export_does_not_remove_existing_routes(self):
        paths = self.write('Campaign', 'Alternative')
        with self.assertRaisesRegex(ValueError, 'No Build Planner documents'):
            self.write()
        self.assertTrue(all(p.exists() for p in paths))

    def test_v1_manifest_migrates_without_losing_ownership(self):
        self.folder.mkdir(parents=True)
        path = self.folder / 'Campaign.build'
        data = b'old generated content'
        path.write_bytes(data)
        (self.folder / MANIFEST).write_text(json.dumps({
            'version': 1, 'files': {path.name: {
                'source': hashlib.sha256(b'source').hexdigest(),
                'kind': 'merged', 'sha256': hashlib.sha256(data).hexdigest()
            }}
        }), encoding='utf-8')
        self.assertEqual(self.write('Campaign'), [path])
        manifest = json.loads((self.folder / MANIFEST).read_text())
        self.assertEqual(manifest['version'], 2)
        self.assertEqual(manifest['files'][path.name]['type'], 'build')
        self.assertEqual(json.loads(path.read_text()), {'name': 'Campaign'})

    def test_identical_owned_export_is_not_rewritten(self):
        path, = self.write('Campaign')
        os.utime(path, (1000000000, 1000000000))
        before = path.stat().st_mtime_ns
        self.assertEqual(self.write('Campaign'), [path])
        self.assertEqual(path.stat().st_mtime_ns, before)

    def test_local_edit_matching_new_output_is_not_rewritten(self):
        path, = self.write('Campaign')
        payload = json.dumps({'name': 'Campaign', 'description': 'changed'}, indent=2).encode()
        path.write_bytes(payload)
        os.utime(path, (1000000000, 1000000000))
        before = path.stat().st_mtime_ns
        paths = write_guide_buildfiles(self.root, 'guide', [
            ('Campaign', {'name': 'Campaign', 'description': 'changed'})
        ], source='source')
        self.assertEqual(paths, [str(path)])
        self.assertEqual(path.stat().st_mtime_ns, before)
        self.assertEqual(json.loads((self.folder / MANIFEST).read_text())['files']
                         [path.name]['sha256'], hashlib.sha256(payload).hexdigest())

    def test_pob_group_preserves_untracked_and_edited_members(self):
        self.folder.mkdir(parents=True)
        manual = self.folder / 'guide.pob.xml'
        manual.write_text('untracked', encoding='utf-8')

        def write(code, xml):
            manifest = ExportManifest(self.folder, source='source', slug='guide')
            entries = [('.pob.txt', code, 'pob-code'), ('.pob.xml', xml, 'pob-xml')]
            paths = manifest.write_group('guide', entries)
            manifest.cleanup({entry[2] for entry in entries})
            manifest.save()
            return paths

        code, xml = write(b'code1', b'xml1')
        self.assertEqual(code.name, 'guide (2).pob.txt')
        self.assertEqual(xml.name, 'guide (2).pob.xml')
        self.assertEqual(manual.read_text(), 'untracked')
        self.assertEqual(write(b'code2', b'xml2'), [code, xml])
        self.assertEqual(code.read_bytes(), b'code2')
        self.assertEqual(xml.read_bytes(), b'xml2')
        xml.write_bytes(b'edited')
        new_code, new_xml = write(b'code3', b'xml3')
        self.assertEqual(new_xml.name, 'guide (3).pob.xml')
        self.assertFalse(code.exists())
        self.assertEqual(xml.read_bytes(), b'edited')
        self.assertEqual(write(b'code3', b'xml3'), [new_code, new_xml])
        self.assertEqual(manual.read_text(), 'untracked')

    def test_cleanup_does_not_touch_other_export_types(self):
        self.write('Campaign')
        manifest = ExportManifest(self.folder, source='source', slug='guide')
        code, xml = manifest.write_group('guide', [
            ('.pob.txt', b'code', 'pob-code'), ('.pob.xml', b'xml', 'pob-xml')])
        manifest.save()
        self.write('Other')
        self.assertTrue(code.exists())
        self.assertTrue(xml.exists())
        self.assertFalse((self.folder / 'Campaign.build').exists())
        manifest = ExportManifest(self.folder, source='source', slug='guide')
        manifest.write_group('guide', [('.pob.txt', b'new code', 'pob-code')])
        manifest.cleanup({'pob-code'})
        manifest.save()
        self.assertTrue(xml.exists())
        self.assertTrue((self.folder / 'Other.build').exists())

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
