"""Canonical PoB2 gem identities, including renamed/tiered supports."""
from pathlib import Path
import tempfile
import unittest
import xml.etree.ElementTree as ET

from guide2pob.convert import _skillset_xml, gem_name
from guide2pob.buildfile import build_dotbuild, parse_pob_xml
from guide2pob.convert_maxroll import _skillset_xml_maxroll
from guide2pob.pobdata import PoBData


PREFIX = 'Metadata/Items/Gems/'
# Representative entries from PoB2 Data/Gems.lua at release 0.28.1.
# The internal table key, gameId, effect ID and display name intentionally
# differ. In particular, gameId can use the singular /Gem/ path.
RECORDS = [
    ('SkillGemLightningArrow', 'Lightning Arrow', PREFIX + 'SkillGemLightningArrow',
     'LightningArrow', 'LightningArrowPlayer', 'Attack'),
    ('SkillGemRapidAttacksSupport', 'Rapid Attacks I', PREFIX + 'SupportGemMartialTempo',
     'RapidAttacksSupport', 'SupportRapidAttacksPlayer', 'Support'),
    ('SkillGemRapidAttacksSupportTwo', 'Rapid Attacks II', PREFIX + 'SupportGemMartialTempoTwo',
     'RapidAttacksSupportTwo', 'SupportRapidAttacksPlayerTwo', 'Support'),
    ('SkillGemFistOfWarSupportThree', 'Fist of War III', PREFIX + 'SupportGemFistOfWarThree',
     'FistOfWarSupportThree', 'FistOfWarSupportPlayerThree', 'Support'),
    ('SkillGemRakiatasFlowSupport', "Rakiata's Flow",
     'Metadata/Items/Gem/SupportGemRakiatasFlow',
     'RakiatasFlowSupport', 'SupportRakiatasFlowPlayer', 'Support'),
    ('SkillGemElementalPenetrationSupport', 'Elemental Penetration',
     PREFIX + 'SupportGemFirePenetration', 'ElementalPenetrationSupport',
     'SupportElementalPenetrationPlayer', 'Support'),
    ('SkillGemElementalPenetrationSupport', 'Elemental Penetration',
     PREFIX + 'SupportGemElementalPenetration', 'ElementalPenetrationSupport',
     'SupportElementalPenetrationPlayer', 'Support'),
    ('SkillGemPlayerDefault1HMace', 'Mace Strike',
     'Metadata/Items/Gem/SkillGemPlayerDefault1HMace', 'PlayerDefault1HMace',
     'Melee1HMacePlayer', 'Attack'),
    ('SkillGemPlayerDefault2HMace', 'Mace Strike',
     'Metadata/Items/Gem/SkillGemPlayerDefault2HMace', 'PlayerDefault2HMace',
     'Melee2HMacePlayer', 'Attack'),
]


def make_catalog(path):
    data = path / 'Data'
    data.mkdir()
    lines = ['return {']
    for key, name, game_id, variant, skill, category in RECORDS:
        lines.extend([
            '\t["' + PREFIX + key + '"] = {',
            '\t\tname = "' + name + '",',
            '\t\tgameId = "' + game_id + '",',
            '\t\tvariantId = "' + variant + '",',
            '\t\tgrantedEffectId = "' + skill + '",',
            '\t\tgemType = "' + category + '",',
            '\t\ttags = {',
            '\t\t\tattack = true,',
            '\t\t},',
            '\t},',
        ])
    lines.append('}')
    (data / 'Gems.lua').write_text('\n'.join(lines), encoding='utf-8')


class TestCanonicalGemIdentities(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        make_catalog(self.root)
        self.pob = PoBData(str(self.root))

    def assert_identity(self, gem, name, game_id, effect, variant):
        self.assertEqual(gem.get('nameSpec'), name)
        self.assertEqual(gem.get('gemId'), game_id)
        self.assertEqual(gem.get('skillId'), effect)
        self.assertEqual(gem.get('variantId'), variant)

    def test_mobalytics_slug_resolves_exact_tier_and_canonical_id(self):
        variant = {'skillGems': {'gems': [{
            'activeSkill': {'gemSlug': 'lightning-arrow', 'name': 'Lightning Arrow'},
            'subSkills': [{'gemSlug': 'rapid-attacks-ii'},
                          {'gemSlug': 'fist-of-war-iii'},
                          {'gemSlug': 'rakiatas-flow'}],
        }]}}
        gems = ET.fromstring(_skillset_xml(variant, self.pob, 1)).findall('.//Gem')
        self.assertEqual(len(gems), 4)
        self.assert_identity(gems[0], 'Lightning Arrow', PREFIX + 'SkillGemLightningArrow',
                             'LightningArrowPlayer', 'LightningArrow')
        self.assert_identity(gems[1], 'Rapid Attacks II', PREFIX + 'SupportGemMartialTempoTwo',
                             'SupportRapidAttacksPlayerTwo', 'RapidAttacksSupportTwo')
        self.assert_identity(gems[2], 'Fist of War III', PREFIX + 'SupportGemFistOfWarThree',
                             'FistOfWarSupportPlayerThree', 'FistOfWarSupportThree')
        self.assert_identity(gems[3], "Rakiata's Flow",
                             'Metadata/Items/Gem/SupportGemRakiatasFlow',
                             'SupportRakiatasFlowPlayer', 'RakiatasFlowSupport')

    def test_maxroll_uses_game_id_not_internal_key_and_preserves_tiers(self):
        step = {'skills': [{'gems': [
            {'id': PREFIX + 'SkillGemLightningArrow', 'level': 12},
            {'id': PREFIX + 'SupportGemMartialTempoTwo', 'level': 1},
            {'id': PREFIX + 'SkillGemFistOfWarSupportThree', 'level': 1},
            {'id': PREFIX + 'SupportGemRakiatasFlow', 'level': 1},
        ]}]}
        gems = ET.fromstring(_skillset_xml_maxroll(step, self.pob, 1)).findall('.//Gem')
        self.assertEqual(len(gems), 4)
        self.assertEqual(gems[0].get('level'), '12')
        self.assert_identity(gems[1], 'Rapid Attacks II', PREFIX + 'SupportGemMartialTempoTwo',
                             'SupportRapidAttacksPlayerTwo', 'RapidAttacksSupportTwo')
        self.assert_identity(gems[2], 'Fist of War III', PREFIX + 'SupportGemFistOfWarThree',
                             'FistOfWarSupportPlayerThree', 'FistOfWarSupportThree')
        self.assert_identity(gems[3], "Rakiata's Flow",
                             'Metadata/Items/Gem/SupportGemRakiatasFlow',
                             'SupportRakiatasFlowPlayer', 'RakiatasFlowSupport')

    def test_buildfile_uses_exact_xml_identity_not_ambiguous_display_name(self):
        xml = ('<PathOfBuilding2><Build className="Warrior"/>'
               '<Skills><SkillSet><Skill>'
               '<Gem nameSpec="Mace Strike" '
               'gemId="Metadata/Items/Gem/SkillGemPlayerDefault1HMace"/>'
               '</Skill></SkillSet></Skills></PathOfBuilding2>')
        doc = build_dotbuild(parse_pob_xml(xml), pob=self.pob)
        self.assertEqual(doc['skills'][0]['id'],
                         'Metadata/Items/Gem/SkillGemPlayerDefault1HMace')
        ambiguous = xml.replace(
            ' gemId="Metadata/Items/Gem/SkillGemPlayerDefault1HMace"', '')
        with self.assertWarnsRegex(UserWarning, 'unresolved gem'):
            doc = build_dotbuild(parse_pob_xml(ambiguous), pob=self.pob)
        self.assertNotIn('skills', doc)

    def test_effect_id_and_legacy_path_resolve_current_identity(self):
        reference = self.pob.resolve_gem('SUPPORTRAPIDATTACKSPLAYERTWO')
        self.assertEqual(reference.name, 'Rapid Attacks II')
        self.assertEqual(gem_name('rapid-attacks-i', self.pob), 'Rapid Attacks I')
        canonical = self.pob.resolve_gem('elemental-penetration')
        self.assertEqual(canonical.game_id, PREFIX + 'SupportGemElementalPenetration')
        self.assertEqual(self.pob.resolve_gem(PREFIX + 'SupportGemFirePenetration'), canonical)

    def test_ambiguous_and_unknown_gems_do_not_get_guessed_ids(self):
        self.assertIsNone(self.pob.resolve_gem('mace-strike-2', name='Mace Strike'))
        self.assertIsNone(self.pob.resolve_gem('rapid-attacks-iii'))
        variant = {'skillGems': {'gems': [{
            'activeSkill': {'gemSlug': 'mace-strike-2', 'name': 'Mace Strike'},
            'subSkills': [{'gemSlug': 'rapid-attacks-iii'}],
        }]}}
        gems = ET.fromstring(_skillset_xml(variant, self.pob, 1)).findall('.//Gem')
        self.assertEqual(len(gems), 2)
        self.assertEqual(gems[0].get('nameSpec'), 'Mace Strike')
        for gem in gems:
            self.assertIsNone(gem.get('gemId'))
            self.assertIsNone(gem.get('skillId'))
            self.assertIsNone(gem.get('variantId'))

    def test_missing_data_keeps_name_only_fallback(self):
        step = {'skills': [{'gems': [{'id': PREFIX + 'SkillGemLightningArrow'}]}]}
        for pob in (None, PoBData(str(self.root / 'missing'))):
            gem = ET.fromstring(_skillset_xml_maxroll(step, pob, 1)).find('.//Gem')
            self.assertEqual(gem.get('nameSpec'), 'Lightning Arrow')
            self.assertIsNone(gem.get('gemId'))
            self.assertIsNone(gem.get('skillId'))
