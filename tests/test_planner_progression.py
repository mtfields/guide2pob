"""Regression tests for guide route detection and recommendation intervals."""
import json
import shutil
import tempfile
import warnings
from pathlib import Path
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from guide2pob.buildfile import build_node_id_map, parse_pob_xml, _gem_catalog
from guide2pob.pobdata import PoBData
from guide2pob.planner_validation import validate_build_document
from guide2pob.convert import convert_merged
from guide2pob.convert_maxroll import convert_merged as convert_maxroll_merged
from guide2pob.planner_progression import (
    Route, TreeGraph, estimate_level, guide_documents, mobalytics_routes, render_route,
    annotate_refunds, split_weapon_mode_conflicts,
)
from guide2pob.scrape import build_variants, parse_build, variant_labels
from guide2pob.scrape_maxroll import _parse_planner_html


FIXTURES = Path(__file__).parent / 'fixtures'


def captured_graph():
    return json.loads((FIXTURES / 'planner-progression-tree.json').read_text(encoding='utf-8'))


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
                         (['1', '2', '3'], 0))
        self.assertIsNone(graph.ordered_paths('Witch', {'1', '3'}, set(), ['3']))
        self.assertIsNone(graph.ordered_paths('Ranger', {'1', '2', '3'}, set(), ['3']))

    def test_priorities_choose_connected_fork_and_stable_steps(self):
        graph = TreeGraph({'classes': [{'name': 'Witch'}], 'nodes': {
            'root': {'classStartIndex': [0], 'out': ['1']},
            '1': {'out': ['2', '4']},
            '2': {'out': ['3']},
            '3': {},
            '4': {'out': ['5']},
            '5': {},
        }})
        xml = """<PathOfBuilding2><Build className="Witch"/>
<Tree><Spec nodes="1,2,3,4,5"/><Spec nodes="1,2,3"/>
<Spec nodes="1,2,3,4,5"/></Tree></PathOfBuilding2>"""
        # Follow 5 before 3, despite the numerical IDs of their paths.
        route = Route('Campaign', trees=[(1, 0), (10, 1), (20, 2)],
                      priorities={0: ['5', '3'], 1: ['3'], 2: ['5']})
        node_map = {str(i): str(i) for i in range(1, 6)}
        doc = render_route(xml, route, graph=graph, node_id_map=node_map)
        actual = [(p['id'], p['level_interval'], p['additional_text'])
                  for p in doc['passives']]
        self.assertEqual(actual, [
            ('1', [2, 100], '1'),
            ('2', [5, 100], '4'),
            ('3', [6, 100], '5'),
            ('4', [3, 9], '2'),
            ('5', [4, 9], '3'),
            ('4', [20, 100], '6'),
            ('5', [20, 100], '7'),
        ])

    def test_respec_reconnects_retained_nodes_immediately(self):
        graph = TreeGraph({'classes': [{'name': 'Witch'}], 'nodes': {
            'root': {'classStartIndex': [0], 'out': ['1', '2']},
            '1': {'out': ['3']},
            '2': {'out': ['4']},
            '4': {'out': ['3', '5']},
            '3': {},
            '5': {},
        }})
        xml = """<PathOfBuilding2><Build className="Witch"/>
<Tree><Spec nodes="1,3"/><Spec nodes="2,3,4,5"/></Tree></PathOfBuilding2>"""
        route = Route('Respec', trees=[(1, 0), (4, 1)],
                      priorities={0: ['3'], 1: ['5']})
        doc = render_route(xml, route, graph=graph,
                           node_id_map={str(i): str(i) for i in range(1, 6)})
        passives = {p['id']: p for p in doc['passives']}
        self.assertEqual(passives['1']['level_interval'], [2, 3])
        self.assertEqual(passives['3']['level_interval'], [3, 100])
        self.assertEqual(passives['2']['level_interval'], [4, 100])
        self.assertEqual(passives['4']['level_interval'], [4, 100])
        self.assertEqual(passives['5']['level_interval'], [5, 100])

    def test_bare_number_preserves_authored_notes_and_separates_point_pools(self):
        graph = TreeGraph({'classes': [{'name': 'Witch'}], 'nodes': {
            'root': {'classStartIndex': [0], 'out': ['1', 'asc']},
            '1': {'out': ['2', '4']},
            '2': {'out': ['3']},
            '3': {},
            '4': {'out': ['5']},
            '5': {},
            'asc': {'isAscendancyStart': True, 'ascendancyId': 'Witch3', 'out': ['6']},
            '6': {'ascendancyId': 'Witch3', 'out': ['7']},
            '7': {'ascendancyId': 'Witch3'},
        }})
        xml = """<PathOfBuilding2><Build className="Witch"/>
<Tree><Spec nodes="1,2,3,4,5,6,7" ascendancyInternalId="Witch3">
<WeaponSet1 nodes="2,3"/><WeaponSet2 nodes="4,5"/>
<Notes><Note nodeId="3">Passive priority 1
After switching weapons.</Note></Notes>
</Spec></Tree></PathOfBuilding2>"""
        route = Route('Campaign', trees=[(1, 0)], priorities={0: ['1', '3', '5']},
                      group_priorities={0: {'ascendancy': ['7']}})
        doc = render_route(xml, route, graph=graph,
                           node_id_map={str(i): str(i) for i in range(1, 8)})
        notes = {p['id']: p['additional_text'] for p in doc['passives']}
        self.assertEqual(notes, {'1': '1', '2': '1', '3': '2\nAfter switching weapons.',
                                 '4': '1', '5': '2', '6': '1', '7': '2'})

    def test_unavailable_graph_keeps_checkpoint_and_warns(self):
        route = Route('Missing graph', trees=[(1, 0)], priorities={0: ['2']})
        with self.assertWarnsRegex(UserWarning, 'using grouped recommendations'):
            doc = render_route(XML, route, graph=TreeGraph(),
                               node_id_map={'1': 'a', '2': 'b'})
        self.assertEqual(doc['passives'], [
            {'id': 'a', 'level_interval': [1, 100]},
            {'id': 'b', 'level_interval': [1, 100]},
        ])

    def test_captured_havoc_routes_follow_allocation_batches(self):
        html = (FIXTURES / 'maxroll' / 'havoc-lightning-arrow' /
                'planner.html').read_text(encoding='utf-8')
        profile, planner = _parse_planner_html(html)
        xml = convert_maxroll_merged(planner, profile)['xml']
        tree_export = captured_graph()
        node_map = build_node_id_map(tree_export)
        with patch('guide2pob.planner_progression.warnings.warn') as warn:
            docs = guide_documents(xml, ('maxroll', planner, True),
                                   node_id_map=node_map, tree_export=tree_export)
        warn.assert_not_called()
        self.assertEqual([label for label, _ in docs],
                         ['Damage First', 'Movement Speed Early'])
        for label, doc in docs:
            with self.subTest(route=label):
                asc_ids = {node_map[nid] for nid, n in tree_export['nodes'].items()
                           if n.get('ascendancyId')}
                numbered = [p for p in doc['passives'] if p['id'] not in asc_ids]
                self.assertEqual(len(numbered), 86)
                self.assertTrue(all(p['additional_text'].splitlines()[0].isdigit()
                                    for p in doc['passives']))
                asc = [p for p in doc['passives'] if p['id'] in asc_ids]
                self.assertEqual({int(p['additional_text'].splitlines()[0]) for p in asc},
                                 set(range(1, 7)))
                steps = {int(p['additional_text'].splitlines()[0]): p for p in numbered}
                self.assertEqual(set(steps), set(range(1, 87)))
                self.assertEqual([steps[i]['id'] for i in range(1, 4)],
                                 [node_map[n] for n in ('56651', '35234', '6789')])
                self.assertEqual([steps[i]['level_interval'][0] for i in range(1, 4)],
                                 [2, 3, 4])
                self.assertEqual(steps[18]['id'],
                                 node_map['35901' if label == 'Damage First' else '13828'])
                self.assertEqual(steps[18]['level_interval'][0], 15)

    def test_captured_sunder_orders_common_tree_across_respec(self):
        html = (FIXTURES / 'mobalytics' / 'sunder-titan' /
                'guide.html').read_text(encoding='utf-8')
        variants = build_variants(parse_build(html))
        xml = convert_merged(variants, ascendancy_override='Titan',
                             titles=variant_labels(html, variants))['xml']
        tree_export = captured_graph()
        graph = TreeGraph(tree_export)
        node_map = build_node_id_map(tree_export)
        with patch('guide2pob.planner_progression.warnings.warn') as warn:
            docs = guide_documents(xml, ('mobalytics', variants, True),
                                   node_id_map=node_map, tree_export=tree_export)
        warn.assert_not_called()
        self.assertEqual([label for label, _ in docs],
                         ['Campaign 1-30', 'Campaign 31+',
                          'Early Endgame goals', 'Aspirational Gear'])
        campaign = docs[0][1]['passives'] + docs[1][1]['passives']
        numbered = [p for p in campaign
                    if p.get('additional_text', '').split('\n')[0].isdigit()]
        self.assertEqual(len(numbered), len(campaign))
        self.assertTrue(any(p['level_interval'][0] > 31 for p in numbered))
        for mode, count in ((1, 17), (2, 15)):
            weapon = [p for p in campaign if p.get('weapon_set') == mode]
            self.assertEqual({int(p['additional_text'].splitlines()[0]) for p in weapon},
                             set(range(1, count + 1)))
            self.assertTrue(all(p['level_interval'] == [31, 100] for p in weapon))
        # All recommended common passives stay connected at every level,
        # including the respec. Weapon modes and ascendancy are independent.
        ids = {sid: nid for nid, sid in node_map.items()}
        for level in range(1, 101):
            selected = {ids[p['id']] for p in campaign
                        if not p.get('weapon_set') and
                        p['level_interval'][0] <= level <= p['level_interval'][1]
                        and not graph.is_ascendancy(ids[p['id']])
                        and not graph.is_free(ids[p['id']])}
            self.assertTrue(selected.issubset(
                graph._connected(graph.roots('Warrior'), selected)), f'level {level}')
        for _, doc in docs[2:]:
            self.assertFalse(any(p.get('additional_text', '').split('\n')[0].isdigit()
                                 for p in doc['passives']))

    def test_captured_sunder_with_current_game_identity_catalog(self):
        # Exercise provider conversion, real metadata lookup, rank expansion,
        # level windows, and the final schema gate together. The IDs are
        # taken from a pinned PoB2 data export, not invented test IDs.
        html = (FIXTURES / 'mobalytics' / 'sunder-titan' /
                'guide.html').read_text(encoding='utf-8')
        variants = build_variants(parse_build(html))
        tree_export = captured_graph()
        node_map = build_node_id_map(tree_export)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / 'Data'
            data.mkdir()
            shutil.copyfile(FIXTURES / 'planner-gems.lua', data / 'Gems.lua')
            # The GGG fixture already contains the real selected nodes;
            # provide the minimal PoB tree metadata needed by conversion.
            tree = root / 'TreeData' / '1_0'
            tree.mkdir(parents=True)
            nodes = []
            for nid, node in tree_export['nodes'].items():
                fields = []
                if node.get('ascendancyId') == 'Warrior1':
                    fields.append('ascendancyName="Titan"')
                if 'jewel_slot' in node.get('id', ''):
                    fields.append('isJewelSocket=true')
                nodes.append(f'[{nid}]={{{",".join(fields)}}}')
            (tree / 'tree.lua').write_text('nodes={' + ','.join(nodes) + '}',
                                          encoding='utf-8')
            pob = PoBData(str(root))
            xml = convert_merged(variants, pob=pob, ascendancy_override='Titan',
                                 titles=variant_labels(html, variants))['xml']
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter('always')
                documents = guide_documents(xml, ('mobalytics', variants, True),
                                            node_id_map=node_map,
                                            tree_export=tree_export, pob=pob)
            game_ids = set(_gem_catalog(pob)[1])
        self.assertEqual([label for label, _ in documents],
                         ['Campaign 1-30', 'Campaign 31+',
                          'Early Endgame goals', 'Aspirational Gear'])
        for label, doc in documents:
            with self.subTest(route=label):
                validate_build_document(doc, ascendancies={'Warrior1'})
                self.assertTrue(doc['skills'])
                self.assertTrue(doc['inventory_slots'])
                for skill in doc['skills']:
                    self.assertIn(skill['id'], game_ids)
                    for support in skill.get('support_skills', []):
                        self.assertIn(support['id'], game_ids)
                self.assertTrue(all(p['id'] in node_map.values()
                                    for p in doc['passives']))
        campaign = documents[1][1]
        sunder = next(s for s in campaign['skills']
                      if s['id'] == 'Metadata/Items/Gems/SkillGemSunder')
        self.assertEqual(sunder['level_interval'], [31, 100])
        supports = {s['id'] for s in sunder['support_skills']}
        self.assertIn('Metadata/Items/Gems/SupportGemFistOfWarTwo', supports)
        self.assertIn('Metadata/Items/Gems/SupportGemFistOfWar', supports)
        self.assertIn('Metadata/Items/Gems/SupportGemMartialTempoTwo', supports)
        self.assertTrue(any('Mace Strike' in str(w.message) for w in caught))

    def test_captured_sunder_campaign_splits_at_weapon_set_transition(self):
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
                         ['Campaign 1-30', 'Campaign 31+',
                          'Early Endgame goals', 'Aspirational Gear'])
        # The in-game parser rejects display labels such as "Helm".
        # Check the actual Sunder exports, including the separate endgame
        # variants, and ensure the belt row's recommendations do not collide.
        allowed = {'Weapon1', 'Weapon2', 'Offhand1', 'Offhand2',
                   'Helm1', 'BodyArmour1', 'Gloves1', 'Boots1',
                   'Amulet1', 'Belt1', 'Ring1', 'Ring2', 'Flask1'}
        for label, doc in documents:
            with self.subTest(route=label):
                equipment = doc['inventory_slots']
                self.assertTrue({e['inventory_id'] for e in equipment} <= allowed)
                self.assertIn('Helm1', {e['inventory_id'] for e in equipment})
                flask_positions = {e['slot_x'] for e in equipment
                                   if e['inventory_id'] == 'Flask1'}
                self.assertEqual(flask_positions, {0, 1, 2} if label.startswith('Campaign')
                                 else {0, 1, 2, 3, 4})
                for level in range(1, 101):
                    active = [(e['inventory_id'], e['slot_x'], e['slot_y'])
                              for e in equipment
                              if e['level_interval'][0] <= level <= e['level_interval'][1]]
                    self.assertEqual(len(active), len(set(active)), f'level {level}')
        early, late = documents[0][1], documents[1][1]
        self.assertEqual(len(early['passives']), 41)
        self.assertEqual(len(late['passives']), 92)
        for nid in moved:
            with self.subTest(node=nid):
                for doc, mode, window in (
                        (early, 0, [1, 30]),
                        (late, second['weapon_sets'][nid], [31, 100])):
                    entries = [p for p in doc['passives'] if p['id'] == node_map[nid]]
                    self.assertEqual([(p.get('weapon_set', 0), p['level_interval'])
                                      for p in entries], [(mode, window)])
        early_entries = {p['id']: p for p in early['passives']}
        late_entries = {p['id']: p for p in late['passives']}
        refunded = set(first['node_ids']) - set(second['node_ids'])
        self.assertEqual(len(refunded), 8)
        for nid in moved:
            self.assertIn('<red>{Reallocate to Weapon Set 1 at level 31}',
                          early_entries[node_map[nid]]['additional_text'])
            self.assertNotIn('<red>{', late_entries[node_map[nid]].get('additional_text', ''))
        for nid in refunded:
            self.assertIn('<red>{Refund at level 31}',
                          early_entries[node_map[nid]]['additional_text'])
        self.assertEqual(sum('<red>{' in p.get('additional_text', '')
                             for p in early['passives']), 17)
        self.assertNotIn('Respec at level 31', early.get('description', ''))
        self.assertIn('Respec at level 31', late['description'])
        self.assertIn('Reallocate 9 passives to Weapon Set 1:', late['description'])
        self.assertIn('Refund 8 passives:', late['description'])
        for _, alternative in documents[2:]:
            self.assertNotIn('Respec at level', alternative.get('description', ''))
            self.assertFalse(any('<red>{Refund' in p.get('additional_text', '')
                                 for p in alternative['passives']))
        for _, doc in documents:
            validate_build_document(doc)

    def test_refund_hints_cover_tenure_and_split_description(self):
        graph = TreeGraph({'nodes': {
            '1': {'name': 'Singular Purpose'},
            '2': {'name': 'Strength'},
            '3': {'name': 'Strength'},
            '4': {'name': 'Ascendancy notable', 'ascendancyId': 'Warrior1'},
            '5': {'name': 'Permanent'},
            '6': {'name': 'Start', 'classStartIndex': [0]},
            '7': {'name': 'Weapon travel'},
            '8': {'name': 'Returning passive'},
        }})
        route = Route('Campaign', trees=[(1, 0), (10, 1), (20, 2),
                                         (30, 3), (40, 4)])
        doc = {'name': 'Titan - Campaign', 'description': 'Source URL',
               'passives': [
                   {'id': '1', 'level_interval': [2, 9], 'additional_text': '17\nEarly note'},
                   {'id': '1', 'level_interval': [10, 19], 'additional_text': '17\nLater note'},
                   {'id': '1', 'weapon_set': 1, 'level_interval': [20, 39],
                    'additional_text': '5'},
                   {'id': '1', 'weapon_set': 2, 'level_interval': [40, 100],
                    'additional_text': '1'},
                   {'id': '2', 'level_interval': [3, 19], 'additional_text': '2'},
                   {'id': '3', 'level_interval': [4, 19]},
                   {'id': '4', 'level_interval': [10, 19], 'additional_text': '1'},
                   {'id': '5', 'level_interval': [2, 100], 'additional_text': '3'},
                   {'id': '6', 'level_interval': [1, 19]},
                   {'id': '7', 'weapon_set': 2, 'level_interval': [10, 19]},
                   {'id': '8', 'level_interval': [3, 9], 'additional_text': '4'},
                   {'id': '8', 'level_interval': [23, 100], 'additional_text': '22'},
               ]}
        original = json.dumps(doc)
        mapping = {str(i): str(i) for i in range(1, 9)}
        annotated, summaries = annotate_refunds(route, doc, graph=graph,
                                                 node_id_map=mapping)
        self.assertEqual(json.dumps(doc), original)
        notes = {(p['id'], p['level_interval'][0]): p.get('additional_text')
                 for p in annotated['passives']}
        self.assertEqual(notes['1', 2],
                         '17\n<red>{Reallocate to Weapon Set 1 at level 20}\nEarly note')
        self.assertEqual(notes['1', 10],
                         '17\n<red>{Reallocate to Weapon Set 1 at level 20}\nLater note')
        self.assertEqual(notes['1', 20],
                         '5\n<red>{Reallocate to Weapon Set 2 at level 40}')
        self.assertEqual(notes['1', 40], '1')
        self.assertEqual(notes['2', 3], '2\n<red>{Refund at level 20}')
        self.assertEqual(notes['3', 4], '<red>{Refund at level 20}')
        self.assertEqual(notes['4', 10], '1\n<red>{Refund at level 20}')
        self.assertEqual(notes['5', 2], '3')
        self.assertIsNone(notes['6', 1])  # free class start
        self.assertEqual(notes['7', 10], '<red>{Refund at level 20}')
        self.assertEqual(notes['8', 3], '4\n<red>{Refund at level 10}')
        self.assertEqual(notes['8', 23], '22')
        self.assertEqual(set(summaries), {10, 20, 40})
        self.assertIn('Reallocate 1 general passive to Weapon Set 1: Singular Purpose',
                      summaries[20])
        self.assertIn('Refund 2 general passives: Strength (2)', summaries[20])
        self.assertIn('Refund 1 ascendancy passive: Ascendancy notable', summaries[20])
        self.assertIn('Refund 1 Weapon Set 2 passive: Weapon travel', summaries[20])
        self.assertNotIn('Permanent', summaries[20])
        self.assertNotIn('Returning passive', summaries[20])

        segments = split_weapon_mode_conflicts(route, annotated, name='Titan',
                                               respecs=summaries)
        self.assertEqual([label for label, _ in segments],
                         ['Campaign 1-19', 'Campaign 20-39', 'Campaign 40+'])
        for (_, segment), level in zip(segments, (10, 20, 40)):
            self.assertEqual(segment['description'], 'Source URL\n\n' + summaries[level])
            validate_build_document(segment)
        self.assertNotIn('Respec at level 20', segments[0][1]['description'])
        self.assertNotIn('Respec at level 40', segments[1][1]['description'])

    def test_refunds_on_unsplit_route_and_static_alternatives(self):
        graph = TreeGraph({'nodes': {'1': {'name': 'Temporary'},
                                    '2': {'name': 'Permanent'},
                                    '3': {'name': 'New common'}}})
        mapping = {'1': 'a', '2': 'b', '3': 'c'}
        doc = {'name': 'Campaign', 'passives': [
            {'id': 'a', 'level_interval': [2, 11], 'additional_text': '1\nAuthored'},
            {'id': 'b', 'level_interval': [2, 100], 'additional_text': '2'},
            {'id': 'c', 'level_interval': [14, 100]},
        ]}
        route = Route('Campaign', trees=[(1, 0), (12, 1)])
        annotated, respecs = annotate_refunds(route, doc, graph=graph,
                                              node_id_map=mapping)
        [(label, result)] = split_weapon_mode_conflicts(route, annotated, respecs=respecs)
        self.assertEqual(label, 'Campaign')
        self.assertEqual(result['passives'][0]['additional_text'],
                         '1\n<red>{Refund at level 12}\nAuthored')
        self.assertEqual(result['passives'][1:], doc['passives'][1:])
        self.assertEqual(result['description'],
                         'Respec at level 12:\nRefund 1 general passive: Temporary')
        static = Route('Endgame', trees=[(1, 2)])
        self.assertEqual(annotate_refunds(static, doc, graph=graph,
                                          node_id_map=mapping), (doc, {}))

    def test_reallocation_to_general_points_and_staggered_start(self):
        graph = TreeGraph({'nodes': {'1': {'name': 'Moved'}}})
        route = Route('Campaign', trees=[(1, 0), (12, 1)])
        doc = {'name': 'Campaign', 'passives': [
            {'id': 'a', 'weapon_set': 1, 'level_interval': [1, 11]},
            {'id': 'a', 'level_interval': [16, 100]},
        ]}
        annotated, respecs = annotate_refunds(route, doc, graph=graph,
                                              node_id_map={'1': 'a'})
        self.assertEqual(annotated['passives'][0]['additional_text'],
                         '<red>{Reallocate to general passive points at level 12}')
        self.assertEqual(respecs[12], 'Respec at level 12:\n'
                         'Reallocate 1 Weapon Set 1 passive to general passive points: Moved')
        self.assertEqual([label for label, _ in split_weapon_mode_conflicts(
            route, annotated, respecs=respecs)], ['Campaign 1-11', 'Campaign 12+'])

    def test_split_preserves_every_recommendation_including_independent_tracks(self):
        # A node changes from general to set 1 after a refund gap, then
        # changes to set 2. A different node retains the same mode.
        # Choose tree checkpoint boundaries even when an allocation's
        # estimated start is later than its checkpoint.
        route = Route('Campaign', trees=[(1, 0), (10, 1), (20, 2),
                                         (30, 3), (40, 4), (50, 5)])
        doc = {
            'name': 'Titan - Campaign', 'description': 'source', 'ascendancy': 'Warrior1',
            'passives': [
                {'id': 'a', 'level_interval': [2, 9], 'additional_text': '1'},
                {'id': 'b', 'level_interval': [4, 19], 'additional_text': '2'},
                {'id': 'a', 'weapon_set': 1, 'level_interval': [22, 39],
                 'additional_text': '1\nWeapon note'},
                {'id': 'b', 'level_interval': [30, 100], 'additional_text': '3'},
                {'id': 'c', 'weapon_set': 1, 'level_interval': [30, 100]},
                {'id': 'a', 'weapon_set': 2, 'level_interval': [40, 100]},
            ],
            'skills': [
                {'id': 'skill1', 'level_interval': [3, 35], 'support_skills': [
                    {'id': 'early', 'level_interval': [3, 12]},
                    {'id': 'late', 'level_interval': [13, 35]},
                ]},
                {'id': 'skill2', 'level_interval': [36, 100], 'support_skills': [
                    {'id': 'support2', 'level_interval': [36, 100]},
                ]},
            ],
            'inventory_slots': [
                {'inventory_id': 'Weapon1', 'level_interval': [1, 24],
                 'additional_text': 'Early weapon'},
                {'inventory_id': 'Weapon1', 'level_interval': [25, 100],
                 'additional_text': 'Late weapon'},
            ],
        }
        original = json.dumps(doc)
        segments = split_weapon_mode_conflicts(route, doc, name='Titan')
        self.assertEqual([label for label, _ in segments],
                         ['Campaign 1-19', 'Campaign 20-39', 'Campaign 40+'])
        self.assertEqual([d['name'] for _, d in segments],
                         ['Titan - Campaign 1-19', 'Titan - Campaign 20-39',
                          'Titan - Campaign 40+'])
        self.assertEqual(json.dumps(doc), original)

        def active(entries, level):
            out = []
            for entry in entries:
                start, end = entry['level_interval']
                if start <= level <= end:
                    value = {k: v for k, v in entry.items()
                             if k not in ('level_interval', 'support_skills')}
                    if 'support_skills' in entry:
                        value['support_skills'] = active(entry['support_skills'], level)
                    out.append(value)
            return out

        # At every character level, the one applicable file has exactly
        # the same recommendations and notes as the unsplit route.
        for (label, segment), (start, end) in zip(
                segments, [(1, 19), (20, 39), (40, 100)]):
            validate_build_document(segment, ascendancies={'Warrior1'})
            self.assertEqual(segment['description'], 'source')
            for level in range(1, 101):
                for section in ('passives', 'skills', 'inventory_slots'):
                    expected = active(doc.get(section, []), level) if start <= level <= end else []
                    self.assertEqual(active(segment.get(section, []), level), expected,
                                     (label, level, section))

    def test_same_mode_reallocation_and_new_weapon_nodes_do_not_split(self):
        route = Route('Campaign', trees=[(1, 0), (10, 1), (20, 2)])
        doc = {'name': 'Campaign', 'passives': [
            {'id': 'a', 'level_interval': [1, 9]},
            {'id': 'a', 'weapon_set': 0, 'level_interval': [20, 100]},
            {'id': 'b', 'weapon_set': 1, 'level_interval': [10, 100]},
        ]}
        self.assertEqual(split_weapon_mode_conflicts(route, doc), [('Campaign', doc)])
        validate_build_document(doc)

    def test_mode_change_back_to_general_after_gap(self):
        route = Route('Campaign', trees=[(1, 0), (10, 1), (20, 2)])
        doc = {'name': 'Campaign', 'passives': [
            {'id': 'a', 'weapon_set': 2, 'level_interval': [1, 9]},
            {'id': 'a', 'level_interval': [20, 100]},
        ]}
        segments = split_weapon_mode_conflicts(route, doc)
        self.assertEqual([label for label, _ in segments],
                         ['Campaign 1-19', 'Campaign 20+'])
        for _, part in segments:
            validate_build_document(part)

    def test_conflicting_modes_within_one_checkpoint_are_rejected(self):
        route = Route('Campaign', trees=[(1, 0)])
        doc = {'name': 'Campaign', 'passives': [
            {'id': 'a', 'level_interval': [1, 9]},
            {'id': 'a', 'weapon_set': 1, 'level_interval': [10, 100]},
        ]}
        with self.assertRaisesRegex(ValueError, 'conflicting weapon modes within checkpoint'):
            split_weapon_mode_conflicts(route, doc)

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

    def _routes_for_stages(self, stages):
        root = ET.Element('PathOfBuilding2')
        ET.SubElement(root, 'Build', className='Druid', ascendClassName='Oracle')
        tree = ET.SubElement(root, 'Tree')
        skills = ET.SubElement(root, 'Skills')
        items = ET.SubElement(root, 'Items')
        variants = []
        for title, nodes, cls in stages:
            ids = list(map(str, nodes))
            ET.SubElement(tree, 'Spec', title=title, classId=cls,
                          ascendancyInternalId='Druid1' if cls == '5' else 'Ranger1',
                          nodes=','.join(ids))
            ET.SubElement(skills, 'SkillSet')
            ET.SubElement(items, 'ItemSet')
            variants.append({'passiveTree': {'mainTree': {
                'selectedSlugs': ['node-' + n for n in ids]}}})
        xml = ET.tostring(root, encoding='unicode')
        return mobalytics_routes(xml, variants, reorder=False, graph=TreeGraph())

    def test_explicit_frost_wolf_style_campaign_respec_is_one_route(self):
        # Reproduce the reported Act 1 -> Act 2 drop below 70% overlap:
        # 13 of 25 allocations retained, with a larger 36-node target.
        first = list(range(1, 26))
        second = list(range(1, 14)) + list(range(26, 49))
        third = second + list(range(49, 65))
        fourth = third + list(range(65, 80))
        fifth = fourth + list(range(80, 96))
        stages = [(label, nodes, '5') for label, nodes in zip(
            ('Act 1', 'Act 2', 'Act 3', 'Act 4', 'Act 5+',
             'Early Endgame', 'Endgame T15+'),
            (first, second, third, fourth, fifth,
             fifth + list(range(96, 103)), fifth + list(range(96, 110))))]
        routes = self._routes_for_stages(stages)
        self.assertEqual([r.label for r in routes],
                         ['Campaign', 'Early Endgame', 'Endgame T15+'])
        expected = [(1, 0), (12, 1), (22, 2), (33, 3), (40, 4)]
        self.assertEqual(routes[0].trees, expected)
        self.assertEqual(routes[0].skills, expected)
        self.assertEqual(routes[0].items, expected)

    def test_respec_exception_requires_unambiguous_sequential_stages(self):
        first = list(range(1, 26))
        second = list(range(1, 14)) + list(range(26, 49))
        third = second + list(range(49, 65))
        for first_label, second_label, second_cls in (
                ('Early', 'Later', '5'), ('Leveling', 'Act 2', '5'),
                ('Act 1', 'Act 3', '5'), ('Act 1', 'Act 2', '1'),
                ('1-15', '31+', '5')):
            with self.subTest(first=first_label, second=second_label, cls=second_cls):
                routes = self._routes_for_stages([
                    (first_label, first, '5'), (second_label, second, second_cls)])
                self.assertEqual(len(routes), 2)
        routes = self._routes_for_stages([
            ('Act 1', first, '5'), ('Act 2', second, '5'),
            ('Act 2', third, '5')])
        self.assertEqual(len(routes[0].trees), 1)
        self.assertEqual(len(self._routes_for_stages([
            ('Act 1', first, '5'), ('Act 2', first, '5')])), 2)
        self.assertEqual(len(self._routes_for_stages([
            ('1-31', first, '5'), ('31+ Main Skill', second, '5')])), 1)

    def test_later_route_progression_label_is_not_repeated(self):
        routes = self._routes_for_stages([
            ('Act 1', list(range(1, 10)), '5'),
            ('Act 2', list(range(11, 30)), '1'),
            ('Act 3', list(range(11, 40)), '1'),
            ('Act 4', list(range(11, 50)), '1'),
            ('Act 5+', list(range(11, 60)), '1'),
        ])
        self.assertEqual([r.label for r in routes], ['Act 1', 'Act 2 progression'])
        self.assertEqual(len(routes[1].trees), 4)

    def test_unnamed_alternatives_are_not_combined(self):
        variants = [{'passiveTree': {'mainTree': {'selectedSlugs': ['node-' + n
                     for n in ids]}}} for ids in [('1', '2'), ('1', '3'), ('1', '2', '3')]]
        routes = mobalytics_routes(XML, variants, reorder=False, graph=TreeGraph())
        self.assertEqual(len(routes), 3)
        self.assertEqual([r.trees for r in routes], [[(1, 0)], [(1, 1)], [(1, 2)]])
