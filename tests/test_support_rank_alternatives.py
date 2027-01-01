"""Rank expansion for in-game recommendations, never for PoB skill sets."""
from pathlib import Path
import tempfile
import unittest

from guide2pob.buildfile import build_dotbuild, parse_pob_xml, parse_pob_progression
from guide2pob.pobdata import PoBData
from guide2pob.planner_progression import Route, TreeGraph, render_route
from guide2pob.convert import _skillset_xml
from guide2pob.convert_maxroll import _skillset_xml_maxroll

PREFIX = 'Metadata/Items/Gems/'
# The catalogue's authoritative gameIds deliberately do not follow display
# names or the internal keys, and Chain III needs an uncut tier 5 support.
RECORDS = [
    ('Lightning Arrow', 'SkillGemLightningArrow', 'Attack', 1),
    ('Late Skill', 'SkillGemLate', 'Spell', 5),
    ('Elemental Armament I', 'SupportGemPrimalArmament', 'Support', 1),
    ('Elemental Armament II', 'SupportGemPrimalArmamentTwo', 'Support', 2),
    ('Chain I', 'SupportGemChain', 'Support', 1),
    ('Chain II', 'SupportGemChainTwo', 'Support', 2),
    ('Chain III', 'SupportGemChainThree', 'Support', 5),
    ('Chain IV', 'SupportGemChainFour', 'Support', 5),
    ('Unique Support', 'SupportGemUnique', 'Support', 5),
    ('Sparse I', 'SupportGemSparse', 'Support', 1),
    ('Sparse III', 'SupportGemSparseThree', 'Support', 5),
    ('Other I', 'SkillGemOtherOne', 'Spell', 1),
    ('Other II', 'SupportGemOtherTwo', 'Support', 2),
    ('Ambiguous I', 'SupportGemAmbiguousA', 'Support', 1),
    ('Ambiguous I', 'SupportGemAmbiguousB', 'Support', 1),
    ('Ambiguous II', 'SupportGemAmbiguousTwo', 'Support', 2),
]


def xml_for(sets):
    return ('<PathOfBuilding2><Build className="Ranger" ascendClassName="Deadeye"/>'
            '<Skills>' + ''.join(sets) + '</Skills></PathOfBuilding2>')


def group(*gems):
    return '<Skill>' + ''.join(
        '<Gem nameSpec="%s"%s/>' % (name, ' note="%s"' % note if note else '')
        for name, note in gems) + '</Skill>'


def skillset(title, *groups):
    return '<SkillSet title="%s">%s</SkillSet>' % (title, ''.join(groups))


def support_map(doc, index=0):
    return {s['id'].removeprefix(PREFIX): s
            for s in doc['skills'][index].get('support_skills', [])}


class TestSupportRankAlternatives(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / 'Data').mkdir()
        entries = []
        for i, (name, game_id, category, tier) in enumerate(RECORDS):
            entries.append(
                '["%sSkillGemInternal%d"] = {\n'
                '\tname = "%s",\n\tgameId = "%s%s",\n'
                '\tgemType = "%s",\n\tTier = %d,\n\t},\n'
                % (PREFIX, i, name, PREFIX, game_id, category, tier))
        (root / 'Data' / 'Gems.lua').write_text(
            'return {\n' + ''.join(entries) + '}\n', encoding='utf-8')
        self.pob = PoBData(str(root))

    def export(self, *supports, parent='Lightning Arrow'):
        xml = xml_for([skillset('Act 1', group((parent, ''), *supports))])
        return build_dotbuild(parse_pob_xml(xml), pob=self.pob)

    def test_recommended_rank_includes_all_confirmed_lower_ranks_only(self):
        doc = self.export(('Elemental Armament II', 'Author note'),
                          ('Chain III', ''), ('Unique Support', ''))
        supports = support_map(doc)
        self.assertEqual(set(supports), {
            'SupportGemPrimalArmament', 'SupportGemPrimalArmamentTwo',
            'SupportGemChain', 'SupportGemChainTwo', 'SupportGemChainThree',
            'SupportGemUnique'})
        for s in supports.values():
            self.assertEqual(s['level_interval'], [1, 100])
        self.assertEqual(supports['SupportGemPrimalArmamentTwo']['additional_text'],
                         'Author note')
        self.assertEqual(supports['SupportGemPrimalArmament']['additional_text'],
                         'Lower-rank alternative.')
        self.assertNotIn('additional_text', supports['SupportGemUnique'])

    def test_first_rank_does_not_introduce_upgrades(self):
        self.assertEqual(set(support_map(self.export(('Chain I', '')))),
                         {'SupportGemChain'})

    def test_no_fabricated_or_ambiguous_lower_rank(self):
        supports = support_map(self.export(('Sparse III', ''), ('Other II', ''),
                                           ('Ambiguous II', '')))
        self.assertEqual(set(supports), {'SupportGemSparse', 'SupportGemSparseThree',
                                        'SupportGemOtherTwo', 'SupportGemAmbiguousTwo'})

    def test_explicit_lower_rank_wins_over_inferred_duplicate(self):
        doc = self.export(('Chain III', 'Highest'), ('Chain I', 'Keep early note'))
        supports = doc['skills'][0]['support_skills']
        self.assertEqual(len(supports), 3)
        self.assertEqual(support_map(doc)['SupportGemChain']['additional_text'],
                         'Keep early note')

    def test_parent_active_gem_requirements_still_apply(self):
        doc = self.export(('Chain III', ''), parent='Late Skill')
        self.assertEqual(doc['skills'][0]['level_interval'], [14, 100])
        for s in support_map(doc).values():
            self.assertEqual(s['level_interval'], [14, 100])

    def test_progressive_replacement_removes_entire_family(self):
        xml = xml_for([
            skillset('Act 1', group(('Lightning Arrow', ''), ('Chain III', ''))),
            skillset('Act 2', group(('Lightning Arrow', ''), ('Elemental Armament II', ''))),
        ])
        route = Route('Campaign', skills=[(1, 0), (12, 1)])
        doc = render_route(xml, route, graph=TreeGraph(), pob=self.pob)
        self.assertEqual(len(doc['skills']), 1)
        supports = support_map(doc)
        for key in ('SupportGemChain', 'SupportGemChainTwo', 'SupportGemChainThree'):
            self.assertEqual(supports[key]['level_interval'], [1, 11])
        for key in ('SupportGemPrimalArmament', 'SupportGemPrimalArmamentTwo'):
            self.assertEqual(supports[key]['level_interval'], [12, 100])

    def test_snapshot_uses_recommended_support_stage_for_all_ranks(self):
        xml = xml_for([
            skillset('Act 1', group(('Lightning Arrow', ''))),
            skillset('Act 3', group(('Lightning Arrow', ''), ('Chain III', ''))),
        ])
        doc = build_dotbuild(parse_pob_progression(xml), pob=self.pob)
        for s in support_map(doc).values():
            self.assertEqual(s['level_interval'], [22, 100])

    def test_alternatives_stay_scoped_to_parent_skill(self):
        xml = xml_for([skillset('Act 1',
                               group(('Lightning Arrow', ''), ('Chain III', '')),
                               group(('Late Skill', ''), ('Chain I', '')))])
        doc = build_dotbuild(parse_pob_xml(xml), pob=self.pob)
        self.assertEqual(len(support_map(doc, 0)), 3)
        self.assertEqual(set(support_map(doc, 1)), {'SupportGemChain'})

    def test_provider_conversions_preserve_exact_pob_gems(self):
        mob = {'skillGems': {'gems': [{
            'activeSkill': {'gemSlug': 'lightning-arrow', 'name': 'Lightning Arrow'},
            'subSkills': [{'gemSlug': 'elemental-armament-ii'}],
        }]}}
        mr = {'skills': [{'gems': [
            {'id': PREFIX + 'SkillGemLightningArrow'},
            {'id': PREFIX + 'SupportGemPrimalArmamentTwo'},
        ]}]}
        for fragment in (_skillset_xml(mob, self.pob, 1),
                         _skillset_xml_maxroll(mr, self.pob, 1)):
            self.assertIn('nameSpec="Elemental Armament II"', fragment)
            self.assertNotIn('nameSpec="Elemental Armament I"', fragment)
            xml = xml_for([fragment])
            doc = build_dotbuild(parse_pob_xml(xml), pob=self.pob)
            self.assertEqual(set(support_map(doc)),
                             {'SupportGemPrimalArmament', 'SupportGemPrimalArmamentTwo'})


if __name__ == '__main__':
    unittest.main()
