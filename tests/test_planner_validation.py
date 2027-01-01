"""Contract tests grounded in GGG's documented Build Planner v1 format."""
import unittest

from guide2pob.planner_validation import validate_build_document, safe_hint, tree_ascendancy_ids
from guide2pob.buildfile import build_dotbuild, parse_pob_xml


class TestPlannerValidation(unittest.TestCase):
    def test_documented_fields_and_disjoint_same_mode_allocations(self):
        doc = {
            'name': 'Titan Warrior', 'ascendancy': 'Warrior1',
            'passives': [
                'melee17',
                {'id': 'two_handed8', 'level_interval': [1, 30]},
                {'id': 'two_handed8', 'weapon_set': 0, 'level_interval': [41, 100]},
            ],
            'skills': [{
                'id': 'Metadata/Items/Gems/SkillGemEarthquake',
                'level_interval': [1, 100],
                'support_skills': [
                    'Metadata/Items/Gems/SupportGemFastForward',
                    {'id': 'Metadata/Items/Gems/SupportGemAftershock',
                     'level_interval': [12, 100]},
                ],
            }],
            'inventory_slots': [
                {'inventory_id': 'Helm1', 'additional_text': '<red>{Armour}'},
                {'inventory_id': 'Flask1', 'slot_x': 0},
                {'inventory_id': 'Flask1', 'slot_x': 1},
                {'inventory_id': 'Flask1', 'slot_x': 2},
            ],
        }
        validate_build_document(doc, ascendancies={'Warrior1'})

    def test_rejects_disjoint_mode_changes_in_either_order(self):
        for old, new in ((0, 1), (1, 0), (1, 2)):
            entries = [
                {'id': 'two_handed8', 'weapon_set': old, 'level_interval': [1, 30]},
                {'id': 'two_handed8', 'weapon_set': new, 'level_interval': [41, 100]},
            ]
            for order in (entries, list(reversed(entries))):
                with self.subTest(old=old, new=new, order=order):
                    with self.assertRaisesRegex(ValueError, 'conflicting allocation modes'):
                        validate_build_document({'name': 'Bad', 'passives': order})

    def test_invalid_ids_and_coordinates(self):
        for inventory, x, y in (
                ('Helm', 0, 0), ('BodyArmour', 0, 0), ('Ring', 0, 0),
                ('Flask2', 0, 0), ('Charm1', 0, 0), ('Flask1', 8, 0),
                ('Helm1', 1, 0), ('Ring1', 0, 1), ('Flask1', True, 0)):
            with self.subTest(inventory=inventory, x=x, y=y):
                with self.assertRaisesRegex(ValueError, 'inventory'):
                    validate_build_document({'name': 'Bad', 'inventory_slots': [
                        {'inventory_id': inventory, 'slot_x': x, 'slot_y': y}]})

    def test_invalid_intervals_modes_and_overlap(self):
        for mode in (3, -1, True, '1'):
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, 'weapon_set'):
                validate_build_document({'name': 'Bad', 'passives': [
                    {'id': 'melee17', 'weapon_set': mode}]})
        for interval in ([12, 11], [0, 101], [1, True], [1], '1-20'):
            with self.subTest(interval=interval), self.assertRaisesRegex(ValueError, 'interval'):
                validate_build_document({'name': 'Bad', 'passives': [
                    {'id': 'melee17', 'level_interval': interval}]})
        with self.assertRaisesRegex(ValueError, 'overlapping'):
            validate_build_document({'name': 'Bad', 'passives': [
                {'id': 'melee17', 'level_interval': [1, 31]},
                {'id': 'melee17', 'weapon_set': 1, 'level_interval': [31, 100]}]})
        with self.assertRaisesRegex(ValueError, 'overlapping'):
            validate_build_document({'name': 'Bad', 'inventory_slots': [
                {'inventory_id': 'Flask1'}, {'inventory_id': 'Flask1', 'slot_x': 0}]})
        with self.assertRaisesRegex(ValueError, 'outside parent'):
            validate_build_document({'name': 'Bad', 'skills': [
                {'id': 'a', 'level_interval': [10, 20],
                 'support_skills': [{'id': 'b', 'level_interval': [1, 20]}]}]})

    def test_markup_and_selected_ascendancy(self):
        self.assertEqual(safe_hint('<m>{<red>{Strength}}'), '<m>{<red>{Strength}}')
        self.assertEqual(safe_hint('Use {crafted} modifier'), 'Use (crafted) modifier')
        self.assertEqual(safe_hint('<red>{broken'), '<red>(broken')
        xml = ('<PathOfBuilding2><Build className="Witch" ascendClassName="Lich"/>'
               '<Tree><Spec classId="3" ascendancyInternalId="Warrior1" nodes="1"/>'
               '<Spec classId="6" ascendancyInternalId="" nodes="1"/>'
               '</Tree></PathOfBuilding2>')
        doc = build_dotbuild(parse_pob_xml(xml, selection=(0, None, None)),
                             node_id_map={'1': 'melee17'})
        self.assertEqual(doc['ascendancy'], 'Warrior1')
        validate_build_document(doc, ascendancies={'Warrior1'})
        with self.assertRaisesRegex(ValueError, 'absent from GGG'):
            validate_build_document(doc, ascendancies={'Witch3'})
        base = build_dotbuild(parse_pob_xml(xml, selection=(1, None, None)),
                              node_id_map={'1': 'melee17'})
        self.assertNotIn('ascendancy', base)

    def test_alternate_ascendancies_are_valid_without_distinct_node_ids(self):
        # Matches the current GGG class definitions: Witch3b is a named
        # alternate ascendancy, while Ranger2 has no active class name.
        export = {'classes': [{'name': 'Witch', 'ascendancies': [
            {'id': 'Witch3', 'name': 'Lich'},
            {'id': 'Witch3b', 'name': 'Abyssal Lich'}]},
            {'name': 'Ranger', 'ascendancies': [
                {'id': 'Ranger2', 'name': None}]}],
            'nodes': {'1': {'ascendancyId': 'Witch3'}}}
        ids = tree_ascendancy_ids(export)
        self.assertEqual(ids, {'Witch3', 'Witch3b'})
        validate_build_document({'name': 'Alternate', 'ascendancy': 'Witch3b'},
                                ascendancies=ids)
        with self.assertRaisesRegex(ValueError, 'absent from GGG'):
            validate_build_document({'name': 'Inactive', 'ascendancy': 'Ranger2'},
                                    ascendancies=ids)

    def test_internal_class_index_precedes_ui_class_index(self):
        xml = ('<PathOfBuilding2><Build className="Warrior"/>'
               '<Tree><Spec classId="3" classInternalId="11" '
               'ascendancyInternalId="Druid1"/></Tree></PathOfBuilding2>')
        parsed = parse_pob_xml(xml)
        self.assertEqual(parsed['class_name'], 'Druid')
        self.assertEqual(build_dotbuild(parsed)['ascendancy'], 'Druid1')

    def test_missing_passive_warning(self):
        xml = ('<PathOfBuilding2><Build className="Warrior"/>'
               '<Tree><Spec nodes="1,2"/></Tree></PathOfBuilding2>')
        with self.assertWarnsRegex(UserWarning, 'absent from cached GGG tree: 2'):
            doc = build_dotbuild(parse_pob_xml(xml), node_id_map={'1': 'melee17'})
        self.assertEqual(doc['passives'], [{'id': 'melee17'}])
