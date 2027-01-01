"""Offline CLI integration tests for the complete guide-to-build pipeline.

Only network and external-process boundaries are mocked. Real source parsers,
converters, PoB data readers, file writers and the .build exporter run against
small synthetic provider documents and a temporary PoB data directory.
"""
import base64
import contextlib
import copy
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
import xml.etree.ElementTree as ET
import zlib

from guide2pob import cli
from tests.fixtures import sample_maxroll_planner, sample_variant


MAXROLL_URL = 'https://maxroll.gg/poe2/build-guides/synthetic-campaign'
PLANNER_URL = 'https://maxroll.gg/poe2/planner/synthetic'
MOBALYTICS_URL = 'https://mobalytics.gg/poe-2/profile/example/builds/synthetic-mobalytics'
NODE_IDS = (100, 200, 300, 400, 500, 600, 7960, 111, 222, 333, 444,
            12345, 23710, 33141)


def campaign_planner():
    planner = sample_maxroll_planner()
    planner['name'] = 'Synthetic Maxroll Contagion Lich Campaign'
    planner['passives']['variants'] = [
        {'name': 'Damage First', 'history': [
            {'add': [100, 200]}, {'add': [300]},
            {'remove': [200], 'add': [400, 7960, {'id': 500, 'set': 2}]},
        ], 'attributes': {'400': 1}, 'jewels': {'7960': 10}},
        {'name': 'Speed First', 'history': [
            {'add': [100, 400]}, {'add': [300, {'id': 600, 'set': 2}]},
        ]},
    ]
    initial, final = planner['skills']['steps']
    planner['skills']['steps'] = [
        dict(copy.deepcopy(initial if i < 5 else final), name=f'Act {i}')
        for i in range(1, 6)
    ]
    for variant, name in zip(planner['equipment']['variants'], ('Act 1', 'Act 3')):
        variant['name'] = name
    planner['widgetNotes'] = {'passives': {'root': {'children': [
        {'type': 'paragraph', 'children': [{'text': 'Choose damage first.'}]}
    ]}}}
    return planner


def campaign_document():
    early = sample_variant()
    early['id'] = 'early'
    early['passiveTree']['jewels'] = []
    late = copy.deepcopy(early)
    late['id'] = 'late'
    tree = late['passiveTree']
    tree['mainTree'] = {
        'selectedSlugs': ['node-12345', 'node-333', 'node-444'],
        'priorityList': [
            {'slug': 'node-333', 'name': 'Common passive'},
            {'slug': 'node-111', 'name': 'First weapon path'},
        ],
    }
    tree['set1Tree'] = {'selectedSlugs': ['node-111', 'node-333', 'node-111']}
    tree['set2Tree'] = {'selectedSlugs': ['node-222', 'node-333', 'node-444']}
    tree['attributeNodes'] = [{'nodeSlug': 'node-333', 'attribute': 'dex'}]
    late['skillGems'] = {
        'gems': [
            {'activeSkill': {'gemSlug': 'contagionplayer', 'name': 'Contagion'},
             'subSkills': [{'gemSlug': 'supportcontrolleddestructionplayer'},
                           {'gemSlug': 'supportunleashplayer'}]},
            {'activeSkill': {'gemSlug': 'sunderplayer', 'name': 'Sunder'},
             'subSkills': [{'gemSlug': 'supportunleashplayer'}]},
        ],
        'priorityGems': [
            {'gemSlug': 'contagionplayer', 'name': 'Contagion', 'gemType': 'ACTIVE'},
            {'gemSlug': 'supportcontrolleddestructionplayer', 'gemType': 'SUPPORT',
             'parentActiveSkillGemSlug': 'contagionplayer'},
            {'gemSlug': 'supportunleashplayer', 'gemType': 'SUPPORT',
             'parentActiveSkillGemSlug': 'contagionplayer',
             'notes': 'Upgrade "this" & then proceed.\nSecond line.'},
            {'gemSlug': 'supportunleashplayer', 'gemType': 'SUPPORT',
             'parentActiveSkillGemSlug': 'sunderplayer'},
        ],
    }
    # Deliberately reverse source order to exercise progression sorting.
    return {'name': 'Synthetic Mobalytics Contagion Lich Campaign',
            'buildVariants': {'values': [late, early]}}


def mobalytics_html(doc):
    state = {'poe2State': {'userGeneratedDocumentBySlugifiedName':
                         {'data': {'data': doc}}}}
    return ('<html><body><button data-key="late"><div>Act 3</div></button>'
            '<button data-key="early"><div>Act 1</div></button>'
            '<script>window.__PRELOADED_STATE__=' + json.dumps(state)
            + ';</script></body></html>')


def maxroll_html(planner):
    inner = copy.deepcopy(planner)
    items = inner.pop('items')
    outer = {'profiles': [inner], 'activeProfile': 0, 'items': items}
    state = {'state': {'loaderData': {'poe2-planner-by-id': {'profile': {
        'name': planner['name'], 'ascendancy': planner['ascendancy'],
        'data': json.dumps(outer),
    }}}}}
    return '<script>window.__remixContext = ' + json.dumps(state) + ';</script>'


class TestImportIntegration(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.install = self.root / 'PoB'
        self.builds = self.root / 'Builds'
        self.imports = self.builds / 'Imported Guides'
        self.out = self.root / 'guide2pob-exports'
        self.planner_dir = self.root / 'BuildPlanner'
        self.cache = self.root / 'cache'
        tree = self.install / 'TreeData' / '1_0'
        data = self.install / 'Data'
        for directory in (self.builds, self.out, self.cache, tree, data):
            directory.mkdir(parents=True)
        nodes = []
        for nid in NODE_IDS:
            fields = ('ascendancyName="Lich"' if nid in (23710, 33141)
                      else 'isJewelSocket=true' if nid == 7960 else '')
            nodes.append(f'[{nid}]={{{fields}}}')
        (tree / 'tree.lua').write_text('nodes={' + ','.join(nodes) + '}',
                                       encoding='utf-8')
        gems = []
        for name, key, effect in (
            ('Contagion', 'SkillGemContagion', 'contagionplayer'),
            ('Sunder', 'SkillGemSunder', 'sunderplayer'),
            ('Unleash', 'SupportGemUnleash', 'supportunleashplayer'),
            ('Controlled Destruction', 'SupportGemControlledDestruction',
             'supportcontrolleddestructionplayer'),
        ):
            game_id = 'Metadata/Items/Gems/' + key
            gems.append(f'["{game_id}"] = {{\n'
                        f'\tname = "{name}",\n\tgameId = "{game_id}",\n'
                        f'\tgrantedEffectId = "{effect}",\n\tTier = 1,\n\t}},\n')
        (data / 'Gems.lua').write_text('return {\n' + ''.join(gems) + '}\n',
                                      encoding='utf-8')
        self.write_json(self.cache / 'poe2-skilltree.json', {'nodes': {
            str(nid): {'skill': nid, 'id': f'passive{nid}'} for nid in NODE_IDS
        }})
        self.maxroll = self.root / 'maxroll-campaign.json'
        self.mob = self.root / 'mobalytics-campaign.html'
        self.write_json(self.maxroll, campaign_planner())
        self.mob.write_text(mobalytics_html(campaign_document()), encoding='utf-8')
        self.start_patch(patch.dict(os.environ, {'POB2_BUILDS_PATH': str(self.builds)}))
        self.start_patch(patch('guide2pob.buildfile._default_cache_dir',
                               return_value=str(self.cache)))
        self.urlopen = self.start_patch(patch('urllib.request.urlopen',
                                             side_effect=AssertionError('Unexpected network request')))
        self.upload = self.start_patch(patch('guide2pob.cli.upload_pobbin',
                                             side_effect=AssertionError('Unexpected upload')))
        self.open_pob = self.start_patch(patch('guide2pob.cli._open_pob2',
                                               side_effect=AssertionError('Unexpected PoB launch')))
        self.open_url = self.start_patch(patch('guide2pob.cli._open_url',
                                               side_effect=AssertionError('Unexpected URL launch')))

    def start_patch(self, patcher):
        mock = patcher.start()
        self.addCleanup(patcher.stop)
        return mock

    def tearDown(self):
        self.upload.assert_not_called()
        self.open_pob.assert_not_called()
        self.open_url.assert_not_called()

    @staticmethod
    def write_json(path, obj):
        path.write_text(json.dumps(obj), encoding='utf-8')

    def run_import(self, *sources, flags=(), expected=0, offline=True):
        args = [str(source) for source in sources] + [
            '--pob-path', str(self.install), '-o', str(self.out),
            *flags,
        ]
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(io.StringIO()):
            rc = cli.main(args)
        self.assertEqual(rc, expected, stderr.getvalue())
        if offline:
            self.urlopen.assert_not_called()
        return stderr.getvalue()

    def verify_saved(self, slug):
        xml = (self.imports / (slug + '.xml')).read_text(encoding='utf-8')
        self.assertEqual((self.guide_folder(slug) / (slug + '.pob.xml')).read_text(encoding='utf-8'), xml)
        code = (self.guide_folder(slug) / (slug + '.pob.txt')).read_text(encoding='utf-8')
        self.assertEqual(zlib.decompress(base64.b64decode(code)).decode('utf-8'), xml)
        root = ET.fromstring(xml)
        self.assertEqual(root.tag, 'PathOfBuilding2')
        self.assertEqual(root.find('Build').get('ascendClassName'), 'Lich')
        gems = root.findall('.//Gem')
        self.assertTrue(gems)
        for gem in gems:
            self.assertTrue(gem.get('gemId'), gem.attrib)
            self.assertTrue(gem.get('skillId'), gem.attrib)
        ids = [item.get('id') for item in root.findall('./Items/Item')]
        self.assertEqual(len(ids), len(set(ids)))
        for ref in root.findall('.//Slot') + root.findall('.//Socket'):
            self.assertIn(ref.get('itemId'), set(ids) | {'0'})
        return root

    def guide_folder(self, slug):
        return self.out / slug

    def buildfile_path(self, slug, label):
        return self.guide_folder(slug) / ('Contagion Lich - ' + label + '.build')

    def read_buildfile(self, slug, label):
        return json.loads(self.buildfile_path(slug, label).read_text(encoding='utf-8'))

    def test_maxroll_full_import_and_in_game_export(self):
        self.run_import(self.maxroll, flags=('--buildfile',))
        root = self.verify_saved('maxroll-campaign')
        specs = root.findall('./Tree/Spec')
        self.assertEqual([s.get('nodes') for s in specs], [
            '100,200', '100,200,300', '100,300,400,7960,500',
            '100,400', '100,400,300,600',
        ])
        self.assertEqual(specs[2].find('WeaponSet2').get('nodes'), '500')
        self.assertEqual(specs[2].find('./Overrides/AttributeOverride').get('dexNodes'), '400')
        self.assertIsNotNone(specs[2].find("./Sockets/Socket[@nodeId='7960']"))
        self.assertEqual([s.get('title') for s in root.findall('./Skills/SkillSet')],
                         [f'Act {i}' for i in range(1, 6)])
        self.assertEqual([s.get('title') for s in root.findall('./Items/ItemSet')],
                         ['Act 1', 'Act 3'])
        self.assertIn('Choose damage first.', root.findtext('Notes'))
        doc = self.read_buildfile('maxroll-campaign', 'Damage First')
        self.assertEqual({p.name for p in self.guide_folder('maxroll-campaign').glob('*.build')},
                         {'Contagion Lich - Damage First.build', 'Contagion Lich - Speed First.build'})
        self.assertEqual(doc['name'], 'Contagion Lich - Damage First')
        passives = {n['id']: n for n in doc['passives']}
        self.assertEqual(set(passives), {f'passive{i}' for i in (100, 200, 300, 400, 7960, 500)})
        self.assertLess(passives['passive200']['level_interval'][1], 100)
        self.assertEqual(passives['passive100']['level_interval'], [1, 100])
        alternative = self.read_buildfile('maxroll-campaign', 'Speed First')
        self.assertIn('passive600', {n['id'] for n in alternative['passives']})
        self.assertNotIn('passive200', {n['id'] for n in alternative['passives']})
        self.assertEqual(passives['passive500']['weapon_set'], 2)
        self.assertEqual(passives['passive400']['additional_text'], 'Allocate Dexterity')
        self.assertTrue(doc['skills'])
        self.assertIn('BodyArmour1', {i['inventory_id'] for i in doc['inventory_slots']})

    def test_mobalytics_full_import_and_in_game_export(self):
        self.run_import(self.mob, flags=('--buildfile',))
        root = self.verify_saved('mobalytics-campaign')
        specs = root.findall('./Tree/Spec')
        self.assertEqual([s.get('title') for s in specs], ['Act 1', 'Act 3'])
        final = specs[1]
        nodes = final.get('nodes').split(',')
        self.assertEqual(set(nodes), {str(i) for i in (12345, 333, 444, 23710, 33141, 111, 222)})
        self.assertEqual(len(nodes), len(set(nodes)))
        self.assertEqual(final.find('WeaponSet1').get('nodes'), '111')
        self.assertEqual(final.find('WeaponSet2').get('nodes'), '222')
        self.assertEqual(final.find("./Notes/Note[@nodeId='111']").text, 'Passive priority 2')
        self.assertEqual(final.find("./Notes/Note[@nodeId='23710']").text, 'Ascendancy priority 1')
        skillsets = root.findall('./Skills/SkillSet')
        self.assertEqual([s.get('title') for s in skillsets], ['Act 1', 'Act 3'])
        contagion, sunder = skillsets[1].findall('Skill')
        note = 'Support priority 2\nUpgrade "this" & then proceed.\nSecond line.'
        self.assertEqual(contagion.findall('Gem')[2].get('note'), note)
        self.assertEqual(sunder.findall('Gem')[1].get('note'), 'Support priority 1')
        doc = self.read_buildfile('mobalytics-campaign', 'Campaign')
        self.assertEqual(doc['name'], 'Contagion Lich - Campaign')
        passives = {n['id']: n for n in doc['passives']}
        self.assertEqual(passives['passive111']['weapon_set'], 1)
        self.assertEqual(passives['passive222']['weapon_set'], 2)
        self.assertNotIn('weapon_set', passives['passive333'])
        self.assertIn('Allocate Dexterity', passives['passive333']['additional_text'])
        self.assertIn('Passive priority 1', passives['passive333']['additional_text'])
        self.assertEqual(passives['passive23710']['additional_text'], 'Ascendancy priority 1')
        skills = [s for s in doc['skills'] if s.get('additional_text') == 'Skill priority 1']
        self.assertTrue(skills)
        self.assertIn(note, [s.get('additional_text') for skill in skills
                             for s in skill.get('support_skills', [])])
        self.assertTrue(any(s.get('additional_text') == 'Support priority 1'
                            for skill in doc['skills']
                            for s in skill.get('support_skills', [])))
        self.assertEqual(passives['passive12345']['level_interval'], [1, 100])

    def test_mixed_local_batch_and_offline_defaults(self):
        with patch('guide2pob.cli._node_id_map') as node_map:
            self.run_import(self.maxroll, self.mob)
        node_map.assert_not_called()
        for slug in ('maxroll-campaign', 'mobalytics-campaign'):
            self.verify_saved(slug)
        self.assertFalse(list(self.out.rglob('*.build')))
        self.assertFalse(self.planner_dir.exists())
        self.assertEqual({p.name for p in self.imports.glob('*.xml')},
                         {'maxroll-campaign.xml', 'mobalytics-campaign.xml'})

    def test_portable_pob_filenames_identify_the_guide(self):
        self.run_import(self.maxroll, self.mob)
        for slug in ('maxroll-campaign', 'mobalytics-campaign'):
            self.assertEqual(
                {p.name for p in self.guide_folder(slug).iterdir()},
                {slug + '.pob.txt', slug + '.pob.xml', '.guide2pob-exports.json'})
            self.verify_saved(slug)

    def test_manifest_records_all_generated_files_and_native_copy(self):
        import hashlib
        self.run_import(self.maxroll, flags=('--buildfile',))
        folder = self.guide_folder('maxroll-campaign')
        manifest = json.loads((folder / '.guide2pob-exports.json').read_text())
        self.assertEqual(manifest['version'], 2)
        actual = {p.name for p in folder.iterdir() if not p.name.startswith('.')}
        self.assertEqual(set(manifest['files']), actual)
        for name, record in manifest['files'].items():
            self.assertEqual(record['sha256'], hashlib.sha256((folder / name).read_bytes()).hexdigest())
        native = self.imports / 'maxroll-campaign.xml'
        key = os.path.normcase(os.path.abspath(native))
        self.assertEqual(manifest['native_files'][key]['sha256'],
                         hashlib.sha256(native.read_bytes()).hexdigest())

    def test_reimport_preserves_edited_exports_and_native_copy(self):
        self.run_import(self.maxroll, flags=('--buildfile',))
        folder = self.guide_folder('maxroll-campaign')
        code = folder / 'maxroll-campaign.pob.txt'
        xml = folder / 'maxroll-campaign.pob.xml'
        native = self.imports / 'maxroll-campaign.xml'
        route = self.buildfile_path('maxroll-campaign', 'Damage First')
        xml.write_text('local portable XML edit', encoding='utf-8')
        native.write_text('local native XML edit', encoding='utf-8')
        route.write_text('local planner edit', encoding='utf-8')
        planner = campaign_planner()
        planner['name'] = 'Updated web Contagion Lich guide'
        self.write_json(self.maxroll, planner)
        stderr = self.run_import(self.maxroll, flags=('--buildfile',))
        self.assertIn('preserved modified or untracked native PoB build', stderr)
        self.assertEqual(xml.read_text(), 'local portable XML edit')
        self.assertEqual(native.read_text(), 'local native XML edit')
        self.assertEqual(route.read_text(), 'local planner edit')
        replacement = folder / 'maxroll-campaign (2).pob.xml'
        replacement_code = folder / 'maxroll-campaign (2).pob.txt'
        self.assertIn('Updated web Contagion Lich guide', replacement.read_text())
        self.assertEqual(zlib.decompress(base64.b64decode(replacement_code.read_text())).decode(),
                         replacement.read_text())
        self.assertFalse(code.exists())
        self.assertTrue((folder / 'Contagion Lich - Damage First (2).build').exists())
        before = {p.name for p in folder.iterdir()}
        self.run_import(self.maxroll, flags=('--buildfile', '--force'))
        self.assertEqual(native.read_bytes(), replacement.read_bytes())
        self.assertEqual(xml.read_text(), 'local portable XML edit')
        self.assertEqual(route.read_text(), 'local planner edit')
        self.assertEqual({p.name for p in folder.iterdir()}, before)

    def test_default_reimport_preserves_existing_buildfile(self):
        self.run_import(self.maxroll, flags=('--buildfile',))
        buildfile = self.buildfile_path('maxroll-campaign', 'Damage First')
        original = buildfile.read_bytes()
        with patch('guide2pob.cli._node_id_map') as node_map:
            self.run_import(self.maxroll)
        node_map.assert_not_called()
        self.assertEqual(buildfile.read_bytes(), original)
        self.verify_saved('maxroll-campaign')

    def test_reimport_updates_only_generated_build(self):
        self.run_import(self.maxroll, self.mob, flags=('--buildfile',))
        unrelated = self.builds / 'unrelated.xml'
        unrelated.write_text('Manual build', encoding='utf-8')
        original = (self.imports / 'maxroll-campaign.xml').read_bytes()
        original_game = (self.buildfile_path('maxroll-campaign', 'Damage First')).read_bytes()
        planner = campaign_planner()
        planner['name'] = 'Updated synthetic Contagion Lich guide'
        planner['passives']['variants'][0]['history'][-1]['add'].append(600)
        self.write_json(self.maxroll, planner)
        other = (self.imports / 'mobalytics-campaign.xml').read_bytes()
        self.run_import(self.maxroll, flags=('--buildfile',))
        root = self.verify_saved('maxroll-campaign')
        self.assertIn('Updated synthetic Contagion Lich guide', root.findtext('Notes'))
        self.assertIn('600', root.findall('./Tree/Spec')[2].get('nodes').split(','))
        self.assertNotEqual((self.imports / 'maxroll-campaign.xml').read_bytes(), original)
        self.assertNotEqual((self.buildfile_path('maxroll-campaign', 'Damage First')).read_bytes(), original_game)
        self.assertEqual((self.imports / 'mobalytics-campaign.xml').read_bytes(), other)
        self.assertEqual(unrelated.read_text(encoding='utf-8'), 'Manual build')
        self.assertEqual(len(list(self.imports.glob('*.xml'))), 2)

    def test_reimport_cleans_only_its_own_stale_managed_routes(self):
        self.run_import(self.maxroll, self.mob, flags=('--buildfile',))
        stale = self.buildfile_path('maxroll-campaign', 'Speed First')
        self.assertTrue(stale.exists())
        legacy = self.planner_dir / 'maxroll-campaign.build'
        legacy.parent.mkdir()
        legacy.write_text('previous flat export', encoding='utf-8')
        manual = self.buildfile_path('maxroll-campaign', 'Manual')
        manual.write_text('manual download', encoding='utf-8')
        other = self.buildfile_path('mobalytics-campaign', 'Campaign')
        before = other.read_bytes()
        planner = campaign_planner()
        planner['passives']['variants'].pop()
        self.write_json(self.maxroll, planner)
        self.run_import(self.maxroll, flags=('--buildfile',))
        self.assertFalse(stale.exists())
        self.assertTrue(self.buildfile_path('maxroll-campaign', 'Damage First').exists())
        self.assertEqual(legacy.read_text(encoding='utf-8'), 'previous flat export')
        self.assertEqual(manual.read_text(encoding='utf-8'), 'manual download')
        self.assertEqual(other.read_bytes(), before)

    def test_reimport_replaces_previous_unprefixed_generated_names(self):
        from guide2pob.planner_files import write_guide_buildfiles
        previous = write_guide_buildfiles(
            self.out, 'maxroll-campaign', [('Damage First', {'name': 'Old'})],
            source=str(self.maxroll))
        manual = self.guide_folder('maxroll-campaign') / 'Manual.build'
        manual.write_text('manual', encoding='utf-8')
        self.run_import(self.maxroll, flags=('--buildfile',))
        self.assertFalse(Path(previous[0]).exists())
        self.assertTrue(self.buildfile_path('maxroll-campaign', 'Damage First').exists())
        self.assertEqual(manual.read_text(encoding='utf-8'), 'manual')

    def test_separate_variant_imports_share_the_guide_folder(self):
        self.run_import(self.mob, flags=('--buildfile', '--no-merge'))
        folder = self.guide_folder('mobalytics-campaign')
        self.assertEqual({p.name for p in folder.glob('*.build')},
                         {'Contagion Lich - Act 1.build', 'Contagion Lich - Act 3.build'})
        self.assertEqual({p.name for p in folder.glob('*.xml')},
                         {'mobalytics-campaign-Act-1.pob.xml', 'mobalytics-campaign-Act-3.pob.xml'})
        self.assertEqual({p.name for p in folder.glob('*.txt')},
                         {'mobalytics-campaign-Act-1.pob.txt', 'mobalytics-campaign-Act-3.pob.txt'})
        self.run_import(self.mob, flags=('--buildfile',))
        self.assertEqual({p.name for p in folder.glob('*.build')},
                         {'Contagion Lich - Act 1.build', 'Contagion Lich - Act 3.build',
                          'Contagion Lich - Campaign.build'})

    def test_partial_batch_failure_continues(self):
        invalid_html = self.root / 'invalid.html'
        invalid_html.write_text('<html>Not a build</html>', encoding='utf-8')
        invalid_planner = self.root / 'invalid-maxroll.json'
        planner = campaign_planner()
        planner['passives']['variants'][0]['history'][1] = {'remove': [999]}
        self.write_json(invalid_planner, planner)
        stderr = self.run_import(invalid_html, invalid_planner, self.maxroll, self.mob,
                                 expected=2)
        self.assertIn('2 ok, 2 failed', stderr)
        self.verify_saved('maxroll-campaign')
        self.verify_saved('mobalytics-campaign')
        self.assertEqual(len(list(self.imports.glob('*.xml'))), 2)

    def test_install_userdata_wins_over_documents(self):
        # Reproduce a Flatpak installation coexisting with a Documents
        # Builds directory, with no explicit Builds override.
        home = self.root / 'home'
        documents = home / 'Documents' / 'Path of Building (PoE2)' / 'Builds'
        documents.mkdir(parents=True)
        associated = (self.install / 'userdata' /
                      'Path of Building (PoE2)' / 'Builds')
        associated.mkdir(parents=True)
        self.imports = associated / 'Imported Guides'
        with patch.dict(os.environ, {'POB2_BUILDS_PATH': ''}), \
                patch('guide2pob.pobdata.os.path.expanduser',
                      side_effect=lambda path: str(home) if path == '~' else path):
            self.run_import(self.maxroll, self.mob)
        self.verify_saved('maxroll-campaign')
        self.verify_saved('mobalytics-campaign')
        self.assertFalse((documents / 'Imported Guides').exists())

    def test_missing_builds_warns_but_keeps_local_output(self):
        with patch('guide2pob.cli.find_builds_dir', return_value=None):
            stderr = self.run_import(self.maxroll, flags=('--buildfile',))
        self.assertIn('skipping automatic save to Imported Guides', stderr)
        self.assertFalse(self.imports.exists())
        self.assertTrue((self.guide_folder('maxroll-campaign') / 'maxroll-campaign.pob.txt').is_file())
        self.assertTrue((self.guide_folder('maxroll-campaign') / 'maxroll-campaign.pob.xml').is_file())
        self.assertTrue(self.buildfile_path('maxroll-campaign', 'Damage First').is_file())

    def test_missing_install_still_saves_to_configured_builds(self):
        with patch('guide2pob.cli.find_install', return_value=None):
            stderr = self.run_import(self.maxroll, flags=('--ascendancy', 'Lich'))
        self.assertIn('no Path of Building (PoE2) install found', stderr)
        self.assertTrue((self.imports / 'maxroll-campaign.xml').is_file())

    def test_output_opt_outs(self):
        self.run_import(self.maxroll, self.mob, flags=('--buildfile', '--no-save-pob'))
        self.assertFalse(self.imports.exists())
        self.assertFalse(self.planner_dir.exists())
        for slug, label in (('maxroll-campaign', 'Damage First'),
                            ('mobalytics-campaign', 'Campaign')):
            self.assertTrue((self.guide_folder(slug) / (slug + '.pob.txt')).is_file())
            self.assertTrue((self.guide_folder(slug) / (slug + '.pob.xml')).is_file())
            self.assertTrue(self.buildfile_path(slug, label).is_file())
        self.run_import(self.maxroll, self.mob, flags=('--no-buildfile',))
        self.verify_saved('maxroll-campaign')
        self.verify_saved('mobalytics-campaign')
        self.assertFalse(self.planner_dir.exists())

    def test_custom_buildfile_root_and_new_portable_root(self):
        custom = self.root / 'not-created-yet'
        self.run_import(self.maxroll, flags=(
            '-o', str(custom), '--buildfile', '--buildfile-dir', str(self.planner_dir)))
        self.assertTrue((custom / 'maxroll-campaign' / 'maxroll-campaign.pob.txt').is_file())
        self.assertTrue((custom / 'maxroll-campaign' / 'maxroll-campaign.pob.xml').is_file())
        self.assertTrue((self.planner_dir / 'maxroll-campaign' / 'Contagion Lich - Damage First.build').is_file())
        self.assertFalse(list(custom.rglob('*.build')))
        self.assertFalse((self.planner_dir / 'Imported Guides').exists())

    def test_no_xml_only_disables_portable_copy(self):
        self.run_import(self.maxroll, flags=('--no-xml', '--buildfile'))
        self.assertTrue((self.guide_folder('maxroll-campaign') / 'maxroll-campaign.pob.txt').is_file())
        self.assertFalse((self.guide_folder('maxroll-campaign') / 'maxroll-campaign.pob.xml').exists())
        self.assertTrue((self.imports / 'maxroll-campaign.xml').is_file())
        self.assertTrue(self.buildfile_path('maxroll-campaign', 'Damage First').is_file())

    def test_mixed_url_batch_with_mocked_http_fallback(self):
        def response(req, timeout):
            url = req.full_url
            if url == MAXROLL_URL:
                return io.BytesIO(f'<a href="{PLANNER_URL}">Planner</a>'.encode('utf-8'))
            if url == PLANNER_URL:
                return io.BytesIO(maxroll_html(campaign_planner()).encode('utf-8'))
            if url == MOBALYTICS_URL:
                raise HTTPError(url, 403, 'Forbidden', None, io.BytesIO(b''))
            raise AssertionError(f'Unexpected URL: {url}')
        self.urlopen.side_effect = response
        requests = Mock()
        requests.get.return_value.text = mobalytics_html(campaign_document())
        with patch.dict(sys.modules, {'curl_cffi': SimpleNamespace(requests=requests)}):
            self.run_import(MAXROLL_URL, MOBALYTICS_URL, flags=('--buildfile',), offline=False)
        self.assertEqual(self.urlopen.call_count, 3)
        requests.get.assert_called_once_with(MOBALYTICS_URL, impersonate='chrome', timeout=30)
        requests.get.return_value.raise_for_status.assert_called_once_with()
        for slug, url in (('synthetic-campaign', MAXROLL_URL),
                          ('synthetic-mobalytics', MOBALYTICS_URL)):
            root = self.verify_saved(slug)
            self.assertIn(url, root.findtext('Notes'))
            label = 'Damage First' if url == MAXROLL_URL else 'Campaign'
            description = self.read_buildfile(slug, label)['description']
            self.assertEqual(description.split('\n\n', 1)[0], url)
            if url == MAXROLL_URL:
                self.assertIn('Respec at level', description)


if __name__ == '__main__':
    unittest.main()
