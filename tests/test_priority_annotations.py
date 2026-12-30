"""Regression coverage for PoB-native passive and gem priority notes."""
import copy
import unittest
import xml.etree.ElementTree as ET

from guide2pob.convert import convert, convert_merged
from tests.fixtures import sample_variant


class TestPriorityAnnotations(unittest.TestCase):
    def variant(self):
        v = sample_variant()
        tree = v['passiveTree']
        tree['mainTree'] = {
            'selectedSlugs': ['node-10', 'node-11', 'node-12'],
            'priorityList': [
                {'slug': 'node-10', 'name': 'First & foremost',
                 'description': 'passive-warrior-class-start31'},
                {'slug': 'node-999', 'name': 'Later'},
                {'slug': 'node-11', 'name': 'Second',
                 'notes': 'Take after "First" & verify.'},
                {'slug': 'node-20', 'name': 'Weapon path'},
            ],
        }
        tree['set1Tree'] = {'selectedSlugs': ['node-20']}
        v['skillGems'] = {
            'gems': [
                {'activeSkill': {'gemSlug': 'sunderplayer', 'name': 'Sunder'},
                 'subSkills': [{'gemSlug': 'supportfirstplayer'},
                               {'gemSlug': 'supportsharedplayer'},
                               {'gemSlug': 'supportunrankedplayer'}]},
                {'activeSkill': {'gemSlug': 'warcryplayer', 'name': 'Warcry'},
                 'subSkills': [{'gemSlug': 'supportsharedplayer'}]},
            ],
            'priorityGems': [
                {'gemSlug': 'sunderplayer', 'name': 'Sunder', 'gemType': 'ACTIVE'},
                {'gemSlug': 'supportfirstplayer', 'name': 'First', 'gemType': 'SUPPORT',
                 'parentActiveSkillGemSlug': 'sunderplayer'},
                {'gemSlug': 'supportsharedplayer', 'name': 'Shared', 'gemType': 'SUPPORT',
                 'parentActiveSkillGemSlug': 'sunderplayer', 'description': 'Use "this" & that.\nThen upgrade.'},
                {'gemSlug': 'supportsharedplayer', 'name': 'Shared', 'gemType': 'SUPPORT',
                 'parentActiveSkillGemSlug': 'warcryplayer'},
                {'gemSlug': 'supportunrankedplayer', 'name': 'Unscoped', 'gemType': 'SUPPORT'},
            ],
        }
        return v

    def test_node_notes_follow_source_order_and_include_weapon_nodes(self):
        root = ET.fromstring(convert(self.variant(), ascendancy_override='Lich')['xml'])
        notes = {n.get('nodeId'): n.text for n in root.findall('./Tree/Spec/Notes/Note')}
        self.assertEqual(notes['10'], 'Passive priority 1')
        self.assertEqual(notes['11'], 'Passive priority 3\nTake after "First" & verify.')
        self.assertEqual(notes['20'], 'Passive priority 4')
        self.assertEqual(notes['23710'], 'Ascendancy priority 1')
        self.assertNotIn('999', notes)
        self.assertNotIn('12', notes)
        summary = root.findtext('Notes')
        self.assertIn('2. Later', summary)
        self.assertIn('3. Second', summary)
        self.assertNotIn('passive-warrior-class-start31', summary)

    def test_gem_notes_are_scoped_to_skill_and_preserve_text(self):
        root = ET.fromstring(convert(self.variant(), ascendancy_override='Lich')['xml'])
        sunder, warcry = root.findall('./Skills/SkillSet/Skill')
        a, first, shared, unranked = sunder.findall('Gem')
        self.assertEqual(a.get('note'), 'Skill priority 1')
        self.assertEqual(first.get('note'), 'Support priority 1')
        self.assertEqual(shared.get('note'), 'Support priority 2\nUse "this" & that.\nThen upgrade.')
        self.assertIsNone(unranked.get('note'))
        self.assertEqual(warcry.findall('Gem')[1].get('note'), 'Support priority 1')
        self.assertIn('Unscoped', root.findtext('Notes'))

    def test_merged_variants_keep_independent_rankings(self):
        first = self.variant()
        second = copy.deepcopy(first)
        second['passiveTree']['mainTree']['priorityList'].reverse()
        second['skillGems']['priorityGems'].reverse()
        root = ET.fromstring(convert_merged([first, second], ascendancy_override='Lich',
                                            titles=['One', 'Two'], progression_order=False)['xml'])
        specs = root.findall('./Tree/Spec')
        self.assertEqual(specs[0].find("./Notes/Note[@nodeId='10']").text, 'Passive priority 1')
        self.assertEqual(specs[1].find("./Notes/Note[@nodeId='10']").text, 'Passive priority 4')
        skillsets = root.findall('./Skills/SkillSet')
        self.assertTrue(skillsets[0].findall('./Skill/Gem')[2].get('note').startswith('Support priority 2'))
        self.assertTrue(skillsets[1].findall('./Skill/Gem')[2].get('note').startswith('Support priority 1'))

    def test_no_rankings_means_no_native_notes(self):
        v = self.variant()
        for key in ('mainTree', 'ascendancyTree'):
            v['passiveTree'][key].pop('priorityList', None)
        v['skillGems'].pop('priorityGems')
        root = ET.fromstring(convert(v, ascendancy_override='Lich')['xml'])
        self.assertIsNone(root.find('./Tree/Spec/Notes'))
        self.assertTrue(all(g.get('note') is None for g in root.findall('.//Gem')))


if __name__ == '__main__':
    unittest.main()
