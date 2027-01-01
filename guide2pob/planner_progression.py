"""Guide-aware, level-based in-game Build Planner exports.

Keep provider-specific route detection separate from the interval renderer.
PoB XML is unchanged: it supplies the exact tree, skill and item selections.
Character levels are estimates, not a simulation of campaign quest completion.
"""
from collections import Counter, deque
from dataclasses import dataclass, field
import json
import re
import warnings
import xml.etree.ElementTree as ET

from .buildfile import (ACT_START_LEVEL, build_dotbuild, parse_pob_xml,
                        _target_set_index)
from .convert import _slug_ids
from .convert_maxroll import _grouped_history, _tree_progression


@dataclass
class Route:
    label: str
    trees: list = field(default_factory=list)
    skills: list = field(default_factory=list)
    items: list = field(default_factory=list)
    priorities: dict = field(default_factory=dict)
    group_priorities: dict = field(default_factory=dict)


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

    def _connected(self, roots, allowed):
        """Flood only through nodes that are already allocated."""
        seen = set(roots)
        queue = deque(sorted(roots))
        while queue:
            node = queue.popleft()
            for neighbor in sorted(self.edges.get(node, set()) & allowed):
                if neighbor not in seen:
                    seen.add(neighbor)
                    queue.append(neighbor)
        return seen

    def ascendancy_roots(self, ascendancy):
        return {nid for nid, node in self.nodes.items()
                if node.get('isAscendancyStart')
                and (node.get('ascendancyId') or node.get('ascendancyName')) == ascendancy}

    def ordered_paths(self, class_name, selected, retained, priorities):
        """Order common passives without traversing ascendancy or other starts."""
        selected = {n for n in selected if not self.is_free(n)
                    and not self.is_ascendancy(n)}
        return self._ordered_group(self.roots(class_name), selected, retained, priorities)

    def _ordered_group(self, roots, selected, retained, priorities, *, base=()):
        """Return (new-node order, immediate reconnect count), or None.

        A weapon-set route may traverse the guide's allocated common tree;
        an ascendancy route instead starts at its own ascendancy root.
        Never infer paths through unselected nodes or unsupported unlocks.
        """
        if not roots or not priorities or not selected.issubset(self.nodes):
            return None
        if any(self.nodes[n].get('unlockConstraint')
               or self.nodes[n].get('isBlighted')
               or self.nodes[n].get('isMastery')
               for n in selected):
            return None
        selected = {n for n in selected if not self.is_free(n)}
        base = set(base)
        connected = self._connected(roots, base)
        if not base.issubset(connected):
            return None
        allowed = selected | connected
        retained = retained & selected
        connected = self._connected(connected, retained)
        targets = list(dict.fromkeys(n for n in priorities if n in selected))
        if not targets:
            return None
        order = []
        rank = {nid: i for i, nid in enumerate(targets)}

        def connect(target):
            nonlocal connected
            if target in connected:
                return True
            # Prefer source ordering when equally short paths exist.
            queue = deque(sorted(connected))
            previous = {n: None for n in connected}
            while queue and target not in previous:
                node = queue.popleft()
                neighbors = self.edges.get(node, set()) & allowed
                for neighbor in sorted(neighbors,
                                       key=lambda n: (rank.get(n, len(rank)), n)):
                    if neighbor not in previous:
                        previous[neighbor] = node
                        queue.append(neighbor)
            if target not in previous:
                return False
            path = []
            node = target
            while node not in connected:
                path.append(node)
                node = previous[node]
            for node in reversed(path):
                connected.add(node)
                if node not in retained:
                    order.append(node)
            # Reaching one retained node can reconnect its entire branch.
            connected = self._connected(connected, retained)
            return True

        for target in sorted(retained):
            if not connect(target):
                return None
        immediate = len(order)
        for target in targets + sorted(selected):
            if not connect(target):
                return None
        return order, immediate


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


def _campaign_stage(title):
    """Recognize explicit campaign stages, not arbitrary increasing labels.

    The low-overlap exception requires adjacent acts or contiguous explicit
    level ranges. Do not use generic names like "Leveling" as evidence of
    an authored respec between sequential stages.
    """
    title = (title or '').strip().lower()
    match = re.fullmatch(r'act\s*(\d+)\s*\+?', title)
    if match:
        act = int(match.group(1))
        if act in ACT_START_LEVEL:
            return ('act', act, act)
    match = re.match(r'^(\d{1,3})\s*(?:[-–]\s*(\d{1,3})\b|\+)', title)
    if match:
        start = int(match.group(1))
        end = int(match.group(2)) if match.group(2) else None
        if 1 <= start < 65 and (end is None or start <= end <= 100):
            return ('level', start, end)
    return None


def _sequential_campaign(previous, current, counts):
    if not previous or not current or previous[0] != current[0]:
        return False
    if counts[previous[:2]] != 1 or counts[current[:2]] != 1:
        return False
    kind, start, end = previous
    following = current[1]
    if kind == 'act':
        return following == start + 1
    return (end is not None and following > start
            and following in (end, end + 1))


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
    markers = [_campaign_stage(spec.get('title')) for spec in specs]
    stage_counts = Counter(marker[:2] for marker in markers if marker)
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
            explicit = (stage is not None and previous['stage'] is not None
                        and stage > previous['stage'])
            # Explicit consecutive campaign stages can include a substantial
            # respec (e.g. changing from a starter tree to a main skill).
            # Require unambiguous stage labels, compatible classes and a
            # growing point budget. Unlabelled or ambiguous alternatives
            # still need the original 70% overlap.
            sequential = _sequential_campaign(previous['marker'],
                                              markers[index], stage_counts)
            overlap = bool(older) and len(allocated & older) / len(older) >= .7
            follows = (growth > 0 and bool(older) and bool(allocated)
                       and (sequential or overlap)
                       and (explicit or growth >= max(4, previous['common_count'] * .15))
                       and _compatible_class(previous['sig'], sig))
        if not follows:
            route = Route(title)
            routes.append(route)
            start = 1
        else:
            if len(route.trees) == 1:
                route.label = ('Campaign' if len(routes) == 1 else
                               route.label + ' progression')
            start = _next_level(route.trees[-1][0], previous['budget'],
                                stage if stage is not None and stage > route.trees[-1][0] else None)
        for track in (route.trees, route.skills, route.items):
            _append_checkpoint(track, start, index)
        if not static:
            route.priorities[index] = _slug_ids(
                entry.get('slug') for entry in main.get('priorityList') or []
                if isinstance(entry, dict))
            route.group_priorities[index] = {
                group: _slug_ids(entry.get('slug')
                                 for entry in (tree.get(key) or {}).get('priorityList') or []
                                 if isinstance(entry, dict))
                for group, key in (('ascendancy', 'ascendancyTree'),
                                   (1, 'set1Tree'), (2, 'set2Tree'), (3, 'set3Tree'))
            }
        previous = dict(allocated=allocated, common_count=len(common),
                        budget=budget, stage=stage, marker=markers[index],
                        sig=sig, static=static)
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
    for index, (_, history, variant) in enumerate(progression):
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
        if _grouped_history(variant.get('history')):
            # Cumulative snapshots preserve the source's insertion order.
            # Connectivity resolves travel paths within each allocation batch;
            # earlier batches remain earlier even when a route later branches.
            route.priorities[index] = [
                str(node['id'] if isinstance(node, dict) else node)
                for node in history
            ]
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
    retained = {}
    active_steps = {}
    next_step = Counter()
    unordered = 0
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
            step_notes = {}
            if position == 0:
                # Each point pool has its own sequence. Keep numbering stable
                # across checkpoints; changing weapon modes or refunding a
                # node removes its old number and assigns a fresh one later.
                groups = {}
                for nid in parsed['node_ids']:
                    if graph.is_free(nid):
                        continue
                    is_asc = (graph.is_ascendancy(nid)
                              or (pob and hasattr(pob, 'ascendancy_of_node')
                                  and pob.ascendancy_of_node(nid)))
                    group = 'ascendancy' if is_asc else parsed['weapon_sets'].get(nid, 0)
                    groups.setdefault(group, set()).add(nid)
                active_steps = {(group, nid): step
                                for (group, nid), step in active_steps.items()
                                if nid in groups.get(group, set())}
                if index in route.priorities:
                    priorities = route.priorities[index]
                    for group, selected in groups.items():
                        previous = retained.get(group, set()) & selected
                        explicit = route.group_priorities.get(index, {}).get(group, [])
                        targets = list(dict.fromkeys(explicit + priorities))
                        if group != 0:
                            # Mobalytics often places weapon-set notables in
                            # the main priority list. If no target belongs to
                            # this pool, use the provider's selected-node
                            # order as a tie-break for connected traversal.
                            targets += [nid for nid in parsed['node_ids']
                                        if nid in selected and nid not in targets]
                        if group == 0:
                            plan = graph.ordered_paths(parsed['class_name'],
                                                       selected, previous, targets)
                        elif group == 'ascendancy':
                            plan = graph._ordered_group(
                                graph.ascendancy_roots(specs[index].get('ascendancyInternalId')),
                                selected, previous, targets)
                        else:
                            plan = graph._ordered_group(
                                graph.roots(parsed['class_name']), selected,
                                previous, targets, base=groups.get(0, set()))
                        if plan is not None:
                            order, immediate = plan
                            points = len(previous)
                            for i, nid in enumerate(order):
                                points += 1
                                next_step[group] += 1
                                active_steps[group, nid] = next_step[group]
                                sid = node_id_map.get(nid)
                                if sid and group == 0:
                                    starts[sid] = (start if i < immediate else
                                                   min(end, max(start, estimate_level(points))))
                        elif targets and selected - previous:
                            unordered += 1
                step_notes = {node_id_map[nid]: step
                              for (_, nid), step in active_steps.items()
                              if node_id_map.get(nid)}
                retained = groups
            occurrences = {}
            for entry in snapshot.get(section, []):
                clipped = _clip(entry, starts.get(entry.get('id'), start), end)
                if clipped is None:
                    continue
                step = step_notes.get(entry.get('id'))
                if step is not None:
                    # The bare number is the only generated priority label
                    # for this node. Preserve authored text/attribute hints,
                    # but remove redundant provider ranking headers.
                    note = '\n'.join(line for line in clipped.get('additional_text', '').splitlines()
                                     if not re.fullmatch(
                                         r'(?:Passive|Ascendancy|Weapon set [123]) priority \d+',
                                         line)).strip()
                    clipped['additional_text'] = f'{step}\n{note}' if note else str(step)
                key = _key(clipped, 'level_interval', 'support_skills')
                count = occurrences.get(key, 0)
                occurrences[key] = count + 1
                intervals.add(clipped, skill=position == 1, occurrence=count)
        if intervals.entries:
            doc[section] = intervals.entries
    if unordered:
        warnings.warn(f'{route.label}: could not infer a connected allocation order '
                      f'for {unordered} passive checkpoint(s); using grouped recommendations')
    return doc


def _pool_label(mode):
    if mode == 'ascendancy':
        return 'ascendancy'
    if mode == 0:
        return 'general'
    if mode is None:
        return ''
    return f'Weapon Set {mode}'


def _refund_hint(entry, instruction):
    """Insert the warning immediately below a generated allocation number."""
    warning = '<red>{' + instruction + '}'
    note = entry.get('additional_text', '')
    first, _, rest = note.partition('\n')
    if first.isdigit():
        entry['additional_text'] = '\n'.join(part for part in
                                             (first, warning, rest) if part)
    else:
        entry['additional_text'] = '\n'.join(part for part in
                                             (warning, note) if part)


def _respec_summary(level, changes):
    """List affected passives by action and point pool, with readable names."""
    groups = {}
    for old_pool, new_mode, node_name in changes:
        groups.setdefault((old_pool, new_mode), []).append(node_name)
    lines = [f'Respec at level {level}:']
    for (old_pool, new_mode), names in groups.items():
        count = len(names)
        pool = _pool_label(old_pool)
        points = f'{count} {pool + " " if pool else ""}passive'
        if count != 1:
            points += 's'
        if new_mode is None:
            action = f'Refund {points}'
        else:
            target = ('general passive points' if new_mode == 0
                      else _pool_label(new_mode))
            action = f'Reallocate {points} to {target}'
        counts = Counter(names)
        listing = ', '.join(name if counts[name] == 1 else f'{name} ({counts[name]})'
                            for name in sorted(counts, key=lambda s: (s.casefold(), s)))
        lines.append(f'{action}: {listing}')
    return '\n'.join(lines)


def annotate_refunds(route, doc, *, graph, node_id_map, pob=None):
    """Describe explicit refunds and mode changes without altering allocations.

    Compare the old checkpoint's active passives with the complete target
    of the next checkpoint, not its first level: newly allocated common
    nodes can have staggered starts. Warn throughout the outgoing
    continuous allocation, even if its authored note changed. A refund
    gap starts a new tenure. Only transitions within this route count;
    separate endgame alternatives are never treated as a planned respec.
    """
    windows = list(_windows(route.trees))
    if len(windows) < 2 or not doc.get('passives'):
        return doc, {}
    result = dict(doc, passives=[dict(entry) for entry in doc['passives']])
    by_id = {}
    for entry in result['passives']:
        by_id.setdefault(entry['id'], []).append(entry)
    for entries in by_id.values():
        entries.sort(key=lambda entry: entry['level_interval'])
    node_ids = {sid: nid for nid, sid in node_id_map.items()}
    summaries = {}
    for start, end, _ in windows[1:]:
        changes = []
        for sid, entries in by_id.items():
            nid = node_ids.get(sid)
            if graph.is_free(nid):
                continue
            outgoing = next((entry for entry in entries
                             if entry['level_interval'][0] <= start - 1 <=
                             entry['level_interval'][1]), None)
            if outgoing is None:
                continue
            old_mode = outgoing.get('weapon_set', 0)
            incoming = next((entry for entry in entries
                             if entry['level_interval'][0] <= end and
                             entry['level_interval'][1] >= start), None)
            if incoming is not None:
                new_mode = incoming.get('weapon_set', 0)
                if old_mode == new_mode:
                    continue
                target = ('general passive points' if new_mode == 0
                          else _pool_label(new_mode))
                instruction = f'Reallocate to {target} at level {start}'
            else:
                new_mode = None
                instruction = f'Refund at level {start}'

            # Include only the outgoing continuous tenure. Earlier
            # refund/reallocation cycles get their own warnings.
            cursor = start - 1
            for entry in reversed(entries):
                first, last = entry['level_interval']
                if first > cursor:
                    continue
                if last != cursor or entry.get('weapon_set', 0) != old_mode:
                    break
                _refund_hint(entry, instruction)
                cursor = first - 1

            node = graph.nodes.get(nid, {})
            asc = graph.is_ascendancy(nid)
            if not asc and nid is not None and pob and hasattr(pob, 'ascendancy_of_node'):
                asc = bool(pob.ascendancy_of_node(nid))
            # Without tree metadata, an unqualified passive is safer than
            # calling an unknown ascendancy node a general passive.
            old_pool = ('ascendancy' if asc else old_mode
                        if old_mode or node else None)
            changes.append((old_pool, new_mode, node.get('name') or sid))
        if changes:
            summaries[start] = _respec_summary(start, changes)
    return result, summaries


def _with_respec_summaries(doc, summaries, start, end):
    """Keep descriptions actionable after expired tooltips disappear."""
    notes = [summary for level, summary in sorted((summaries or {}).items())
             if start <= level <= end]
    if not notes:
        return doc
    description = '\n\n'.join(part for part in
                              [doc.get('description', ''), *notes] if part)
    return dict(doc, description=description)


def _clip_document(doc, start, end):
    """Copy recommendations valid in this stage, including nested supports.

    Clip the already-rendered route instead of rendering a different tree.
    This keeps connected allocation timing, priority numbers, authored
    notes, independent skill/gear tracks and refunds exactly as before.
    """
    result = dict(doc)
    for section in ('passives', 'skills', 'inventory_slots'):
        entries = []
        for entry in doc.get(section, []):
            clipped = _clip(entry, start, end)
            if clipped is None:
                continue
            if section == 'skills':
                supports = []
                first, last = clipped['level_interval']
                for support in entry.get('support_skills', []):
                    sub = _clip(support, first, last)
                    if sub is not None:
                        supports.append(sub)
                clipped.pop('support_skills', None)
                if supports:
                    clipped['support_skills'] = supports
            entries.append(clipped)
        if entries:
            result[section] = entries
        else:
            result.pop(section, None)
    return result


def split_weapon_mode_conflicts(route, doc, *, name=None, respecs=None):
    """Partition a rendered route at the fewest conflicting tree checkpoints.

    Live-game tests demonstrated that the first entry for a passive ID
    determines its weapon-set mode even outside its level interval.
    Therefore a single .build must never contain multiple allocation
    modes for one ID, even if the earlier allocation expired or was
    refunded for several checkpoints. Adding previously unseen weapon
    nodes or refunding/reallocating a node in the same mode is safe here.
    Detect conflicts using actual exported IDs, not provider labels.
    """
    boundaries = [1]
    seen = {}
    passives = doc.get('passives', [])
    for start, end, _ in _windows(route.trees):
        current = {}
        for entry in passives:
            first, last = entry['level_interval']
            if first > end or last < start:
                continue
            sid = entry['id']
            mode = entry.get('weapon_set', 0)
            if sid in current and current[sid] != mode:
                raise ValueError(f'{route.label}: passive {sid!r} has conflicting '
                                 f'weapon modes within checkpoint starting at level {start}')
            current[sid] = mode
        if any(sid in seen and seen[sid] != mode for sid, mode in current.items()):
            boundaries.append(start)
            seen = {}
        seen.update(current)

    if len(boundaries) == 1:
        return [(route.label, _with_respec_summaries(doc, respecs, 1, 100))]

    result = []
    for start, next_start in zip(boundaries, boundaries[1:] + [101]):
        end = next_start - 1
        suffix = f'{start}+' if end == 100 else f'{start}-{end}'
        label = f'{route.label} {suffix}'
        clipped = _clip_document(doc, start, end)
        clipped['name'] = (f'{name} - {label}' if name else
                           f'{doc["name"]} {suffix}')
        result.append((label, _with_respec_summaries(clipped, respecs, start, end)))
    return result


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
    documents = []
    for route in routes:
        doc = render_route(
            xml, route, graph=graph, pob=pob, node_id_map=node_id_map,
            name=f'{name} - {route.label}' if name and route.label else name,
            source_url=source_url)
        doc, respecs = annotate_refunds(route, doc, graph=graph,
                                        node_id_map=node_id_map, pob=pob)
        documents.extend(split_weapon_mode_conflicts(route, doc, name=name,
                                                     respecs=respecs))
    return documents
