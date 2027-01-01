"""Generate Path of Exile 2 in-game .build files from PoB build XML.

The .build format is the JSON document PoE2's Build Planner reads from
``Documents/My Games/Path of Exile 2/BuildPlanner/``. Schema:
https://www.pathofexile.com/developer/docs/game

Passive nodes are referenced by their PassiveSkills table string id
(e.g. ``strength89``), not the numeric ids PoB stores. The mapping is
sourced from the GGG-published export at
https://github.com/grindinggear/poe2-skilltree-export which carries both
``skill`` (numeric, PoB-side) and ``id`` (string, .build-side) on every node.
"""
import os
import re
import json
import urllib.request
import warnings
import xml.etree.ElementTree as ET

from .poe2data import CLASSES
from .planner_validation import validate_build_document, safe_hint

# Default cache for the GGG skill-tree export.
TREE_EXPORT_URL = ('https://raw.githubusercontent.com/grindinggear/'
                   'poe2-skilltree-export/main/data.json')

# PoB slot -> (GGG Inventories.Id, slot_x). The game validates exact IDs,
# not the display labels accepted by some third-party preview planners.
# GGG's official BuildInventorySlot example:
# https://www.pathofexile.com/developer/docs/game#build-planner
# Cross-checked against PoB2's InventorySlots.lua generated from the game's
# BuildPlannerInventories table (commit fcd1c1804309f949c2f6d117757f3b172666729e):
# https://github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2/blob/fcd1c1804309f949c2f6d117757f3b172666729e/src/Data/InventorySlots.lua
# The life/mana flasks and all charms share a single horizontal inventory.
# Preserve the existing emission order for the common equipment slots.
SLOT_INVENTORY_ID = [
    ('Weapon 1',       'Weapon1',     0),
    ('Weapon 1 Swap',  'Weapon2',     0),
    ('Weapon 2',       'Offhand1',    0),
    ('Weapon 2 Swap',  'Offhand2',    0),
    ('Helmet',         'Helm1',       0),
    ('Body Armour',    'BodyArmour1', 0),
    ('Gloves',         'Gloves1',     0),
    ('Boots',          'Boots1',      0),
    ('Amulet',         'Amulet1',     0),
    ('Belt',           'Belt1',       0),
    ('Ring 1',         'Ring1',       0),
    ('Ring 2',         'Ring2',       0),
    ('Flask 1',        'Flask1',      0),
    ('Flask 2',        'Flask1',      1),
    ('Charm 1',        'Flask1',      2),
    ('Charm 2',        'Flask1',      3),
    ('Charm 3',        'Flask1',      4),
    ('Charm 4',        'Flask1',      5),
    ('Charm 5',        'Flask1',      6),
    ('Charm 6',        'Flask1',      7),
    ('Ring 3',         'Ring3',       0),
    ('Weapon 1 Set 3', 'Weapon3',     0),
    ('Weapon 2 Set 3', 'Offhand3',    0),
]


# -- skill tree mapping cache ----------------------------------------------

def _default_cache_dir():
    return os.path.join(os.path.expanduser('~'), '.cache', 'guide2pob')


def load_tree_export(path=None, refresh=False):
    """Return the GGG skill-tree export, downloading on first use."""
    p = path or os.path.join(_default_cache_dir(), 'poe2-skilltree.json')
    if refresh or not os.path.isfile(p):
        os.makedirs(os.path.dirname(p), exist_ok=True)
        req = urllib.request.Request(
            TREE_EXPORT_URL, headers={'User-Agent': 'guide2pob'})
        data = urllib.request.urlopen(req, timeout=30).read()
        with open(p, 'wb') as f:
            f.write(data)
    with open(p, encoding='utf-8') as f:
        return json.load(f)


def build_node_id_map(tree_export):
    """Return {numeric_skill_id_str: passive_skill_string_id}."""
    out = {}
    for v in (tree_export.get('nodes') or {}).values():
        if isinstance(v, dict) and v.get('skill') is not None and v.get('id'):
            out[str(v['skill'])] = v['id']
    return out


# -- gem name -> Metadata path ---------------------------------------------

_GEM_CATALOG_CACHE = {}


def _gem_catalog(pob):
    """Index authoritative gameIds, preserving Lua's last-key semantics.

    A PoB table key is not necessarily a BaseItemTypes ID. A name-only
    lookup is safe only when it identifies a single gameId.
    """
    if not pob:
        return {}, {}
    key = getattr(pob, 'path', None) or id(pob)
    if key in _GEM_CATALOG_CACHE:
        return _GEM_CATALOG_CACHE[key]
    current = {}
    f = os.path.join(pob.path, 'Data', 'Gems.lua')
    if os.path.isfile(f):
        with open(f, encoding='utf-8') as source:
            text = source.read()
        for match in re.finditer(r'\["([^"]+)"\]\s*=\s*\{(.*?)\n\t\}', text, re.S):
            internal, body = match.groups()
            fields = {}
            for field, value in re.findall(
                    r'\b(name|gameId|gemType)\s*=\s*"([^"]+)"', body):
                fields.setdefault(field, value)
            tier = re.search(r'\bTier\s*=\s*(\d+)', body)
            current[internal] = {
                'name': fields.get('name', ''),
                'id': fields.get('gameId'),
                'tier': int(tier.group(1)) if tier else 0,
                'type': fields.get('gemType'),
            }
    by_id, candidates = {}, {}
    for entry in current.values():
        if not entry['name'] or not entry['id']:
            continue
        by_id[entry['id']] = entry
        candidates.setdefault(entry['name'].casefold(), {})[entry['id']] = entry
    by_name = {name: next(iter(entries.values()))
               for name, entries in candidates.items() if len(entries) == 1}
    result = by_name, by_id
    _GEM_CATALOG_CACHE[key] = result
    return result


def _gem_name_to_id(pob):
    return {name: entry['id'] for name, entry in _gem_catalog(pob)[0].items()}


# Active gem-level -> character level requirement (PoE2). Support gem
# acquisition tiers are a different scale and must not use this curve.
# Used as a fallback when PoB's live skill data can't be read.
# Index 0 == gem level 1.
_GEM_REQ_CURVE_FALLBACK = [1, 3, 6, 10, 14, 18, 22, 26, 31, 36, 41, 46, 52,
                           58, 64, 66, 72, 78, 84, 90]

_GEM_CURVE_CACHE = {}


def _gem_name_to_meta(pob):
    return _gem_catalog(pob)[0]


def _gem_req_curve(pob):
    """Return the gem-level -> character-level requirement curve (index 0 ==
    gem level 1), read from PoB skill data with a baked-in fallback."""
    if not pob:
        return _GEM_REQ_CURVE_FALLBACK
    key = getattr(pob, "path", None) or id(pob)
    cached = _GEM_CURVE_CACHE.get(key)
    if cached is not None:
        return cached
    curve = None
    skills_dir = os.path.join(pob.path, 'Data', 'Skills')
    if os.path.isdir(skills_dir):
        import glob as _glob
        for f in _glob.glob(os.path.join(skills_dir, '*.lua')):
            try:
                t = open(f, encoding='utf-8', errors='ignore').read()
            except OSError:
                continue
            i = t.find('["EssenceDrainPlayer"]')
            if i < 0:
                continue
            pairs = re.findall(
                r'\[(\d+)\]\s*=\s*\{[^}]*?levelRequirement\s*=\s*(\d+)',
                t[i:i + 12000], re.S)
            vals = [max(1, int(r)) for _, r in pairs]
            if vals:
                curve = vals
            break
    curve = curve or list(_GEM_REQ_CURVE_FALLBACK)
    _GEM_CURVE_CACHE[key] = curve
    return curve


def tier_to_level(tier, curve):
    """Map a gem Tier to the character level at which it first becomes usable."""
    if not tier or tier < 1:
        return 1
    idx = min(tier - 1, len(curve) - 1)
    return max(1, curve[idx])


# -- PoB XML parsing -------------------------------------------------------

def _largest_index(elements, count_attr_extractor):
    """Return the 0-based index of the element with the largest extracted count."""
    if not elements:
        return None
    best_i, best_n = 0, -1
    for i, el in enumerate(elements):
        n = count_attr_extractor(el)
        if n > best_n:
            best_i, best_n = i, n
    return best_i


def _node_ids(text):
    return list(dict.fromkeys(n for n in (text or '').split(',') if n.isdigit()))


def _target_set_index(sets, tag, spec):
    """Select a uniquely named matching set, otherwise the last populated set.

    A passive history snapshot index does not identify an independent skill
    or equipment phase. Matching titles are useful for explicitly paired sets,
    while the last populated set is the best available endgame target when
    there is no unique title match.
    """
    if not sets:
        return None
    populated = [i for i, elem in enumerate(sets) if elem.findall(tag)]
    title = spec.get('title') if spec is not None else None
    matches = [i for i in populated if title and sets[i].get('title') == title]
    if len(matches) == 1:
        return matches[0]
    return populated[-1] if populated else len(sets) - 1


def _active_set_index(parent, attr, sets, *, by_id=False):
    if not sets:
        return None
    value = parent.get(attr, '1') if parent is not None else '1'
    if by_id:
        for i, elem in enumerate(sets):
            if elem.get('id') == value:
                return i
    try:
        index = int(value) - 1
    except (TypeError, ValueError):
        index = 0
    return index if 0 <= index < len(sets) else 0


def _passive_metadata(spec, node_ids):
    """Extract metadata only for nodes PoB actually allocates in this spec."""
    weapon_sets, node_notes, attributes = {}, {}, {}
    if spec is None:
        return weapon_sets, node_notes, attributes
    allocated = set(node_ids)
    for mode in (1, 2, 3):
        for element in spec.findall(f'WeaponSet{mode}'):
            for nid in _node_ids(element.get('nodes')):
                if nid not in allocated:
                    continue
                if nid in weapon_sets and weapon_sets[nid] != mode:
                    raise ValueError(f'Conflicting weapon-set allocations for passive {nid}')
                weapon_sets[nid] = mode
    for element in spec.findall('./Notes/Note'):
        nid = element.get('nodeId')
        note = ''.join(element.itertext()).strip()
        if nid in allocated and note:
            node_notes[nid] = note
    for override in spec.findall('./Overrides/AttributeOverride'):
        for attr, name in (('strNodes', 'Strength'), ('dexNodes', 'Dexterity'),
                           ('intNodes', 'Intelligence')):
            for nid in _node_ids(override.get(attr)):
                if nid in allocated:
                    attributes[nid] = name
        for other in override.findall('other'):
            nid, name = other.get('id'), other.get('dn')
            if nid in allocated and name:
                attributes[nid] = name
    return weapon_sets, node_notes, attributes


def parse_pob_xml(xml_text, *, prefer='largest', selection=None):
    """Extract the structured slice of a PoB build XML.

    - 'largest': largest passive spec; select skill/equipment sets by a
      unique matching title, otherwise their last populated set.
    - 'active': use the active tree, skill and equipment selections.
    - selection: explicit zero-based (tree, skill set, item set) indices;
      None for an individual index omits that track. Used by guide exporters.
    """
    root = ET.fromstring(xml_text)
    build = root.find('Build')
    cls_name = build.get('className', '') if build is not None else ''
    asc_name = build.get('ascendClassName', '') if build is not None else ''
    level = int((build.get('level') if build is not None else '90') or '90')

    tree_el = root.find('Tree')
    specs = list(tree_el.findall('Spec')) if tree_el is not None else []
    skills_el = root.find('Skills')
    skillsets = list(skills_el.findall('SkillSet')) if skills_el is not None else []
    items_el = root.find('Items')
    itemsets = list(items_el.findall('ItemSet')) if items_el is not None else []

    if selection is not None:
        spec_i, skill_i, item_i = selection
        for index, elements in ((spec_i, specs), (skill_i, skillsets),
                                (item_i, itemsets)):
            if index is not None and not 0 <= index < len(elements):
                raise ValueError(f'Invalid build selection index: {index}')
        spec = specs[spec_i] if spec_i is not None else None
    elif prefer == 'largest':
        spec_i = _largest_index(specs, lambda s: len(_node_ids(s.get('nodes'))))
        spec = specs[spec_i] if spec_i is not None else None
        skill_i = _target_set_index(skillsets, 'Skill', spec)
        item_i = _target_set_index(itemsets, 'Slot', spec)
    elif prefer == 'active':
        spec_i = _active_set_index(tree_el, 'activeSpec', specs)
        skill_i = _active_set_index(skills_el, 'activeSkillSet', skillsets, by_id=True)
        item_i = _active_set_index(items_el, 'activeItemSet', itemsets, by_id=True)
        spec = specs[spec_i] if spec_i is not None else None
    else:
        raise ValueError(f'Unknown build preference: {prefer!r}')

    # Passive nodes and their allocation modes, author notes and attribute picks.
    node_ids = _node_ids(spec.get('nodes')) if spec is not None else []
    weapon_sets, node_notes, attributes = _passive_metadata(spec, node_ids)
    ascendancy_id = spec.get('ascendancyInternalId') if spec is not None else None
    if spec is not None:
        # PoB's internal game class index is stable across releases; the
        # desktop UI classId can change as new classes are introduced.
        internal = spec.get('classInternalId')
        if internal is not None:
            cls_name = next((name for name, info in CLASSES.items()
                             if str(info['integerId']) == internal), cls_name)
        elif spec.get('classId'):
            cls_name = next((name for name, info in CLASSES.items()
                             if str(info['classId']) == spec.get('classId')), cls_name)

    # Skill groups. Keep notes aligned to the exact enabled gem instance,
    # not a name-keyed dictionary (the same support may occur in two groups).
    skill_groups = []
    if skill_i is not None:
        groups = list(skillsets[skill_i].findall('Skill'))
    elif selection is None and skills_el is not None and not skillsets:
        groups = list(skills_el.findall('Skill'))
    else:
        groups = []
    for grp in groups:
        if grp.get('enabled', 'true').lower() != 'true':
            continue
        gems = [g for g in grp.findall('Gem')
                if g.get('nameSpec') and g.get('enabled', 'true').lower() == 'true']
        if gems:
            skill_groups.append({'label': grp.get('label', ''),
                                 'gems': [g.get('nameSpec') for g in gems],
                                 'gem_notes': [g.get('note', '') for g in gems],
                                 'gem_identities': [
                                     g.get('gemId') or g.get('skillId') or g.get('variantId')
                                     for g in gems]})

    # Equipment
    slot_map = {}
    if item_i is not None:
        for slot in itemsets[item_i].findall('Slot'):
            slot_map[slot.get('name', '')] = slot.get('itemId', '')

    items_by_id = {}
    if items_el is not None:
        for it in items_el.findall('Item'):
            iid = it.get('id', '')
            if iid:
                items_by_id[iid] = (it.text or '').strip()

    notes_el = root.find('Notes')
    notes = (notes_el.text or '').strip() if notes_el is not None else ''

    return {
        'class_name': cls_name,
        'ascend_name': asc_name,
        'ascendancy_id': ascendancy_id,
        'level': level,
        'node_ids': node_ids,
        'weapon_sets': weapon_sets,
        'node_notes': node_notes,
        'attributes': attributes,
        'skill_groups': skill_groups,
        'slot_map': slot_map,
        'items_by_id': items_by_id,
        'notes': notes,
    }


# -- variant progression ----------------------------------------------------

# Approximate character level at the start of each PoE2 campaign act. Used to
# turn a build's act-staged variants into per-gem/-item level intervals.
ACT_START_LEVEL = {1: 1, 2: 12, 3: 22, 4: 33, 5: 40, 6: 50}
_ENDGAME_LEVEL = 65


def variant_start_level(title, index=0, total=1):
    """Map a PoB variant/set title (e.g. 'ACT 2', 'ENDGAME (LOW LIFE)') to the
    approximate character level at which that stage begins."""
    t = (title or '').lower()
    m = re.search(r'act\s*(\d+)', t)
    if m:
        n = int(m.group(1))
        # "Act N - Endgame" style still keys off the act number.
        return ACT_START_LEVEL.get(n, _ENDGAME_LEVEL)
    if 'endgame' in t or 'maps' in t or 'pinnacle' in t:
        return _ENDGAME_LEVEL
    # Unlabelled: spread evenly across 1..endgame by position.
    if total > 1:
        return 1 + round((_ENDGAME_LEVEL - 1) * index / (total - 1))
    return 1


def _sets_in_order(parent, tag):
    return list(parent.findall(tag)) if parent is not None else []


def parse_pob_progression(xml_text):
    """Like parse_pob_xml(prefer='largest') but also derives, by scanning every
    variant set in order, the earliest character level at which each gem and
    each equipped slot first appears. Returns the largest-variant structure plus
    ``gem_levels`` ({gem_name_lower: level}) and ``item_levels`` ({slot: level}).
    """
    base = parse_pob_xml(xml_text, prefer='largest')

    root = ET.fromstring(xml_text)
    skills_el = root.find('Skills')
    items_el = root.find('Items')
    skillsets = _sets_in_order(skills_el, 'SkillSet')
    itemsets = _sets_in_order(items_el, 'ItemSet')

    gem_levels = {}
    for i, ss in enumerate(skillsets):
        lvl = variant_start_level(ss.get('title'), i, len(skillsets))
        for grp in ss.findall('Skill'):
            for g in grp.findall('Gem'):
                nm = g.get('nameSpec')
                if nm and g.get('enabled', 'true').lower() == 'true':
                    key = nm.lower()
                    if key not in gem_levels or lvl < gem_levels[key]:
                        gem_levels[key] = lvl

    item_levels = {}
    for i, iset in enumerate(itemsets):
        lvl = variant_start_level(iset.get('title'), i, len(itemsets))
        for slot in iset.findall('Slot'):
            nm = slot.get('name')
            if nm and slot.get('itemId'):
                if nm not in item_levels or lvl < item_levels[nm]:
                    item_levels[nm] = lvl

    base['gem_levels'] = gem_levels
    base['item_levels'] = item_levels
    return base


# -- assembly --------------------------------------------------------------

def _ascendancy_internal_id(name):
    for cls in CLASSES.values():
        for a in cls['ascendancies']:
            if a['name'].lower() == (name or '').lower():
                return a['internalId']
    return None


def _item_first_line(text, prefix='Rarity:'):
    if not text:
        return None
    for line in text.splitlines():
        s = line.strip()
        if s:
            return s if s.startswith(prefix) else None
    return None


def _item_name_and_unique(text):
    if not text:
        return None, False
    lines = [l for l in text.splitlines() if l.strip()]
    if not lines or not lines[0].lower().startswith('rarity:'):
        return None, False
    is_unique = lines[0].split(':', 1)[1].strip().lower() == 'unique'
    name = lines[1].strip() if len(lines) > 1 else None
    return name, is_unique


_ITEM_TRAILERS = ('corrupted', 'mirrored', 'fractured', 'split',
                  'synthesised', 'note:', 'crafted:', 'implicit')


def item_additional_text(text):
    """Render a PoB item as Mobalytics' .build `additional_text`.

    Format: a header line (the unique name for uniques, else the base type)
    followed by numbered explicit mod lines, e.g.::

        Withered Wand
        1. 44% increased Spell Damage
        2. +1 to Level of all Chaos Spell Skills

    Returns None when the text isn't a parseable item.
    """
    if not text:
        return None
    raw = [l.strip() for l in text.splitlines()]
    nonempty = [l for l in raw if l]
    if not nonempty or not nonempty[0].lower().startswith('rarity:'):
        return None
    rarity = nonempty[0].split(':', 1)[1].strip().lower()
    name = nonempty[1] if len(nonempty) > 1 else ''
    base = nonempty[2] if len(nonempty) > 2 else name
    header = name if rarity == 'unique' else base

    # Explicit mods follow the "Implicits: N" line (after skipping N implicits),
    # and run until the next separator / trailer block.
    mods = []
    impl_idx = None
    n_impl = 0
    for i, l in enumerate(raw):
        if l.lower().startswith('implicits:'):
            impl_idx = i
            try:
                n_impl = int(l.split(':', 1)[1].strip())
            except ValueError:
                n_impl = 0
            break
    if impl_idx is not None:
        j = impl_idx + 1 + n_impl
        while j < len(raw):
            l = raw[j]
            if not l:
                if mods:
                    break
                j += 1
                continue
            low = l.lower()
            if low.startswith('---') or low.startswith(_ITEM_TRAILERS):
                break
            mods.append(l)
            j += 1

    out = header
    for i, m in enumerate(mods, 1):
        out += f'\n{i}. {m}'
    return out


def build_dotbuild(parsed, *, pob=None, node_id_map=None, name=None,
                    description=None, author=None, source_url=None):
    """Construct the .build JSON dict from a parsed PoB XML."""
    node_id_map = node_id_map or {}
    gem_meta = _gem_name_to_meta(pob)          # name_lower -> {'id', 'tier'}
    req_curve = _gem_req_curve(pob)

    asc_id = parsed.get('ascendancy_id')
    if asc_id is None:
        asc_id = _ascendancy_internal_id(parsed['ascend_name'])
    full_lvl = [1, 100]
    gem_levels = parsed.get('gem_levels') or {}
    item_levels = parsed.get('item_levels') or {}

    by_id = _gem_catalog(pob)[1]
    resolver = getattr(pob, 'resolve_gem', None)

    def _gem_metadata(name, identity=None, *, support=False):
        metadata = by_id.get(identity)
        if metadata is None and resolver:
            ref = resolver(identity, name=name, support=support)
            if ref and ref.game_id:
                metadata = by_id.get(ref.game_id)
        if metadata is None and not identity:
            metadata = gem_meta.get((name or '').casefold())
        if not metadata:
            if pob:
                warnings.warn(f'Build Planner: unresolved gem {name!r}'
                              + (f' ({identity})' if identity else '') +
                              '; recommendation omitted')
            return None
        # Actual Meta-category gems are outside the documented format.
        # Do not discard every active gem tagged Meta: ordinary active
        # gems may also be nested in support lists (supported since 0.5.3).
        if (not support and metadata.get('type') == 'Support'
                or metadata.get('type') == 'Meta'):
            warnings.warn(f'Build Planner: unsupported gem recommendation {name!r}; '
                          'omitted from .build, retained in PoB')
            return None
        return metadata

    def _gem_interval(name, metadata, *, support=False, parent_start=1):
        key = (name or '').lower()
        # For active gems, Tier is a minimum gem level. For supports, Tier
        # describes the uncut support gem needed, not a character-level
        # requirement. Let the game decide which ranks can be obtained.
        tier = metadata.get('tier', 0)
        tier_lvl = 1 if support else tier_to_level(tier, req_curve)
        variant_lvl = gem_levels.get(key, 1)
        return [max(tier_lvl, variant_lvl, parent_start, 1), 100]
    doc = {'name': name or parsed['class_name'] or 'Build'}
    if author:
        doc['author'] = author
    desc_parts = []
    if description:
        desc_parts.append(description)
    if source_url:
        desc_parts.append(source_url)
    if desc_parts:
        doc['description'] = '\n'.join(desc_parts)
    if asc_id:
        doc['ascendancy'] = asc_id

    # Weapon modes and author text match PoB's native BuildExportPoE2 format.
    # An omitted weapon_set means a common allocation (mode zero).
    passives = []
    weapon_sets = parsed.get('weapon_sets') or {}
    node_notes = parsed.get('node_notes') or {}
    attributes = parsed.get('attributes') or {}
    missing = [nid for nid in parsed['node_ids'] if nid not in node_id_map]
    if missing and node_id_map:
        warnings.warn('Build Planner: passive IDs absent from cached GGG tree: '
                      + ', '.join(missing) + '; refresh tree data or review the source guide')
    for nid in parsed['node_ids']:
        sid = node_id_map.get(nid)
        if not sid:
            continue
        passive = {'id': sid}
        mode = weapon_sets.get(nid, 0)
        if mode:
            passive['weapon_set'] = mode
        note = safe_hint((node_notes.get(nid) or '').strip())
        attribute = attributes.get(nid)
        if attribute:
            hint = f'Allocate {attribute}'
            # Preserve both the recommended attribute and an explicit guide note.
            if note and note != hint:
                # The game's RGB markup also makes PoB's .build importer
                # select the right attribute even if the note mentions another.
                colour = {'Strength': '200, 103, 110',
                          'Dexterity': '134, 189, 163',
                          'Intelligence': '162, 207, 251'}.get(attribute)
                if colour:
                    hint = '<rgb(' + colour + ')>{' + hint + '}'
                note = hint + '\n' + note
            else:
                note = hint
        if note:
            passive['additional_text'] = note
        passives.append(passive)
    if passives:
        doc['passives'] = passives

    # Retain inferred level intervals and per-instance author notes.
    skills = []
    for grp in parsed['skill_groups']:
        gems = grp['gems']
        if not gems:
            continue
        identities = grp.get('gem_identities') or []
        def metadata_for(index):
            identity = identities[index] if index < len(identities) else None
            return _gem_metadata(gems[index], identity, support=index > 0)

        main = metadata_for(0)
        if not main:
            continue
        notes = grp.get('gem_notes') or []
        def _gem_entry(index, metadata, parent_start=1):
            value = {'id': metadata['id'], 'level_interval': _gem_interval(
                gems[index], metadata, support=index > 0, parent_start=parent_start)}
            if index < len(notes) and notes[index]:
                value['additional_text'] = safe_hint(notes[index])
            return value

        entry = _gem_entry(0, main)
        parent_start = entry['level_interval'][0]
        supports = {}
        alternatives = []
        lower_ranks = getattr(pob, 'lower_support_ranks', None)
        for index, nm in enumerate(gems[1:], 1):
            metadata = metadata_for(index)
            if not metadata:
                continue
            gid = metadata['id']
            recommended = _gem_entry(index, metadata, parent_start)
            # Explicit recommendations win over inferred alternatives.
            if gid not in supports:
                supports[gid] = recommended
            else:
                existing = supports[gid]
                existing['level_interval'][0] = min(
                    existing['level_interval'][0], recommended['level_interval'][0])
                if recommended.get('additional_text') and not existing.get('additional_text'):
                    existing['additional_text'] = recommended['additional_text']
            if lower_ranks is not None:
                for alternative in lower_ranks(metadata.get('name', nm), gid):
                    alternatives.append({
                        'id': alternative.game_id,
                        'level_interval': list(recommended['level_interval']),
                        'additional_text': 'Lower-rank alternative.',
                    })
        for alternative in alternatives:
            gid = alternative['id']
            if gid in supports:
                # Keep the authored recommendation/notes, while allowing
                # the lower rank for the entire interval in which it is useful.
                supports[gid]['level_interval'][0] = min(
                    supports[gid]['level_interval'][0], alternative['level_interval'][0])
            else:
                supports[gid] = alternative
        if supports:
            entry['support_skills'] = list(supports.values())
        skills.append(entry)
    if skills:
        doc['skills'] = skills

    # Inventory: {"inventory_id", "additional_text", "level_interval", slot_x/y}.
    inventory_slots = []
    for pob_slot, inv_id, slot_x in SLOT_INVENTORY_ID:
        iid = parsed['slot_map'].get(pob_slot)
        if not iid:
            continue
        item_text = parsed['items_by_id'].get(iid)
        add_text = item_additional_text(item_text)
        if add_text is None:
            continue
        ilvl = item_levels.get(pob_slot)
        inventory_slots.append({
            'additional_text': safe_hint(add_text),
            'inventory_id': inv_id,
            'level_interval': [ilvl, 100] if ilvl else list(full_lvl),
            'slot_x': slot_x,
            'slot_y': 0,
        })
    if inventory_slots:
        doc['inventory_slots'] = inventory_slots

    return doc


# -- I/O -------------------------------------------------------------------

def find_buildplanner_dir(explicit=None):
    """Return PoE2's BuildPlanner directory (does not create it)."""
    if explicit:
        return explicit
    return os.path.join(os.path.expanduser('~'), 'Documents', 'My Games',
                        'Path of Exile 2', 'BuildPlanner')


def safe_filename(s):
    """Make a string safe to use as a filename across platforms."""
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', (s or '').strip())
    return s[:120] or 'build'


def write_buildfile(doc, out_dir, filename):
    """Write a .build JSON to ``out_dir/filename``. Returns the full path."""
    validate_build_document(doc)
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, filename)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(doc, f, indent=2)
    return path
