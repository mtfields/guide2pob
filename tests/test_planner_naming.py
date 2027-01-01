"""Guide names derive from actual authored skills, not arbitrary abbreviations."""
import json
from pathlib import Path
import unittest
import xml.etree.ElementTree as ET

from guide2pob.planner_naming import guide_prefix, planner_name


def xml_for(stages, asc='Deadeye', cls='Ranger'):
    root = ET.Element('PathOfBuilding2')
    ET.SubElement(root, 'Build', className=cls, ascendClassName=asc)
    skills = ET.SubElement(root, 'Skills')
    for groups in stages:
        skillset = ET.SubElement(skills, 'SkillSet')
        for name, count in groups:
            skill = ET.SubElement(skillset, 'Skill')
            ET.SubElement(skill, 'Gem', nameSpec=name)
            for n in range(count):
                ET.SubElement(skill, 'Gem', nameSpec=f'Support {n}')
    return ET.tostring(root, encoding='unicode')


class TestPlannerNaming(unittest.TestCase):
    def test_havoc_title_disambiguates_equally_supported_skills(self):
        xml = xml_for([
            [('Lightning Arrow', 2), ('Lightning Rod', 2), ('Herald of Thunder', 2)],
            [('Lightning Rod', 3), ('Lightning Arrow', 3), ('Herald of Thunder', 3)],
        ])
        prefix = guide_prefix(xml, 'Havoc Lightning Arrow Deadeye Leveling Build Guide')
        self.assertEqual(prefix, 'Lightning Arrow Deadeye')
        self.assertEqual(planner_name(prefix, 'Damage First'),
                         'Lightning Arrow Deadeye - Damage First')
        self.assertEqual(planner_name(prefix, 'Movement Speed Early'),
                         'Lightning Arrow Deadeye - Movement Speed Early')

    def test_title_target_can_appear_only_in_later_stages(self):
        xml = xml_for([[('Lightning Arrow', 2), ('Lightning Rod', 2)],
                       [('Snipe', 4), ('Ice Shot', 4)]])
        self.assertEqual(guide_prefix(xml, '[1.0] Ice Shot Deadeye Leveling Guide by Fubgun'),
                         'Ice Shot Deadeye')

    def test_consistent_supported_skill_when_title_is_generic(self):
        xml = xml_for([[('Herald of Ash', 1), ('Sunder', 2)],
                       [('Sunder', 4), ('Herald of Ash', 2)]],
                      asc='Titan', cls='Warrior')
        self.assertEqual(guide_prefix(xml, 'Campaign guide'), 'Sunder Titan')

    def test_ambiguous_main_skill_falls_back_to_clean_title(self):
        xml = xml_for([[('Shred', 2), ('Pounce', 2)],
                       [('Pounce', 3), ('Shred', 3)]], asc='Shaman', cls='Druid')
        self.assertEqual(guide_prefix(xml, '[1.0] Frost Wolf Shaman Leveling and Endgame Guide'),
                         'Frost Wolf Shaman')
        self.assertEqual(guide_prefix(xml, 'Shred and Pounce Shaman Guide'),
                         'Shred and Pounce Shaman')

    def test_authored_archetype_precedes_consistently_supported_skill(self):
        xml = xml_for([[('Lunar Assault', 2), ('Pounce', 1), ('Arctic Howl', 1)],
                       [('Lunar Assault', 4), ('Shred', 3), ('Pounce', 2)]],
                      asc='Oracle', cls='Druid')
        for title in ('1.0 Frost Wolf Leveling and Endgame Build',
                      '[1.0] Frost Wolf Oracle Leveling Guide by Medieval Marty'):
            with self.subTest(title=title):
                prefix = guide_prefix(xml, title, ascendancy_id='Druid1')
                self.assertEqual(prefix, 'Frost Wolf Oracle')
                self.assertEqual(planner_name(prefix, 'Campaign'),
                                 'Frost Wolf Oracle - Campaign')
        self.assertEqual(guide_prefix(xml, 'Druid Oracle Campaign Guide'),
                         'Lunar Assault Oracle')

    def test_no_gems_and_base_class_fallback(self):
        xml = xml_for([], asc='None', cls='Ranger')
        self.assertEqual(guide_prefix(xml, 'Bow Leveling Guide'), 'Bow Ranger')
        self.assertEqual(guide_prefix(xml, 'Bow Ranger Guide'), 'Bow Ranger')

    def test_route_ascendancy_takes_precedence_over_merged_header(self):
        xml = xml_for([[('Lightning Arrow', 2)]])
        self.assertEqual(guide_prefix(xml, 'Lightning Arrow Guide', ascendancy_id='Ranger3'),
                         'Lightning Arrow Pathfinder')

    def test_disabled_active_or_support_is_not_evidence(self):
        xml = ('<PathOfBuilding2><Build className="Ranger" ascendClassName="Deadeye"/>'
               '<Skills><SkillSet><Skill enabled="false"><Gem nameSpec="Ice Shot"/>'
               '</Skill><Skill><Gem nameSpec="Lightning Arrow"/>'
               '<Gem nameSpec="Ice Shot" enabled="false"/></Skill></SkillSet>'
               '</Skills></PathOfBuilding2>')
        self.assertEqual(guide_prefix(xml, 'Lightning Arrow Guide'), 'Lightning Arrow Deadeye')

    def test_generic_or_already_qualified_label_not_duplicated(self):
        self.assertEqual(planner_name('Sunder Titan', 'Build'), 'Sunder Titan')
        self.assertEqual(planner_name('Sunder Titan', 'Sunder Titan - Campaign'),
                         'Sunder Titan - Campaign')

    def test_real_captured_guide_skills_identify_build(self):
        # Use reviewed semantic XML snapshots from the real captured guides;
        # no mutable external catalog or network calls are needed.
        root = Path(__file__).parent / 'fixtures'
        cases = [
            ('maxroll/havoc-lightning-arrow', 'Havoc Lightning Arrow Deadeye Leveling Build Guide',
             'Lightning Arrow Deadeye'),
            ('mobalytics/ice-shot-deadeye', '[1.0] Ice Shot Deadeye Leveling Guide by Fubgun',
             'Ice Shot Deadeye'),
            ('mobalytics/sunder-titan', '[1.0] Sunder Titan Starter', 'Sunder Titan'),
        ]
        for case, title, expected in cases:
            with self.subTest(case=case):
                data = json.loads((root / case / 'expected.json').read_text(encoding='utf-8'))
                stages = [[(group['gems'][0]['nameSpec'], len(group['gems']) - 1)
                           for group in skillset['groups'] if group['gems']]
                          for skillset in data['skill_sets']]
                xml = xml_for(stages, asc=data['ascendancy'], cls=data['class'])
                self.assertEqual(guide_prefix(xml, title), expected)


if __name__ == '__main__':
    unittest.main()
