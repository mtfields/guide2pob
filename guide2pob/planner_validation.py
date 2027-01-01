"""Validate generated Build Planner documents against GGG's published format.

Source: https://www.pathofexile.com/developer/docs/game#buildplanner
Inventory coordinates additionally checked against PoB2's game-derived
InventorySlots.lua, commit fcd1c1804309f949c2f6d117757f3b172666729e.
This checks the documented contract, not the proprietary game parser.
"""
import re


# Independent of the producer's PoB slot-name translation.
_SINGLE_SLOTS = frozenset({
    'Weapon1', 'Weapon2', 'Weapon3', 'Offhand1', 'Offhand2', 'Offhand3',
    'Helm1', 'BodyArmour1', 'Gloves1', 'Boots1', 'Amulet1', 'Belt1',
    'Ring1', 'Ring2', 'Ring3',
})
_MARKUP_OPEN = re.compile(
    r'<(?:[rbiusml]|red|orange|yellow|green|blue|indigo|violet|black|white|'
    r'grey|bronze|silver|gold|unique|rgb\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}\s*\))>\{')


def safe_hint(text):
    """Keep supported markup; neutralize literal or malformed braces.

    PoB2's native exporter strips braces from raw modifiers. Here we
    preserve the text as parentheses when it is not valid game markup.
    """
    depth = 0
    i = 0
    while i < len(text):
        match = _MARKUP_OPEN.match(text, i)
        if match:
            depth += 1
            i = match.end()
            continue
        if text[i] == '{':
            break
        if text[i] == '}':
            depth -= 1
            if depth < 0:
                break
        i += 1
    if i == len(text) and depth == 0:
        return text
    return text.replace('{', '(').replace('}', ')')


def _fail(path, reason):
    raise ValueError(f'Invalid Build Planner {path}: {reason}')


def _object(value, path, allowed):
    if not isinstance(value, dict):
        _fail(path, 'expected object')
    extra = set(value) - allowed
    if extra:
        _fail(path, 'unknown fields: ' + ', '.join(sorted(extra)))


def _string(value, path):
    if not isinstance(value, str) or not value.strip():
        _fail(path, 'expected nonempty string')


def _optional_text(entry, path, fields):
    for key in fields:
        if key in entry and not isinstance(entry[key], str):
            _fail(f'{path}.{key}', 'expected string')
    if 'additional_text' in entry and safe_hint(entry['additional_text']) != entry['additional_text']:
        _fail(path + '.additional_text', 'unbalanced or unsupported markup')


def _level(value, path):
    if type(value) is not int or not 0 <= value <= 100:
        _fail(path, 'expected integer level in 0..100')
    return value


def _interval(entry, path):
    value = entry.get('level_interval', [0, 100])
    if type(value) is int:
        return (_level(value, path), value)
    if not isinstance(value, list) or len(value) != 2:
        _fail(path, 'expected a level or two-element level interval')
    start, end = (_level(n, path) for n in value)
    if start > end:
        _fail(path, 'inverted level interval')
    return start, end


def _array(entry, key, path):
    values = entry.get(key, [])
    if not isinstance(values, list):
        _fail(f'{path}.{key}', 'expected array')
    return values


def _entry(value, path, allowed):
    if isinstance(value, str):
        value = {'id': value}
    _object(value, path, allowed)
    _string(value.get('id'), path + '.id')
    _optional_text(value, path, {'additional_text'})
    return value, _interval(value, path + '.level_interval')


def _record_window(windows, key, interval, path):
    for first, last in windows.get(key, []):
        if interval[0] <= last and first <= interval[1]:
            _fail(path, f'overlapping level intervals for {key}')
    windows.setdefault(key, []).append(interval)


def tree_ascendancy_ids(export):
    """Use the class definitions as well as the node table.

    Alternate ascendancies (e.g. Abyssal Lich) can have a named ID in the
    class definition without their own ascendancyId on individual nodes.
    The class list is authoritative when present; partial/minimized tree
    exports may only provide node metadata.
    """
    if not isinstance(export, dict):
        return set()
    named = {asc['id']
             for cls in export.get('classes', [])
             if isinstance(cls, dict)
             for asc in cls.get('ascendancies', [])
             if isinstance(asc, dict) and asc.get('id') and asc.get('name')}
    if named:
        return named
    return {node['ascendancyId']
            for node in (export.get('nodes') or {}).values()
            if isinstance(node, dict) and node.get('ascendancyId')}


def validate_build_document(doc, *, ascendancies=None):
    """Reject malformed output before touching either destination or manifest.

    Disjoint intervals for one passive ID must use the same allocation
    mode: live-game tests showed mode lookup ignores the earlier entry's
    expired interval. Separate instances of an active skill may have
    different support groups, so do not deduplicate those.
    """
    _object(doc, 'build', {'name', 'author', 'link', 'description',
                           'ascendancy', 'passives', 'skills', 'inventory_slots'})
    _string(doc.get('name'), 'name')
    _optional_text(doc, 'build', {'author', 'link', 'description', 'ascendancy'})
    if 'ascendancy' in doc:
        _string(doc['ascendancy'], 'ascendancy')
        if ascendancies and doc['ascendancy'] not in ascendancies:
            _fail('ascendancy', f'{doc["ascendancy"]!r} absent from GGG tree export')

    windows = {}
    modes = {}
    for i, raw in enumerate(_array(doc, 'passives', 'build')):
        path = f'passives[{i}]'
        entry, interval = _entry(raw, path, {
            'id', 'level_interval', 'weapon_set', 'additional_text'})
        mode = entry.get('weapon_set', 0)
        # Public format v1 documents modes 0..2. A third mode exists in
        # recent game data/PoB, but loader compatibility is not documented.
        # Do not guess a representation or downgrade it to general points.
        if type(mode) is not int or not 0 <= mode <= 2:
            _fail(path + '.weapon_set', 'documented Build Planner modes are 0..2; '
                  'unsupported mode retained in PoB, not exported')
        _record_window(windows, entry['id'], interval, path)
        sid = entry['id']
        if sid in modes and modes[sid] != mode:
            _fail(path + '.weapon_set',
                  f'conflicting allocation modes for {sid!r}; split into separate builds')
        modes[sid] = mode

    for i, raw in enumerate(_array(doc, 'skills', 'build')):
        path = f'skills[{i}]'
        entry, interval = _entry(raw, path, {
            'id', 'level_interval', 'additional_text', 'support_skills'})
        windows = {}
        for j, raw_support in enumerate(_array(entry, 'support_skills', path)):
            support_path = f'{path}.support_skills[{j}]'
            support, sub_interval = _entry(raw_support, support_path, {
                'id', 'level_interval', 'additional_text'})
            # An omitted support range inherits its parent's range.
            if 'level_interval' not in support:
                sub_interval = interval
            if sub_interval[0] < interval[0] or sub_interval[1] > interval[1]:
                _fail(support_path, 'support interval outside parent skill interval')
            _record_window(windows, support['id'], sub_interval, support_path)

    windows = {}
    for i, entry in enumerate(_array(doc, 'inventory_slots', 'build')):
        path = f'inventory_slots[{i}]'
        _object(entry, path, {'inventory_id', 'slot_x', 'slot_y',
                              'level_interval', 'unique_name', 'additional_text'})
        inventory = entry.get('inventory_id')
        _string(inventory, path + '.inventory_id')
        _optional_text(entry, path, {'unique_name', 'additional_text'})
        x, y = entry.get('slot_x', 0), entry.get('slot_y', 0)
        if (type(x) is not int or type(y) is not int or y != 0
                or not (inventory == 'Flask1' and 0 <= x <= 7
                        or inventory in _SINGLE_SLOTS and x == 0)):
            _fail(path, f'unrecognized inventory/coordinates: {inventory!r} ({x}, {y})')
        _record_window(windows, (inventory, x, y),
                       _interval(entry, path + '.level_interval'), path)
