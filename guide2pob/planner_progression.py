"""Guide-aware, level-based in-game Build Planner exports.

Keep provider-specific route detection separate from the interval renderer.
PoB XML is unchanged: it supplies the exact tree, skill and item selections.
Character levels are estimates, not a simulation of campaign quest completion.
"""
from collections import deque
from dataclasses import dataclass, field
import json
import re
import xml.etree.ElementTree as ET

from .buildfile import (ACT_START_LEVEL, build_dotbuild, parse_pob_xml,
                        _target_set_index)
from .convert import _slug_ids
from .convert_maxroll import _tree_progression


@dataclass
class Route:
    label: str
    trees: list = field(default_factory=list)
    skills: list = field(default_factory=list)
    items: list = field(default_factory=list)
    priorities: dict = field(default_factory=dict)


# Four quest points per completed act. Treat these as available at the
# following act's approximate start, rather than promising exact quest timing.
_QUEST_MILESTONES = (12, 22, 33, 40, 50, 65)


def estimate_level(points):
    """Estimate a level for a main-tree point budget, excluding ascendancy."""
    for level in range(1, 101):
        quest_points = 4 * sum(level >= x for x in _QUEST_MILESTONES)
        if level - 1 + quest_points >= points:
            return level
    return 100


class TreeGraph:
    """Numeric PoB IDs and connectivity from the cached GGG export."""

    def __init__(self, export=None):
        export = export or {}
        nodes = {str(k): v for k, v in (export.get('nodes') or {}).items()
                 if isinstance(v, dict)}
        ids = {k: str(v.get('skill') if v.get('skill') is not None else k)
               for k, v in nodes.items()}
        self.nodes = {ids[k]: v for k, v in nodes.items()}
        self.classes = export.get('classes') or []
        self.edges = {nid: set() for nid in self.nodes}
        for key, node in nodes.items():
            nid = ids[key]
            for link in list(node.get('out') or []) + list(node.get('in') or []):
                other = ids.get(str(link))
                if other is not None and other != nid:
                    self.edges[nid].add(other)
                    self.edges[other].add(nid)

    def is_free(self, nid):
        node = self.nodes.get(nid, {})
        return (node.get('classStartIndex') is not None
                or node.get('isAscendancyStart', False))

    def is_ascendancy(self, nid):
        node = self.nodes.get(nid, {})
        return bool(node.get('ascendancyId') or node.get('ascendancyName'))

    def roots(self, class_name):
        if not isinstance(self.classes, list):
            return set()
        indices = {i for i, cls in enumerate(self.classes)
                   if isinstance(cls, dict)
                   and str(cls.get('name', '')).casefold() == class_name.casefold()}
        out = set()
        for nid, node in self.nodes.items():
            starts = node.get('classStartIndex')
            if isinstance(starts, int):
                starts = [starts]
            if isinstance(starts, list) and indices.intersection(starts):
                out.add(nid)
        return out

    def ordered_paths(self, class_name, selected, retained, priorities):
        """Connect priority targets only inside the author's selected main tree.

        Return an ordered sequence of new nodes, or None if connectivity
        cannot be established. Do not infer paths through unselected nodes,
        other class starts, special unlocks or ascendancy/weapon-set trees.
        """
        roots = self.roots(class_name)
        if not roots or not priorities or not selected.issubset(self.nodes):
            return None
        if any(self.nodes[n].get('unlockConstraint')
               or self.nodes[n].get('isBlighted')
               or self.nodes[n].get('isMastery')
               for n in selected):
            return None
        selected = {n for n in selected if not self.is_free(n)}
        allowed = selected | roots
        retained = retained & selected
        connected = set(roots)
        queue = deque(sorted(roots))
        while queue:
            node = queue.popleft()
            for neighbor in sorted(self.edges.get(node, ()) & retained):
                if neighbor not in connected:
                    connected.add(neighbor)
                    queue.append(neighbor)
        if not retained.issubset(connected):
            return None

        order = []
        targets = list(dict.fromkeys(n for n in priorities if n in selected))
        if not targets:
            return None
        # First follow the author's priority targets, then connect any
        # remaining travel/small nodes deterministically.
        for target in targets + sorted(selected):
            if target in connected:
                continue
            queue = deque(sorted(connected))
            previous = {n: None for n in connected}
            while queue and target not in previous:
                node = queue.popleft()
                for neighbor in sorted(self.edges.get(node, ()) & allowed):
                    if neighbor not in previous:
                        previous[neighbor] = node
                        queue.append(neighbor)
            if target not in previous:
                return None
            path = []
            node = target
            while node not in connected:
                path.append(node)
                node = previous[node]
            for node in reversed(path):
                connected.add(node)
                order.append(node)
        return order


def _point_budget(parsed, graph, pob=None, ascendancy=()):
    common = 0
    sets = {}
    excluded = set(ascendancy)
    modes = parsed.get('weapon_sets') or {}
    for nid in parsed['node_ids']:
        if nid in excluded or graph.is_free(nid) or graph.is_ascendancy(nid):
            continue
        if pob and hasattr(pob, 'ascendancy_of_node') and pob.ascendancy_of_node(nid):
            continue
        mode = modes.get(nid, 0)
        if mode:
            sets[mode] = sets.get(mode, 0) + 1
        else:
            common += 1
    # Weapon-specific branches spend the same shared weapon-point budget.
    return common + max(sets.values(), default=0)


def _label_level(title):
    """Only recognize explicit stage labels; never spread unknown names."""
    title = (title or '').strip().lower()
    match = re.match(r'^act\s*(\d+)\b', title)
    if match:
        return ACT_START_LEVEL.get(int(match.group(1)))
    match = re.match(r'^(\d{1,3})\s*(?:[-–]\s*\d{1,3}\b|\+)', title)
    if match and 1 <= int(match.group(1)) <= 100:
        return int(match.group(1))
    if title in ('leveling', 'levelling', 'campaign'):
        return 1
    if re.search(r'\b(endgame|maps|pinnacle)\b', title):
        return 65
    return None


def _endgame(title, budget):
    return (budget > 88
            or (_label_level(title) == 65
                and not re.match(r'^act\s*\d+', title or '', re.I)))


def _next_level(previous, previous_budget, label=None):
    return min(100, max(previous + 1,
                        label if label is not None else estimate_level(previous_budget) + 1))


def _append_checkpoint(track, start, index):
    # A level range cannot represent two states at the same level.
    # In that case retain the last state, never emit inverted intervals.
    if track and track[-1][0] == start:
        track[-1] = (start, index)
    else:
        track.append((start, index))


def _tree_signature(spec):
    return spec.get('classId'), spec.get('ascendancyInternalId')


def _compatible_class(a, b):
    return a[0] == b[0] and (not a[1] or not b[1] or a[1] == b[1])


def mobalytics_routes(xml, variants, *, reorder, graph, pob=None):
    """Keep paired Mobalytics sets aligned; combine only plausible growth."""
    root = ET.fromstring(xml)
    specs = root.findall('./Tree/Spec')
    if len(specs) != len(variants):
        raise ValueError('Mobalytics tree/variant count mismatch')
    if len(root.findall('./Skills/SkillSet')) != len(specs) or \
            len(root.findall('./Items/ItemSet')) != len(specs):
        raise ValueError('Mobalytics paired set count mismatch')
    if reorder:
        # Match convert_merged's stable ordering exactly.
        variants = sorted(variants, key=lambda v: len(
            (v.get('passiveTree') or {}).get('mainTree', {}).get('selectedSlugs') or []))
    routes = []
    previous = None
    route = None
    for index, (spec, variant) in enumerate(zip(specs, variants)):
        tree = variant.get('passiveTree') or {}
        main = tree.get('mainTree') or {}
        common = set(_slug_ids(main.get('selectedSlugs')))
        asc = _slug_ids((tree.get('ascendancyTree') or {}).get('selectedSlugs'))
        # A guide can move an already allocated passive between common and
        # weapon-specific modes as its skills change. Compare node identity,
        # not allocation mode, when deciding if successive stages belong to
        # the same route. Ascendancy nodes are not evidence of main-tree growth.
        allocated = common.copy()
        for key in ('set1Tree', 'set2Tree', 'set3Tree'):
            allocated.update(_slug_ids((tree.get(key) or {}).get('selectedSlugs')))
        allocated.difference_update(asc)
        parsed = parse_pob_xml(xml, selection=(index, None, None))
        budget = _point_budget(parsed, graph, pob, asc)
        title = spec.get('title') or f'Variant {index + 1}'
        stage = _label_level(title)
        static = _endgame(title, budget)
        sig = _tree_signature(spec)
        follows = False
        if previous and not static and not previous['static']:
            older = previous['allocated']
            growth = budget - previous['budget']
            # Overlap is necessary even for explicitly numbered acts.
            # For unlabelled variants also require substantial budget growth.
            explicit = (stage is not None and previous['stage'] is not None
                        and stage > previous['stage'])
            follows = (bool(older) and len(allocated & older) / len(older) >= .7
                       and growth > 0
                       and (explicit or growth >= max(4, previous['common_count'] * .15))
                       and _compatible_class(previous['sig'], sig))
        if not follows:
            route = Route(title)
            routes.append(route)
            start = 1
        else:
            route.label = 'Campaign' if len(routes) == 1 else route.label + ' progression'
            start = _next_level(route.trees[-1][0], previous['budget'],
                                stage if stage is not None and stage > route.trees[-1][0] else None)
        for track in (route.trees, route.skills, route.items):
            _append_checkpoint(track, start, index)
        if not static:
            route.priorities[index] = _slug_ids(
                entry.get('slug') for entry in main.get('priorityList') or []
                if isinstance(entry, dict))
        previous = dict(allocated=allocated, common_count=len(common),
                        budget=budget, stage=stage, sig=sig, static=static)
    return routes


def _independent_track(elements):
    if len(elements) <= 1:
        return [(1, 0)] if elements else []
    stages = [_label_level(e.get('title')) for e in elements]
    if any(x is None for x in stages) or stages != sorted(set(stages)):
        return None
    return [(stage, i) for i, stage in enumerate(stages)]


def maxroll_routes(xml, planner, *, reorder, graph, pob=None):
    """Never combine distinct Maxroll allocation routes.

    Skills and equipment are independent tracks, not passive checkpoint
    indices. Combine them only if their own chronology can be established.
    """
    root = ET.fromstring(xml)
    specs = root.findall('./Tree/Spec')
    skillsets = root.findall('./Skills/SkillSet')
    itemsets = root.findall('./Items/ItemSet')
    progression = _tree_progression(planner, progression_order=reorder)
    if len(specs) != len(progression):
        raise ValueError('Maxroll history/spec count mismatch')
    skills = _independent_track(skillsets)
    items = _independent_track(itemsets)
    routes = []
    previous_variant = None
    previous_budget = 0
    for index, (_, _, variant) in enumerate(progression):
        parsed = parse_pob_xml(xml, selection=(index, None, None))
        budget = _point_budget(parsed, graph, pob)
        if variant is not previous_variant:
            route = Route(variant.get('name') or f'Route {len(routes) + 1}')
            routes.append(route)
            start = 1
            previous_budget = 0
        else:
            start = _next_level(route.trees[-1][0], previous_budget)
        _append_checkpoint(route.trees, start, index)
        previous_budget = max(previous_budget, budget)
        previous_variant = variant
    for route in routes:
        spec = specs[route.trees[-1][1]]
        for elements, track, attr, tag in ((skillsets, skills, 'skills', 'Skill'),
                                           (itemsets, items, 'items', 'Slot')):
            if track is not None:
                if len(route.trees) == 1:
                    index = _target_set_index(elements, tag, spec)
                    setattr(route, attr, [(1, index)] if index is not None else [])
                else:
                    setattr(route, attr, list(track))
            else:
                # Exact title matches are safe; never use the last unrelated
                # set merely because it was listed last.
                matches = [i for i, e in enumerate(elements)
                           if e.get('title') == spec.get('title')]
                if len(matches) == 1:
                    setattr(route, attr, [(1, matches[0])])
    # Keep ambiguous independent alternatives available as their own static
    # recommendations rather than assigning them to unrelated passive routes.
    if skills is None:
        for i, element in enumerate(skillsets):
            routes.append(Route('Skills - ' + (element.get('title') or str(i + 1)),
                                skills=[(1, i)]))
    if items is None:
        for i, element in enumerate(itemsets):
            routes.append(Route('Equipment - ' + (element.get('title') or str(i + 1)),
                                items=[(1, i)]))
    return routes


def _windows(track):
    for i, (start, index) in enumerate(track):
        end = track[i + 1][0] - 1 if i + 1 < len(track) else 100
        yield start, end, index


def _clip(entry, start, end):
    first, last = entry.get('level_interval', (1, 100))
    first, last = max(first, start), min(last, end)
    if first > last:
        return None
    return dict(entry, level_interval=[first, last])


def _key(entry, *omit):
    return json.dumps({k: v for k, v in entry.items() if k not in omit},
                      sort_keys=True, ensure_ascii=False)


class _Intervals:
    """Coalesce adjacent equal recommendations, retaining gaps and changes."""

    def __init__(self):
        self.entries = []
        self.latest = {}

    def add(self, entry, *, skill=False, occurrence=0):
        interval = entry['level_interval']
        key = (_key(entry, 'level_interval', 'support_skills'), occurrence)
        previous = self.latest.get(key)
        if previous is not None and previous['level_interval'][1] + 1 == interval[0]:
            previous['level_interval'][1] = interval[1]
            if skill:
                self._supports(previous, entry)
            return
        new = dict(entry, level_interval=list(interval))
        if skill:
            new.pop('support_skills', None)
            self._supports(new, entry)
        self.entries.append(new)
        self.latest[key] = new

    @staticmethod
    def _supports(parent, entry):
        supports = parent.setdefault('support_skills', [])
        start, end = entry['level_interval']
        for support in entry.get('support_skills', []):
            clipped = _clip(support, start, end)
            if clipped is None:
                continue
            previous = next((s for s in reversed(supports)
                             if _key(s, 'level_interval') == _key(clipped, 'level_interval')), None)
            if previous is not None and previous['level_interval'][1] + 1 == clipped['level_interval'][0]:
                previous['level_interval'][1] = clipped['level_interval'][1]
            else:
                supports.append(clipped)
        if not supports:
            parent.pop('support_skills', None)


def render_route(xml, route, *, graph, pob=None, node_id_map=None,
                 name=None, source_url=None):
    """Render three independent tracks as inclusive recommendation intervals."""
    node_id_map = node_id_map or {}
    root = ET.fromstring(xml)
    specs = root.findall('./Tree/Spec')
    initial = parse_pob_xml(xml, selection=(None, None, None))
    doc = build_dotbuild(initial, name=name, source_url=source_url)
    if route.trees:
        # The selected route, not the merged XML's header, determines
        # the ascendancy when separate variants use different ascendancies.
        ascendancy = specs[route.trees[-1][1]].get('ascendancyInternalId')
        if ascendancy is not None:
            doc.pop('ascendancy', None)
            if ascendancy:
                doc['ascendancy'] = ascendancy
    retained = set()
    for attr, position, section in (('trees', 0, 'passives'),
                                    ('skills', 1, 'skills'),
                                    ('items', 2, 'inventory_slots')):
        intervals = _Intervals()
        for start, end, index in _windows(getattr(route, attr)):
            selection = [None, None, None]
            selection[position] = index
            parsed = parse_pob_xml(xml, selection=selection)
            snapshot = build_dotbuild(parsed, pob=pob, node_id_map=node_id_map)
            starts = {}
            if position == 0:
                selected = {nid for nid in parsed['node_ids']
                            if not graph.is_ascendancy(nid)
                            and not parsed['weapon_sets'].get(nid)}
                order = graph.ordered_paths(parsed['class_name'], selected, retained,
                                            route.priorities.get(index, []))
                if order is not None:
                    points = len({n for n in retained & selected if not graph.is_free(n)})
                    for nid in order:
                        points += 1
                        starts[node_id_map.get(nid)] = min(end, max(start, estimate_level(points)))
                retained = selected
            occurrences = {}
            for entry in snapshot.get(section, []):
                clipped = _clip(entry, starts.get(entry.get('id'), start), end)
                if clipped is None:
                    continue
                key = _key(clipped, 'level_interval', 'support_skills')
                count = occurrences.get(key, 0)
                occurrences[key] = count + 1
                intervals.add(clipped, skill=position == 1, occurrence=count)
        if intervals.entries:
            doc[section] = intervals.entries
    return doc


def guide_documents(xml, source, *, node_id_map, tree_export=None, pob=None,
                    name=None, source_url=None):
    provider, data, reorder = source
    graph = TreeGraph(tree_export)
    if provider == 'mobalytics':
        routes = mobalytics_routes(xml, data, reorder=reorder, graph=graph, pob=pob)
    elif provider == 'maxroll':
        routes = maxroll_routes(xml, data, reorder=reorder, graph=graph, pob=pob)
    else:
        raise ValueError(f'Unknown guide provider: {provider}')
    return [(route.label, render_route(
        xml, route, graph=graph, pob=pob, node_id_map=node_id_map,
        name=f'{name} - {route.label}' if name and route.label else name,
        source_url=source_url)) for route in routes]
