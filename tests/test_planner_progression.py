"""Regression tests for guide route detection and recommendation intervals."""
from pathlib import Path
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from guide2pob.buildfile import parse_pob_xml
from guide2pob.convert import convert_merged
from guide2pob.planner_progression import (
    Route, TreeGraph, estimate_level, guide_documents, mobalytics_routes, render_route,
)
from guide2pob.scrape import build_variants, parse_build, variant_labels


XML = """<PathOfBuilding2>
<Build className="Witch" ascendClassName="Lich" level="90"/>
<Tree>
<Spec title="First" classId="6" ascendancyInternalId="Witch3" nodes="1,2"/>
<Spec title="Second" classId="6" ascendancyInternalId="Witch3" nodes="1,3"/>
<Spec title="Third" classId="6" ascendancyInternalId="Witch3" nodes="1,2,3"/>
</Tree>
<Skills>
<SkillSet><Skill><Gem nameSpec="Main"/><Gem nameSpec="Old"/></Skill></SkillSet>
<SkillSet><Skill><Gem nameSpec="Main"/><Gem nameSpec="New"/></Skill></SkillSet>
<SkillSet><Skill><Gem nameSpec="Other"/></Skill></SkillSet>
</Skills>
<Items>
<Item id="1">Rarity: RARE
Old wand
Old Base</Item>
<Item id="2">Rarity: RARE
New wand
New Base</Item>
<ItemSet><Slot name="Weapon 1" itemId="1"/></ItemSet>
<ItemSet><Slot name="Weapon 1" itemId="2"/></ItemSet>
<ItemSet/>
</Items>
</PathOfBuilding2>"""


class TestProgressivePlanner(unittest.TestCase):
    def test_exact_selection_omits_other_tracks(self):
        parsed = parse_pob_xml(XML, selection=(1, None, None))
        self.assertEqual(parsed['node_ids'], ['1', '3'])
        self.assertEqual(parsed['skill_groups'], [])
        self.assertEqual(parsed['slot_map'], {})
        with self.assertRaises(ValueError):
            parse_pob_xml(XML, selection=(3, None, None))

    def test_explicit_selection_omits_legacy_root_skills(self):
        xml = '<PathOfBuilding2><Skills><Skill><Gem nameSpec="Main"/></Skill></Skills></PathOfBuilding2>'
        self.assertEqual(parse_pob_xml(xml, selection=(None, None, None))['skill_groups'], [])
        self.assertTrue(parse_pob_xml(xml)['skill_groups'])

    def test_level_estimate_counts_quest_rewards(self):
        self.assertEqual(estimate_level(0), 1)
        self.assertEqual(estimate_level(11), 12)
        self.assertEqual(estimate_level(15), 12)
        self.assertEqual(estimate_level(88), 65)
        self.assertEqual(estimate_level(123), 100)

    def test_refund_reallocation_and_replacements(self):
        route = Route('Campaign', trees=[(1, 0), (10, 1), (20, 2)],
                      skills=[(1, 0), (10, 1), (20, 2)],
                      items=[(1, 0), (10, 1), (20, 2)])
        meta = {s.lower(): {'id': s, 'tier': 1} for s in ('Main', 'Old', 'New', 'Other')}
        with patch('guide2pob.buildfile._gem_name_to_meta', return_value=meta):
            doc = render_route(XML, route, graph=TreeGraph(),
                               node_id_map={'1': 'a', '2': 'b', '3': 'c'})
        passives = doc['passives']
        self.assertEqual([p['level_interval'] for p in passives if p['id'] == 'a'], [[1, 100]])
        self.assertEqual([p['level_interval'] for p in passives if p['id'] == 'b'],
                         [[1, 9], [20, 100]])
        self.assertEqual([p['level_interval'] for p in passives if p['id'] == 'c'], [[10, 100]])
        main, other = doc['skills']
        self.assertEqual(main['level_interval'], [1, 19])
        self.assertEqual(other['level_interval'], [20, 100])
        self.assertEqual(main['support_skills'], [
            {'id': 'Old', 'level_interval': [1, 9]},
            {'id': 'New', 'level_interval': [10, 19]},
        ])
        self.assertEqual([(s['additional_text'], s['level_interval'])
                          for s in doc['inventory_slots']],
                         [('Old Base', [1, 9]), ('New Base', [10, 19])])

    def test_gems_unavailable_in_stage_are_omitted(self):
        route = Route('Campaign', skills=[(1, 0), (5, 2)])
        meta = {'main': {'id': 'main', 'tier': 5},
                'other': {'id': 'other', 'tier': 1}}
        with patch('guide2pob.buildfile._gem_name_to_meta', return_value=meta):
            doc = render_route(XML, route, graph=TreeGraph())
        self.assertEqual(doc['skills'], [{'id': 'other', 'level_interval': [5, 100]}])

    def test_priority_path_uses_only_selected_nodes(self):
        graph = TreeGraph({'classes': [{'name': 'Witch'}], 'nodes': {
            'root': {'classStartIndex': [0], 'out': ['10', '99']},
            '10': {'skill': 1, 'out': ['20']},
            '20': {'skill': 2, 'out': ['30']},
            '30': {'skill': 3},
            '99': {'skill': 99, 'out': ['30']},
        }})
        self.assertEqual(graph.ordered_paths('Witch', {'1', '2', '3'}, set(), ['3']),
                         ['1', '2', '3'])
        self.assertIsNone(graph.ordered_paths('Witch', {'1', '3'}, set(), ['3']))
        self.assertIsNone(graph.ordered_paths('Ranger', {'1', '2', '3'}, set(), ['3']))

    def test_captured_sunder_campaign_combines_weapon_set_transition(self):
        # The actual captured guide transitions from a common tree to two
        # weapon-specific branches at level 31. Main-only overlap is 24/37,
        # while including weapon modes retains 33/37 allocated passives.
        fixture = (Path(__file__).parent / 'fixtures' / 'mobalytics' /
                   'sunder-titan' / 'guide.html')
        html = fixture.read_text(encoding='utf-8')
        variants = build_variants(parse_build(html))
        labels = variant_labels(html, variants)
        xml = convert_merged(variants, ascendancy_override='Titan',
                             titles=labels)['xml']
        routes = mobalytics_routes(xml, variants, reorder=True, graph=TreeGraph())
        self.assertEqual([r.label for r in routes],
                         ['Campaign', 'Early Endgame goals', 'Aspirational Gear'])
        campaign = routes[0]
        expected = [(1, 0), (31, 1)]
        self.assertEqual(campaign.trees, expected)
        self.assertEqual(campaign.skills, expected)
        self.assertEqual(campaign.items, expected)
        self.assertEqual(routes[1].trees, [(1, 2)])
        self.assertEqual(routes[2].trees, [(1, 3)])

        # Render actual captured passive snapshots and verify the level
        # windows retain each node's original weapon allocation mode.
        first = parse_pob_xml(xml, selection=(0, None, None))
        second = parse_pob_xml(xml, selection=(1, None, None))
        moved = set(first['node_ids']) & set(second['weapon_sets'])
        self.assertEqual(len(moved), 9)
        all_nodes = {nid for spec in ET.fromstring(xml).findall('./Tree/Spec')
                     for nid in spec.get('nodes', '').split(',') if nid}
        node_map = {nid: 'fixture-node-' + nid for nid in all_nodes}
        documents = guide_documents(
            xml, ('mobalytics', variants, True), node_id_map=node_map)
        self.assertEqual([label for label, _ in documents],
                         ['Campaign', 'Early Endgame goals', 'Aspirational Gear'])
        passives = documents[0][1]['passives']
        for nid in moved:
            with self.subTest(node=nid):
                entries = [p for p in passives if p['id'] == node_map[nid]]
                self.assertEqual([(p.get('weapon_set', 0), p['level_interval'])
                                  for p in entries],
                                 [(0, [1, 30]),
                                  (second['weapon_sets'][nid], [31, 100])])

    def test_weapon_set_overlap_does_not_bypass_growth_or_class_checks(self):
        # All four stages share all earlier node identities, but only the
        # first two constitute progression: the third has no budget growth
        # and the fourth changes class.
        root = ET.Element('PathOfBuilding2')
        ET.SubElement(root, 'Build', className='Witch', ascendClassName='Lich')
        tree = ET.SubElement(root, 'Tree')
        skills = ET.SubElement(root, 'Skills')
        items = ET.SubElement(root, 'Items')
        variants = []
        for title, common, weapon, cls, asc in [
                ('1-10', [1, 2, 3, 4], [], '6', 'Witch3'),
                ('11-20', [1, 2, 5, 6], [3, 4], '6', 'Witch3'),
                ('21-30', [1, 2, 5, 6], [3, 4], '6', 'Witch3'),
                ('31+', [1, 2, 5, 6, 7, 8], [3, 4], '3', 'Warrior1')]:
            spec = ET.SubElement(tree, 'Spec', title=title, classId=cls,
                                 ascendancyInternalId=asc,
                                 nodes=','.join(map(str, common + weapon)))
            if weapon:
                ET.SubElement(spec, 'WeaponSet3', nodes=','.join(map(str, weapon)))
            ET.SubElement(skills, 'SkillSet')
            ET.SubElement(items, 'ItemSet')
            variants.append({'passiveTree': {
                'mainTree': {'selectedSlugs': [f'node-{n}' for n in common]},
                'set3Tree': {'selectedSlugs': [f'node-{n}' for n in weapon]},
            }})
        routes = mobalytics_routes(ET.tostring(root, encoding='unicode'),
                                   variants, reorder=False, graph=TreeGraph())
        self.assertEqual([r.trees for r in routes],
                         [[(1, 0), (11, 1)], [(1, 2)], [(1, 3)]])

    def test_unnamed_alternatives_are_not_combined(self):
        variants = [{'passiveTree': {'mainTree': {'selectedSlugs': ['node-' + n
                     for n in ids]}}} for ids in [('1', '2'), ('1', '3'), ('1', '2', '3')]]
        routes = mobalytics_routes(XML, variants, reorder=False, graph=TreeGraph())
        self.assertEqual(len(routes), 3)
        self.assertEqual([r.trees for r in routes], [[(1, 0)], [(1, 1)], [(1, 2)]])
