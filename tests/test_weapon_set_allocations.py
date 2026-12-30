"""PoB requires weapon-set IDs in Spec.nodes as well as WeaponSet elements."""
import unittest
import xml.etree.ElementTree as ET

from guide2pob.convert import convert, convert_merged
from guide2pob.convert_maxroll import convert as convert_maxroll
from tests.fixtures import sample_variant, sample_maxroll_planner


class TestWeaponSetAllocations(unittest.TestCase):
    def test_mobalytics_union_preserves_modes(self):
        variant = sample_variant()
        tree = variant['passiveTree']
        tree['set1Tree'] = {'selectedSlugs': ['node-111']}
        tree['set2Tree'] = {'selectedSlugs': ['node-222']}
        # Some sources include a set-specific node in the main list too.
        tree['mainTree']['selectedSlugs'].append('node-111')
        for meta in (convert(variant, ascendancy_override='Lich'),
                     convert_merged([variant], ascendancy_override='Lich')):
            spec = ET.fromstring(meta['xml']).find('./Tree/Spec')
            nodes = spec.get('nodes').split(',')
            self.assertEqual(set(nodes), {'12345', '23710', '33141', '111', '222'})
            self.assertEqual(len(nodes), len(set(nodes)))
            self.assertEqual(spec.find('WeaponSet1').get('nodes'), '111')
            self.assertEqual(spec.find('WeaponSet2').get('nodes'), '222')

    def test_maxroll_second_set_node_is_allocated(self):
        meta = convert_maxroll(sample_maxroll_planner(), {}, variant_idx=1)
        spec = ET.fromstring(meta['xml']).find('./Tree/Spec')
        self.assertIn('600', spec.get('nodes').split(','))
        self.assertEqual(spec.find('WeaponSet2').get('nodes'), '600')


if __name__ == '__main__':
    unittest.main()
