"""PoB requires weapon-set IDs in Spec.nodes as well as WeaponSet elements."""
import unittest
import xml.etree.ElementTree as ET

from guide2pob.convert import convert, convert_merged, _weapon_set_tree_nodes
from guide2pob.convert_maxroll import convert as convert_maxroll
from tests.fixtures import sample_variant, sample_maxroll_planner


class TestWeaponSetAllocations(unittest.TestCase):
    def test_mobalytics_union_preserves_modes(self):
        variant = sample_variant()
        tree = variant['passiveTree']
        # Common nodes may be repeated in one or both weapon-set trees.
        tree['mainTree']['selectedSlugs'].extend(['node-333', 'node-444'])
        tree['set1Tree'] = {'selectedSlugs': ['node-111', 'node-12345', 'node-333', 'node-111']}
        tree['set2Tree'] = {'selectedSlugs': ['node-222', 'node-333', 'node-444']}
        tree['set3Tree'] = {'selectedSlugs': ['node-555', 'node-333']}
        for meta in (convert(variant, ascendancy_override='Lich'),
                     convert_merged([variant], ascendancy_override='Lich')):
            spec = ET.fromstring(meta['xml']).find('./Tree/Spec')
            nodes = spec.get('nodes').split(',')
            self.assertEqual(set(nodes), {'12345', '23710', '33141',
                                          '111', '222', '333', '444', '555'})
            self.assertEqual(len(nodes), len(set(nodes)))
            self.assertEqual(spec.find('WeaponSet1').get('nodes'), '111')
            self.assertEqual(spec.find('WeaponSet2').get('nodes'), '222')
            self.assertEqual(spec.find('WeaponSet3').get('nodes'), '555')

    def test_final_campaign_overlap_counts(self):
        # Model the uploaded guide's final variant using synthetic node IDs:
        # 99 normal, 8 ascendancy, 30 raw set1, 29 raw set2, including
        # respectively 6 and 5 main-tree nodes and 3 shared overlaps.
        common = [f'node-{i}' for i in range(1, 100)]
        ascendancy = [f'node-{i}' for i in range(100, 108)]
        weapon1 = [f'node-{i}' for i in range(108, 132)]
        weapon2 = [f'node-{i}' for i in range(132, 156)]
        variant = sample_variant()
        variant['passiveTree'] = {
            'mainTree': {'selectedSlugs': common},
            'ascendancyTree': {'selectedSlugs': ascendancy},
            'set1Tree': {'selectedSlugs': weapon1 + common[:6]},
            'set2Tree': {'selectedSlugs': weapon2 + common[3:8]},
            'set3Tree': {'selectedSlugs': None},
        }
        spec = ET.fromstring(convert(variant, ascendancy_override='Lich')['xml']).find('./Tree/Spec')
        self.assertEqual(len(spec.get('nodes').split(',')), 155)
        self.assertEqual(spec.find('WeaponSet1').get('nodes').split(','),
                         [slug[5:] for slug in weapon1])
        self.assertEqual(spec.find('WeaponSet2').get('nodes').split(','),
                         [slug[5:] for slug in weapon2])
        self.assertIsNone(spec.find('WeaponSet3'))

    def test_ambiguous_overlap_is_not_silently_assigned_to_last_set(self):
        variant = {'passiveTree': {
            'mainTree': {'selectedSlugs': ['node-1']},
            'set1Tree': {'selectedSlugs': ['node-2']},
            'set2Tree': {'selectedSlugs': ['node-2']},
        }}
        with self.assertRaisesRegex(ValueError, 'multiple weapon sets'):
            _weapon_set_tree_nodes(variant)

    def test_maxroll_second_set_node_is_allocated(self):
        meta = convert_maxroll(sample_maxroll_planner(), {}, variant_idx=1)
        spec = ET.fromstring(meta['xml']).find('./Tree/Spec')
        self.assertIn('600', spec.get('nodes').split(','))
        self.assertEqual(spec.find('WeaponSet2').get('nodes'), '600')


if __name__ == '__main__':
    unittest.main()
