"""Convert Maxroll PoE2 planner builds into Path of Building 2 import codes.

Maxroll stores the full planner state as structured JSON: passive-tree node
histories, gem groups with metadata-path IDs, and equipment with base types
and mod stat dicts. This module maps that data to PoB2 XML using the same
``_document`` / ``encode`` helpers as the Mobalytics converter.
"""
import re
import warnings
import xml.etree.ElementTree as ET

from .convert import (
    _document, encode, _esc, _FALLBACK_UNIQUE_BASES, _resolve_gem,
    _gem_xml_identity,
)
from .poe2data import CLASSES, resolve_class
from .scrape_maxroll import passive_variants, equipment_variants, skill_steps


# ---------------------------------------------------------------------------
# Reverse-lookup: Maxroll/PoB2 internal ID (e.g. 'Sorceress3') -> class info
# ---------------------------------------------------------------------------

# Build from poe2data.CLASSES: internalId -> ascendancy name
_INTERNAL_TO_ASC = {
    asc['internalId']: asc['name']
    for cls_info in CLASSES.values()
    for asc in cls_info['ascendancies']
}


def _asc_from_internal(internal_id):
    """Map a Maxroll ascendancy internal ID to an ascendancy display name."""
    return _INTERNAL_TO_ASC.get(internal_id)


# ---------------------------------------------------------------------------
# Passive tree
# ---------------------------------------------------------------------------

def _allocation(entry):
    """Normalize an allocation to a (node ID, weapon set) pair."""
    weapon_set = 1
    if isinstance(entry, dict):
        if 'id' not in entry or set(entry) - {'id', 'set'}:
            raise ValueError(f'Unsupported passive allocation: {entry!r}')
        weapon_set = entry.get('set', 1)
        entry = entry['id']
    if type(weapon_set) is not int or weapon_set not in (1, 2):
        raise ValueError(f'Invalid passive weapon set: {weapon_set!r}')
    if not (type(entry) is int or
            isinstance(entry, str) and re.fullmatch(r'[0-9]+', entry)):
        raise ValueError(f'Invalid passive node ID: {entry!r}')
    if int(entry) <= 0:
        raise ValueError(f'Invalid passive node ID: {entry!r}')
    return str(int(entry)), weapon_set


def _grouped_history(history):
    return any(isinstance(entry, dict) and
               ('add' in entry or 'remove' in entry) for entry in (history or []))


def _history_snapshots(history):
    """Replay grouped changes; legacy flat histories describe one final tree."""
    if history is None:
        history = []
    if not isinstance(history, list):
        raise ValueError('Passive history must be a list')
    grouped = _grouped_history(history)
    allocated, snapshots = {}, []
    for index, entry in enumerate(history, 1):
        if isinstance(entry, dict) and ('add' in entry or 'remove' in entry):
            if set(entry) - {'add', 'remove'}:
                raise ValueError(f'Unsupported passive history event: {entry!r}')
            for action in ('remove', 'add'):
                values = entry.get(action, [])
                if not isinstance(values, list):
                    raise ValueError(f'Expected a list for passive history {action}')
                for value in values:
                    key = _allocation(value)
                    if action == 'remove':
                        if key not in allocated:
                            raise ValueError(f'Refund of unallocated passive {key} at step {index}')
                        del allocated[key]
                    else:
                        allocated[key] = None
        else:
            allocated[_allocation(entry)] = None
        if grouped:
            snapshots.append((index, list(allocated)))
    if grouped:
        return snapshots
    return [(len(history), list(allocated))] if history else []


def _parse_history(history):
    """Return final main and second weapon-set nodes, including refunds."""
    snapshots = _history_snapshots(history)
    nodes = snapshots[-1][1] if snapshots else []
    return ([nid for nid, ws in nodes if ws == 1],
            [nid for nid, ws in nodes if ws == 2])


def _tree_progression(planner, progression_order=True, titles=None):
    variants = passive_variants(planner)
    if not variants:
        raise ValueError('Maxroll build has no passive tree variants')
    grouped = any(_grouped_history(v.get('history')) for v in variants)
    routes = list(enumerate(variants))
    # Preserve legacy sorting, but never reorder steps within an allocation route.
    if progression_order and not grouped:
        routes.sort(key=lambda pair: len(_parse_history(pair[1].get('history'))[0]))
    result = []
    for index, variant in routes:
        title = variant.get('name') or (titles[index] if titles and index < len(titles) else None) or f'Tree {index + 1}'
        if variant.get('masteries'):
            raise ValueError(f'{title}: unsupported nonempty mastery data')
        snapshots = _history_snapshots(variant.get('history'))
        if not snapshots or not any(ws == 1 for _, ws in snapshots[-1][1]):
            raise ValueError(f'{title}: empty final passive tree')
        for step, nodes in snapshots:
            if not any(ws == 1 for _, ws in nodes):
                # An empty intermediate reset cannot be imported by pobb.in.
                warnings.warn(f'{title}: skipping empty intermediate tree at step {step}')
                continue
            label = (f'{title} - Step {step:02d} ({len(nodes)} nodes)'
                     if _grouped_history(variant.get('history')) else title)
            history = [nid if ws == 1 else {'id': nid, 'set': ws}
                       for nid, ws in nodes]
            result.append((label, history, variant))
    return result


def _validate_nodes(history, pob):
    main, second = _parse_history(history)
    if not main:
        raise ValueError('Maxroll build has an empty passive tree')
    known = getattr(pob, 'passive_node_ids', None)
    if known is not None:
        if not known:
            raise ValueError('Unable to read passive node IDs from installed PoB tree')
        missing = (set(main) | set(second)) - known
        if missing:
            raise ValueError(f'Nodes absent from installed PoB tree {pob.tree_version}: '
                             + ', '.join(sorted(missing, key=int)[:20]))
    return main, second


def _widget_notes(node):
    if isinstance(node, list):
        return ''.join(_widget_notes(child) for child in node)
    if not isinstance(node, dict):
        return ''
    if isinstance(node.get('text'), str):
        return node['text']
    text = _widget_notes(node.get('children', []))
    if node.get('type') in ('paragraph', 'heading', 'listitem', 'rotation-title',
                            'disclaimer-title', 'code'):
        text += '\n'
    return text or _widget_notes(node.get('root'))


def _maxroll_notes(planner, notes):
    parts = [notes, 'Tree, skill and equipment selections are independent. '
             'Grouped tree steps follow allocation history, not campaign acts. '
             'Final attribute and jewel choices apply to allocated nodes; '
             'historical timing is not available. Verify levels, gems and gear in PoB.']
    for section, value in (planner.get('widgetNotes') or {}).items():
        text = _widget_notes(value).strip()
        if text:
            parts.append(f'{section.title()}\n{text}')
    return '\n\n'.join(filter(None, parts))


# ---------------------------------------------------------------------------
# Gem / skill names
# ---------------------------------------------------------------------------

def _gem_name(gem_id, pob):
    """Convert a Maxroll gem metadata path to a display name."""
    if not gem_id:
        return ''
    reference = _resolve_gem(pob, gem_id)
    if reference:
        return reference.name
    # PoB data lookup: normalise path to lowercase plural form
    normalised = gem_id.lower().replace('/items/gem/', '/items/gems/')
    if pob:
        name = (pob.gems.get(normalised)
                or pob.gems.get(normalised.replace('metadata/items/gems/', '')))
        if name:
            return name
    # Fallback: parse the metadata path directly
    last = gem_id.rsplit('/', 1)[-1]
    for prefix in ('SkillGemAscendancy', 'SkillGem', 'SupportGem'):
        if last.startswith(prefix):
            last = last[len(prefix):]
            break
    # Strip trailing Two/Three/Four suffix that Maxroll adds to tiered gems
    last = re.sub(r'(?:Two|Three|Four)$', '', last)
    # CamelCase -> words
    return re.sub(r'([A-Z])', r' \1', last).strip() or gem_id


def _skill_groups_from_step(step):
    """Build ``[{label, gems:[{name, level}]}]`` from a Maxroll skill step."""
    groups = []
    for grp in step.get('skills') or []:
        gems_data = []
        for g in grp.get('gems') or []:
            gems_data.append({'id': g.get('id', ''),
                               'level': g.get('level', 20)})
        if gems_data:
            groups.append({'gems': gems_data})
    return groups


# ---------------------------------------------------------------------------
# Item base-type lookup
# ---------------------------------------------------------------------------

# Maxroll metadata-path keyword -> PoB2 base type name.
# Keyed by lowercase tail of the base path (after the last slash), using
# startswith() matching. Entries are checked in order; first match wins.
_BASE_MAP = [
    # Helmets
    ('fourhelmetint',    'Ancestral Tiara'),
    ('fourhelmetstr',    'Imperial Greathelm'),
    ('fourhelmetdex',    'Freebooter Cap'),
    ('fourhelmetstrint', 'Cryptic Crown'),
    ('fourhelmetstrdex', 'Gladiatorial Helm'),
    ('fourhelmetdexint', 'Grinning Mask'),
    # Body armours
    ('fourbodyint',      'Feathered Raiment'),
    ('fourbodystr',      'Warlord Cuirass'),
    ('fourbodydex',      'Corsair Coat'),
    ('fourbodystrint',   'Seastorm Mantle'),
    ('fourbodystrdex',   'Thane Mail'),
    ('fourbodydexint',   'Austere Garb'),
    # Gloves
    ('fourglovesint',    'Sirenscale Gloves'),
    ('fourglovesstr',    'Massive Mitts'),
    ('fourgloves',       'Polished Bracers'),     # any remaining dex/hybrid
    # Boots
    ('fourbootsint',     'Sekhema Sandals'),
    ('fourbootsstr',     'Tasalian Greaves'),
    ('fourbootsdex',     'Drakeskin Boots'),
    ('fourbootsstrint',  'Cryptic Leggings'),
    ('fourbootsstrdex',  'Blacksteel Sabatons'),
    ('fourbootsdexint',  'Grand Cuisses'),
    # Focuses
    ('fourfocus',        'Tasalian Focus'),
    # Wands
    ('fourwandint',      'Spiraled Wand'),
    ('fourwandstr',      'Carved Wand'),
    ('fourwanddex',      'Driftwood Wand'),
    ('fourwand',         'Spiraled Wand'),
    # Bows
    ('fourbowdex',       'Composite Bow'),
    ('fourbow',          'Composite Bow'),
    # Sceptres
    ('foursceptrestrint', 'Karui Sceptre'),
    ('foursceptrestr',   'Driftwood Sceptre'),
    ('foursceptre',      'Driftwood Sceptre'),
    # Shields (offhand)
    ('fourshieldint',    'Laminated Kite Shield'),
    ('fourshieldstr',    'Mahogany Tower Shield'),
    ('fourshielddex',    'Lacquered Buckler'),
    ('fourshield',       'Laminated Kite Shield'),
    # Staves
    ('fourstaff',        'Dreaming Quarterstaff'),
    # Crossbows
    ('fourcrossbow',     'Felling Crossbow'),
    # Flails
    ('fourflailstr',     'Bone Flail'),
    ('fourflail',        'Bone Flail'),
    # Spears
    ('fourspear',        'Jade Spear'),
    # Quarterstaves
    ('fourquarterstaff', 'Dreaming Quarterstaff'),
    # Axes
    ('fouraxestr',       'Rusted Axe'),
    ('fouraxe',          'Rusted Axe'),
    # Maces
    ('fourmacestr',      'Driftwood Club'),
    ('fourmace',         'Driftwood Club'),
    # Swords
    ('fourswordstr',     'Corroded Blade'),
    ('foursword',        'Corroded Blade'),
    # Claws
    ('fourclawdex',      'Nailed Fist'),
    ('fourclaw',         'Nailed Fist'),
    # Daggers
    ('fourdaggerdex',    'Glass Shank'),
    ('fourdagger',       'Glass Shank'),
    # Amulets
    ('fouramulet',       'Tenebrous Amulet'),
    # Rings
    ('fourringbreach',   'Breach Ring'),
    ('fourring',         'Tenebrous Ring'),
    # Belts
    ('fourbelt',         'Fine Belt'),
    # Flasks / Charms
    ('fourflasklife',    'Ultimate Life Flask'),
    ('fourflaskmana',    'Ultimate Mana Flask'),
    ('fourflask',        'Ultimate Life Flask'),
    ('fourcharm',        'Silver Charm'),
    # Jewels
    ('jeweldiamond',     'Diamond'),
    ('jewelint',         'Sapphire'),
    ('jewelstr',         'Ruby'),
    ('jeweldex',         'Emerald'),
    ('jewel',            'Diamond'),
]


def _base_type_from_path(base_path, pob=None):
    """Derive a PoB2 base type name from a Maxroll metadata base path."""
    tail = (base_path or '').rsplit('/', 1)[-1].lower()
    # Strip trailing digits, 'endgame', 'cruel', 'hardcore', 'merciless'
    tail = re.sub(r'(endgame|cruel|hardcore|merciless|\d+)$', '', tail)
    for key, base in _BASE_MAP:
        if tail.startswith(key):
            return base
    return None


# ---------------------------------------------------------------------------
# Equipment slot mapping
# ---------------------------------------------------------------------------

# Maxroll slot name -> (PoB slot name, weapon_set_index)
# weapon_set_index: 0 = primary, 1 = swap
_SLOT_MAP = {
    'Weapon':      ('Weapon 1',    0),
    'Weapon2':     ('Weapon 1',    1),
    'Offhand':     ('Weapon 2',    0),
    'Offhand2':    ('Weapon 2',    1),
    'Helm':        ('Helmet',      0),
    'BodyArmour':  ('Body Armour', 0),
    'Gloves':      ('Gloves',      0),
    'Boots':       ('Boots',       0),
    'Amulet':      ('Amulet',      0),
    'Ring':        ('Ring 1',      0),
    'Ring2':       ('Ring 2',      0),
    'Belt':        ('Belt',        0),
    'Flask1':      ('Flask 1',     0),
    'Flask2':      ('Flask 2',     0),
    'Charm1':      ('Charm 1',     0),
    'Charm2':      ('Charm 2',     0),
    'Charm3':      ('Charm 3',     0),
}


def _format_mod_text(template, stat_values):
    """Substitute actual stat values into a PoB mod text template.

    Templates use ``(min-max)`` range notation, e.g. '+(5-8) to Strength'.
    Values are substituted in the order they appear in ``stat_values``.
    """
    vals = iter(v for v in stat_values if isinstance(v, (int, float)))
    def _sub(m):
        try:
            v = next(vals)
            return str(int(v) if v == int(v) else v)
        except StopIteration:
            return m.group(0)
    return re.sub(r'\(\d+-\d+\)', _sub, template)


# Stat key -> PoB-readable text template for rune/soul-core stats that are
# not expressed as named mods.  Values use {v} as the placeholder.
_RUNE_STAT_TEXT = {
    'base_fire_damage_resistance_%':          '+{v}% to Fire Resistance',
    'base_cold_damage_resistance_%':          '+{v}% to Cold Resistance',
    'base_lightning_damage_resistance_%':     '+{v}% to Lightning Resistance',
    'base_chaos_damage_resistance_%':         '+{v}% to Chaos Resistance',
    'local_armour_+%':                        '{v}% increased Armour',
    'local_evasion_rating_+%':                '{v}% increased Evasion Rating',
    'local_energy_shield_+%':                 '{v}% increased Energy Shield',
    'local_armour_and_evasion_+%':            '{v}% increased Armour and Evasion',
    'local_armour_and_energy_shield_+%':      '{v}% increased Armour and Energy Shield',
    'local_evasion_and_energy_shield_+%':     '{v}% increased Evasion and Energy Shield',
    'local_armour_and_evasion_and_energy_shield_+%':
        '{v}% increased Armour, Evasion and Energy Shield',
    'energy_shield_recharge_rate_+%':        '{v}% increased Energy Shield Recharge Rate',
    'allies_in_presence_damage_+%':          '{v}% increased Damage for you and nearby Allies',
    'reservation_efficiency_+%_of_minion_skills':
        '{v}% increased Reservation Efficiency of Minion Skills',
    'enemies_damage_taken_+%_while_cursed':  'Cursed Enemies take {v}% increased Damage',
}


def _item_text(item, pob):
    """Render a Maxroll item dict as PoB2 item text."""
    if not item:
        return None
    name = (item.get('name') or '').strip()
    rarity = (item.get('rarity') or 'rare').lower()
    base = _base_type_from_path(item.get('base'), pob)

    if rarity == 'unique':
        pob_rarity = 'UNIQUE'
        if not base:
            base = 'Item'
        if not name:
            # No display name available from Maxroll data; use PoB unique
            # lookup by base type as a best-effort fallback.
            if pob:
                for uname, ubase in pob.unique_bases.items():
                    if ubase == base:
                        name = uname.title()
                        break
            if not name:
                name = base
        else:
            # Validate/override base from PoB unique data
            pob_base = ((pob.unique_bases.get(name.lower()) if pob else None)
                        or _FALLBACK_UNIQUE_BASES.get(name.lower()))
            if pob_base:
                base = pob_base
    elif rarity == 'magic':
        pob_rarity = 'MAGIC'
        if not base:
            base = 'Item'
        name = base
    else:
        pob_rarity = 'RARE'
        if not base:
            base = 'Item'
        if not name:
            name = base

    mod_lookup = pob.mod_texts if pob and hasattr(pob, 'mod_texts') else {}
    mods_section = item.get('mods') or {}
    stats_section = item.get('stats') or {}

    def _resolve_mods(section_name):
        """Return list of human-readable mod text strings for a mods section."""
        section = mods_section.get(section_name) or {}
        out = []
        for mod_id, stat_dict in section.items():
            template = mod_lookup.get(mod_id)
            if template:
                values = list((stat_dict or {}).values()) if isinstance(stat_dict, dict) else []
                out.append(_format_mod_text(template, values))
            # No fallback: unknown mods are silently omitted (PoB won't parse them)
        return out

    implicits = _resolve_mods('implicit')
    enchants = _resolve_mods('enchant')
    explicits = _resolve_mods('explicit')

    # Rune / soul-core stats are in stats.rune as {stat_key: value}.
    rune_stats = stats_section.get('rune') or {}
    rune_lines = []
    n_sockets = len(item.get('sockets') or [])
    for stat_key, val in rune_stats.items():
        tmpl = _RUNE_STAT_TEXT.get(stat_key)
        if tmpl:
            rune_lines.append(tmpl.format(v=int(val) if val == int(val) else val))

    ilvl = item.get('ilvl') or 82
    lines = ['Rarity: ' + pob_rarity, name, base,
             '--------', 'Item Level: %d' % ilvl]
    if n_sockets:
        lines += ['--------', 'Sockets: ' + ' '.join(['S'] * n_sockets)]
    lines.append('--------')
    # Enchants (anointments) go before Implicits: N, matching PoB2 item format.
    if enchants:
        lines += enchants
        lines.append('--------')
    lines.append('Implicits: %d' % len(implicits))
    lines += implicits
    if explicits:
        if implicits:
            lines.append('--------')
        lines += explicits
    if rune_lines:
        lines.append('--------')
        lines += rune_lines
    return '\n'.join(lines)


# ---------------------------------------------------------------------------
# Build a "normalised variant" dict for passing to convert.py's _spec_xml /
# _skillset_xml /_itemset_xml -- or we build our own XML directly.
# ---------------------------------------------------------------------------

def _attribute_override_nodes(attributes_dict, pob):
    """Convert Maxroll attribute choices to PoB strNodes/dexNodes/intNodes.

    ``attributes_dict`` is ``{parent_node_id_str: option_idx_int}`` from
    the Maxroll passive variant.  Option indices are 0-based (0=Strength,
    1=Dexterity, 2=Intelligence by tree option order).

    PoB's AttributeOverride expects the PARENT node IDs categorised by
    which attribute was chosen - not the option sub-node IDs.
    """
    str_nodes, dex_nodes, int_nodes = [], [], []
    if not attributes_dict:
        return str_nodes, dex_nodes, int_nodes
    opts_map = getattr(pob, 'attribute_options', {})
    for node_id, chosen_idx in (attributes_dict or {}).items():
        if type(chosen_idx) is not int or chosen_idx not in (0, 1, 2):
            raise ValueError(f'Unsupported attribute choice {chosen_idx!r} for node {node_id}')
        entry = opts_map.get(str(node_id), {}).get(chosen_idx)
        if entry:
            attr_name = entry[0].lower()
        else:
            attr_name = ('strength', 'dexterity', 'intelligence')[chosen_idx]
            warnings.warn(f'Attribute node {node_id}: using Maxroll option order; verify in PoB')
        # Use parent node_id (PoB looks up which option was chosen internally)
        if 'strength' in attr_name:
            str_nodes.append(str(node_id))
        elif 'dexterity' in attr_name:
            dex_nodes.append(str(node_id))
        elif 'intelligence' in attr_name:
            int_nodes.append(str(node_id))
        else:
            raise ValueError(f'Unsupported attribute option {attr_name!r} for node {node_id}')
    return str_nodes, dex_nodes, int_nodes


def _spec_xml_maxroll(history, cls_info, tree_version, jewel_sockets_xml,
                      title=None, attributes=None, pob=None):
    """Build <Spec> XML from a Maxroll passive-tree history."""
    set1, set2 = _parse_history(history)
    attrs = (
        'treeVersion="%s" classId="%d" ascendClassId="%d" '
        'classInternalId="%d" ascendancyInternalId="%s" '
        'secondaryAscendClassId="0" nodes="%s" masteryEffects=""'
    ) % (tree_version, cls_info['class_id'], cls_info['ascend_id'],
         cls_info['class_internal_id'], _esc(cls_info['ascend_internal_id']),
         ','.join(dict.fromkeys(set1 + set2)))
    if title:
        attrs = 'title="%s" %s' % (_esc(title), attrs)

    str_nodes, dex_nodes, int_nodes = _attribute_override_nodes(attributes, pob)

    children = []
    if set2:
        children.append('<WeaponSet2 nodes="%s"/>' % ','.join(set2))
    children.append(jewel_sockets_xml or '<Sockets/>')
    children.append(
        '<Overrides><AttributeOverride strNodes="%s" dexNodes="%s" '
        'intNodes="%s"/></Overrides>'
        % (','.join(str_nodes), ','.join(dex_nodes), ','.join(int_nodes)))
    return '<Spec %s>\n%s\n</Spec>' % (attrs, '\n'.join(children))


def _skillset_xml_maxroll(step, pob, set_id, title=None):
    """Build <SkillSet> XML from a Maxroll skill step."""
    skills_xml = []
    for grp in _skill_groups_from_step(step):
        gems_xml = []
        for index, g in enumerate(grp['gems']):
            reference = _resolve_gem(pob, g['id'], support=index != 0)
            name = _gem_name(g['id'], pob)
            level = g.get('level') or 20
            quality = g.get('quality') or 0
            gems_xml.append(
                '<Gem level="%d" quality="%d" qualityId="Default" '
                'enabled="true" enableGlobal1="true" enableGlobal2="true" '
                '%s/>' % (level, quality, _gem_xml_identity(name, reference)))
        if gems_xml:
            first_name = _gem_name(grp['gems'][0]['id'], pob)
            skills_xml.append(
                '<Skill mainActiveSkill="1" enabled="true" label="%s">\n%s\n</Skill>'
                % (_esc(first_name), '\n'.join(gems_xml)))
    head = '<SkillSet id="%d"%s>' % (
        set_id, ' title="%s"' % _esc(title) if title else '')
    return head + '\n' + '\n'.join(skills_xml) + '\n</SkillSet>'


def _itemset_xml_maxroll(equip_variant, items_dict, pob,
                         set_id, start_item_id, jewels_dict, title=None,
                         tree_nodes=None):
    """Build item list + <ItemSet> XML from a Maxroll equipment variant.

    Returns ``(item_xml_list, itemset_xml, jewel_sockets_xml, next_item_id)``.
    ``jewels_dict`` is ``{nodeId_str: item_id_int}`` from the passive variant.
    ``items_dict`` is the top-level ``d['items']`` lookup.
    """
    item_xmls, slots = [], []
    iid = start_item_id
    slot_items = equip_variant.get('items') or {}
    has_swap = False

    for mx_slot, (pob_slot, swap) in _SLOT_MAP.items():
        raw_id = slot_items.get(mx_slot)
        if raw_id is None:
            continue
        item = items_dict.get(str(raw_id))
        txt = _item_text(item, pob)
        if not txt:
            continue
        target = (pob_slot + ' Swap') if swap else pob_slot
        if swap:
            has_swap = True
        item_xmls.append('<Item id="%d">\n%s\n</Item>' % (iid, _esc(txt)))
        slots.append('<Slot name="%s" itemId="%d"/>' % (target, iid))
        iid += 1

    # Jewels in passive tree sockets
    jewel_sockets = []
    for node_id_str, item_id_int in (jewels_dict or {}).items():
        item = items_dict.get(str(item_id_int))
        txt = _item_text(item, pob)
        if not txt:
            continue
        item_xmls.append('<Item id="%d">\n%s\n</Item>' % (iid, _esc(txt)))
        jewel_sockets.append(
            '<Socket nodeId="%s" itemId="%d"/>' % (node_id_str, iid))
        iid += 1

    # Empty sockets for jewel-socket nodes with no jewel
    if pob and hasattr(pob, 'jewel_socket_nodes') and tree_nodes:
        filled = {js.split('nodeId="')[1].split('"')[0] for js in jewel_sockets}
        for nid in tree_nodes:
            if nid in pob.jewel_socket_nodes and nid not in filled:
                jewel_sockets.append('<Socket nodeId="%s" itemId="0"/>' % nid)

    jewel_sockets_xml = ('<Sockets>%s</Sockets>' % ''.join(jewel_sockets)
                         if jewel_sockets else '<Sockets/>')

    head = '<ItemSet useSecondWeaponSet="%s" id="%d"%s>' % (
        'true' if has_swap else 'false', set_id,
        ' title="%s"' % _esc(title) if title else '')
    itemset_xml = head + '\n' + '\n'.join(slots) + '\n</ItemSet>'
    return item_xmls, itemset_xml, jewel_sockets_xml, iid


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def _resolve(planner, profile, class_override, ascendancy_override):
    asc = ascendancy_override
    if not asc and not class_override:
        internal = (planner.get('ascendancy')
                    or profile.get('ascendancy') or '')
        asc = _asc_from_internal(internal) if internal else None
    info = resolve_class(class_override, asc)
    internal = planner.get('ascendancy') or profile.get('ascendancy')
    if internal and not ascendancy_override and not class_override and info.get('ascend_internal_id') != internal:
        raise ValueError(f'Unknown Maxroll ascendancy {internal!r}; use --class/--ascendancy')
    return info


def convert(planner, profile, variant_idx=None, pob=None,
            class_override=None, ascendancy_override=None,
            level=90, title=None, notes=None):
    """Convert one Maxroll planner variant into a standalone PoB2 build code.

    ``variant_idx`` selects which passive/equipment phase to use (0-based).
    Defaults to the last (most complete) phase.
    """
    p_variants = passive_variants(planner)
    e_variants = equipment_variants(planner)
    s_steps = skill_steps(planner)
    items_dict = planner.get('items') or {}

    idx = variant_idx if variant_idx is not None else max(0, len(p_variants) - 1)
    if not 0 <= idx < len(p_variants):
        raise ValueError(f'Passive variant index out of range: {idx}')
    p_var = p_variants[idx]
    e_var = e_variants[idx] if idx < len(e_variants) else (e_variants[-1] if e_variants else {})
    s_step = s_steps[idx] if idx < len(s_steps) else (s_steps[-1] if s_steps else {})

    info = _resolve(planner, profile, class_override, ascendancy_override)
    tree_version = pob.tree_version if pob else '0_4'

    jewels = p_var.get('jewels') or {}
    history = p_var.get('history') or []
    set1, set2 = _validate_nodes(history, pob)
    if p_var.get('masteries'):
        raise ValueError('Unsupported nonempty mastery data')
    if _grouped_history(history):
        jewels = {str(k): v for k, v in jewels.items() if str(k) in set1 + set2}
    item_xmls, itemset, jewel_sockets_xml, _ = _itemset_xml_maxroll(
        e_var, items_dict, pob, set_id=1, start_item_id=1,
        jewels_dict=jewels, title=title, tree_nodes=list(dict.fromkeys(set1 + set2)))
    skillset = _skillset_xml_maxroll(s_step, pob, set_id=1, title=title)
    spec = _spec_xml_maxroll(
        history, info, tree_version, jewel_sockets_xml, title=title,
        attributes={str(k): v for k, v in (p_var.get('attributes') or {}).items()
                    if str(k) in set1 + set2}, pob=pob)

    xml = _document(info, level, [spec], [skillset], item_xmls, [itemset],
                    notes=_maxroll_notes(planner, notes))
    n_skills = len(_skill_groups_from_step(s_step))
    return {
        'code': encode(xml),
        'xml': xml,
        'class': info['class_name'],
        'ascendancy': info['ascend_name'],
        'tree_version': tree_version,
        'node_count': len(set1),
        'skill_count': n_skills,
        'detected_ascendancy': False,
    }


def convert_merged(planner, profile, pob=None, class_override=None,
                   ascendancy_override=None, level=90, titles=None,
                   notes=None, progression_order=True):
    """Export independent passive, skill and equipment selections.

    Grouped allocation histories yield cumulative snapshots in source order.
    Flat histories remain one spec per variant (optionally sorted).
    """
    progression = _tree_progression(planner, progression_order, titles)
    e_variants = equipment_variants(planner)
    s_steps = skill_steps(planner)
    items_dict = planner.get('items') or {}
    info = _resolve(planner, profile, class_override, ascendancy_override)
    tree_version = pob.tree_version if pob else '0_4'

    specs, skillsets, all_items, itemsets = [], [], [], []
    next_id = 1
    for index, step in enumerate(s_steps or [{}], 1):
        title = step.get('name') or f'Skills {index}'
        skillsets.append(_skillset_xml_maxroll(step, pob, index, title=title))

    for index, variant in enumerate(e_variants or [{}], 1):
        title = variant.get('name') or f'Equipment {index}'
        items, itemset, _, next_id = _itemset_xml_maxroll(
            variant, items_dict, pob, index, next_id, {}, title=title)
        expected = sum(1 for value in (variant.get('items') or {}).values() if value)
        if len(items) != expected:
            warnings.warn(f'{title}: converted {len(items)} of {expected} equipment entries; verify in PoB')
        all_items.extend(items)
        itemsets.append(itemset)

    # Jewels belong to passive specs, not equipment phases. Reuse their item IDs
    # across snapshots; retain only sockets actually present in each snapshot.
    jewel_cache = {}
    for title, history, variant in progression:
        set1, set2 = _validate_nodes(history, pob)
        nodes = set(set1 + set2)
        jewels = {str(k): v for k, v in (variant.get('jewels') or {}).items()
                  if str(k) in nodes}
        socket_ids = (nodes & getattr(pob, 'jewel_socket_nodes', set())) | set(jewels)
        sockets = ET.Element('Sockets')
        for nid in sorted(socket_ids, key=int):
            item_id = jewels.get(nid)
            target = '0'
            if item_id:
                key = str(item_id)
                if key not in jewel_cache:
                    item_text = _item_text(items_dict.get(key), pob)
                    if not item_text:
                        raise ValueError(f'{title}: missing jewel {item_id} for node {nid}')
                    all_items.append('<Item id="%d">\n%s\n</Item>' % (next_id, _esc(item_text)))
                    jewel_cache[key] = str(next_id)
                    next_id += 1
                target = jewel_cache[key]
            ET.SubElement(sockets, 'Socket', nodeId=nid, itemId=target)
        attrs = {str(k): v for k, v in (variant.get('attributes') or {}).items()
                 if str(k) in nodes}
        specs.append(_spec_xml_maxroll(
            history, info, tree_version, ET.tostring(sockets, encoding='unicode'),
            title=title, attributes=attrs, pob=pob))

    xml = _document(info, level, specs, skillsets, all_items, itemsets,
                    notes=_maxroll_notes(planner, notes))
    root = ET.fromstring(xml)
    actual_specs = root.findall('./Tree/Spec')
    if len(actual_specs) != len(progression):
        raise ValueError('Generated tree count differs from source')
    for spec, (_, history, _) in zip(actual_specs, progression):
        main, second = _parse_history(history)
        weapon = spec.find('WeaponSet2')
        if (spec.get('nodes') != ','.join(dict.fromkeys(main + second)) or
                (weapon.get('nodes') if weapon is not None else '') != ','.join(second)):
            raise ValueError('Generated passive nodes differ from source')
    if len(root.findall('./Skills/SkillSet')) != len(skillsets) or len(root.findall('./Items/ItemSet')) != len(itemsets):
        raise ValueError('Generated skill or equipment set count differs from source')
    item_ids = [item.get('id') for item in root.findall('./Items/Item')]
    if len(item_ids) != len(set(item_ids)):
        raise ValueError('Duplicate item IDs')
    for reference in root.findall('.//Slot') + root.findall('.//Socket'):
        if reference.get('itemId') not in set(item_ids) | {'0'}:
            raise ValueError(f'Unresolved item reference: {reference.attrib}')
    return {
        'code': encode(xml),
        'xml': xml,
        'class': info['class_name'],
        'ascendancy': info['ascend_name'],
        'tree_version': tree_version,
        'variant_count': len(specs),
        'skill_set_count': len(skillsets),
        'item_set_count': len(itemsets),
        'node_count': sum(len(_parse_history(history)[0]) for _, history, _ in progression),
        'detected_ascendancy': False,
    }
