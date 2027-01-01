"""Optional Path of Building (PoE2) data integration.

When a Path of Building Community (PoE2) install is found, guide2pob uses its
data files to resolve accurate gem names, unique item base types, the current
passive-tree version, and ascendancy detection from passive node IDs.

Everything here degrades gracefully: with no install, conversion still works
with prettified gem-name guesses and no unique base lookup.
"""
import os
import re
import glob
from dataclasses import dataclass
from typing import Optional

# Common install locations; override with --pob-path or POB2_PATH env var.
_DEFAULT_PATHS = [
    os.path.expandvars(r'%APPDATA%\Path of Building Community (PoE2)'),
    os.path.expandvars(r'%PROGRAMFILES%\Path of Building Community (PoE2)'),
    os.path.expanduser('~/Library/Application Support/Path of Building Community (PoE2)'),
    os.path.expanduser('~/.local/share/Path of Building Community (PoE2)'),
    os.path.expanduser('~/.local/share/RustyPathOfBuilding2'),
    os.path.expanduser('~/.var/app/community.pathofbuilding.PathOfBuilding/data/RustyPathOfBuilding2'),
]


def find_install(explicit=None):
    """Return a valid PoB2 install path, or None."""
    for cand in [explicit, os.environ.get('POB2_PATH'), *_DEFAULT_PATHS]:
        if cand:
            cand = os.path.expanduser(os.path.expandvars(cand))
        if cand and os.path.isdir(cand) and os.path.isdir(os.path.join(cand, 'TreeData')):
            return cand
    return None


def find_exe(install=None):
    """Return the PoB2 executable path, or None."""
    base = install or find_install()
    if not base:
        return None
    for name in ('Path of Building-PoE2.exe', 'PathOfBuilding.exe',
                 'Path of Building.exe'):
        p = os.path.join(base, name)
        if os.path.isfile(p):
            return p
    return None


def find_builds_dir(explicit=None, *, install=None):
    """Return the PoB2 user builds directory, or None.

    An explicit directory or POB2_BUILDS_PATH takes precedence. Otherwise
    prefer the selected installation's userdata (including the Linux
    Flatpak) over generic Documents and Flatpak fallback paths. The
    Builds directory can also be found without an installed copy of PoB.
    """
    install = install or find_install()
    associated = (os.path.join(install, 'userdata',
                               'Path of Building (PoE2)', 'Builds')
                  if install else None)
    candidates = [
        explicit,
        os.environ.get('POB2_BUILDS_PATH'),
        associated,
        os.path.join(os.path.expanduser('~'), 'Documents',
                     'Path of Building (PoE2)', 'Builds'),
        os.path.join(os.path.expanduser('~'), 'Documents',
                     'Path of Building Community (PoE2)', 'Builds'),
        os.path.join(os.path.expanduser('~'), '.var', 'app',
                     'community.pathofbuilding.PathOfBuilding', 'data',
                     'RustyPathOfBuilding2', 'userdata',
                     'Path of Building (PoE2)', 'Builds'),
    ]
    for cand in candidates:
        if cand and os.path.isdir(cand):
            return cand
    return None


def _balanced(s, i):
    """s[i] is '{'; return index past the matching '}'."""
    depth = 0
    while i < len(s):
        if s[i] == '{':
            depth += 1
        elif s[i] == '}':
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return i


@dataclass(frozen=True)
class GemReference:
    """The identity fields written by desktop PoB's SkillsTab:Save."""
    name: str
    game_id: Optional[str]
    skill_id: Optional[str]
    variant_id: Optional[str]
    is_support: Optional[bool]


def _gem_id_key(value):
    # Normalize only lookup keys, never the authoritative value we export.
    return (value.casefold().replace('/items/gem/', '/items/gems/')
            .removeprefix('metadata/items/gems/'))


def _gem_name_key(value):
    # Mobalytics uses slugified names, including hyphenated Roman tiers.
    # Keep the tier, but ignore spacing, case and apostrophes.
    return re.sub(r'[^a-z0-9]', '', value.casefold())


def _add_gem_alias(index, key, reference):
    if key:
        index.setdefault(key, set()).add(reference)


class PoBData:
    """Lazily-loaded view over a Path of Building (PoE2) install."""

    def __init__(self, install_path):
        self.path = install_path
        self._gems = None
        self._gem_ids = None
        self._gem_names = None
        self._uniques = None
        self._tree_text = None
        self._tree_version = None

    # -- passive tree ----------------------------------------------------
    @property
    def tree_version(self):
        if self._tree_version is None:
            versions = []
            for d in glob.glob(os.path.join(self.path, 'TreeData', '*')):
                name = os.path.basename(d)
                if re.fullmatch(r'\d+_\d+', name):
                    versions.append(name)
            versions.sort(key=lambda v: tuple(int(x) for x in v.split('_')))
            self._tree_version = versions[-1] if versions else '0_4'
        return self._tree_version

    @property
    def _tree(self):
        if self._tree_text is None:
            f = os.path.join(self.path, 'TreeData', self.tree_version, 'tree.lua')
            self._tree_text = open(f, encoding='utf-8').read()
        return self._tree_text

    @property
    def passive_node_ids(self):
        """Numeric node keys from the installed passive tree."""
        if not hasattr(self, '_passive_node_ids'):
            self._passive_node_ids = set(re.findall(r'\[(\d+)\]\s*=\s*\{', self._tree))
        return self._passive_node_ids

    def ascendancy_of_node(self, node_id):
        """Return the ascendancy name for a passive node ID, or None."""
        anchor = '[%s]={' % node_id
        i = self._tree.find(anchor)
        if i < 0:
            return None
        block = self._tree[i:_balanced(self._tree, i + len(anchor) - 1)]
        m = re.search(r'ascendancyName="([^"]+)"', block)
        return m.group(1) if m else None

    @property
    def jewel_socket_nodes(self):
        """Set of node IDs (str) that accept jewels.

        Covers both plain Jewel Socket nodes (isJewelSocket=true) and
        notable nodes that contain a socket (containJewelSocket=true).
        """
        if not hasattr(self, '_jewel_socket_nodes'):
            result = set()
            tree = self._tree
            pattern = re.compile(r'(?:isJewelSocket|containJewelSocket)=true')
            for m in pattern.finditer(tree):
                # Scan back for the nearest enclosing [<digits>]={ entry.
                prefix = tree[max(0, m.start() - 2000):m.start()]
                last = None
                for id_m in re.finditer(r'\[(\d{4,})\]={', prefix):
                    last = id_m
                if last:
                    result.add(last.group(1))
            self._jewel_socket_nodes = result
        return self._jewel_socket_nodes

    # -- gems ------------------------------------------------------------
    def _load_gems(self):
        if self._gems is not None:
            return
        self._gems = {}
        self._gem_ids = {}
        self._gem_names = {}
        path = os.path.join(self.path, 'Data', 'Gems.lua')
        if not os.path.isfile(path):
            return
        with open(path, encoding='utf-8') as source:
            text = source.read()

        # Gems.lua is a generated Lua table. Its dictionary key is PoB's
        # internal identifier, not necessarily the game's metadata path.
        # Some legacy aliases repeat a key; Lua retains the last entry.
        entries = []
        current = {}
        for match in re.finditer(r'\["([^"]+)"\]\s*=\s*\{(.*?)\n\t\}', text, re.S):
            key, body = match.groups()
            fields = {}
            for field, value in re.findall(
                    r'\b(name|gameId|variantId|grantedEffectId|gemType)\s*=\s*"([^"]+)"', body):
                fields.setdefault(field, value)
            if not fields.get('name'):
                continue
            reference = GemReference(
                fields['name'], fields.get('gameId'), fields.get('grantedEffectId'),
                fields.get('variantId'),
                fields['gemType'] == 'Support' if 'gemType' in fields else None,
            )
            entries.append((key, reference))
            current[key] = reference

        for key, original in entries:
            canonical = current[key]
            # Old metadata paths can alias the same current skill. Do not
            # turn a stale path into a different skill if a key was reused.
            if original != canonical and (
                    not original.skill_id or original.skill_id != canonical.skill_id
                    or original.variant_id != canonical.variant_id):
                continue
            for alias in (key, original.game_id, original.skill_id, original.variant_id):
                if alias:
                    _add_gem_alias(self._gem_ids, _gem_id_key(alias), canonical)
        for reference in current.values():
            _add_gem_alias(self._gem_names, _gem_name_key(reference.name), reference)

        # Retain the existing name-only lookup interface for older callers.
        # Only unambiguous aliases are exposed.
        for key, references in self._gem_ids.items():
            if len(references) == 1:
                name = next(iter(references)).name
                self._gems[key] = name
                self._gems['metadata/items/gems/' + key] = name

    @property
    def gems(self):
        """Lowercased id/effect -> display name."""
        self._load_gems()
        return self._gems

    def resolve_gem(self, source_id, name=None, support=None):
        """Resolve an exact source identity or an unambiguous display name.

        Never discard a support tier or choose arbitrarily between distinct
        gems with the same display name. An explicit ID takes precedence
        over display names; the caller can supply the expected gem category
        to disambiguate names shared by active and support gems.
        """
        self._load_gems()
        if source_id:
            matches = self._gem_ids.get(_gem_id_key(source_id), set())
            if len(matches) == 1:
                return next(iter(matches))
            if matches:
                # A shared metadata ID can have multiple variants. Require
                # an exact name match within those variants, not a guess.
                candidates = {ref for ref in matches
                              if name and _gem_name_key(ref.name) == _gem_name_key(name)}
                if len(candidates) == 1:
                    return next(iter(candidates))
                return None
        for candidate in (source_id, name):
            if not candidate:
                continue
            matches = self._gem_names.get(_gem_name_key(candidate), set())
            if support is not None:
                matches = {ref for ref in matches
                           if ref.is_support is None or ref.is_support == support}
            if len(matches) == 1:
                return next(iter(matches))
            if matches:
                return None
        return None

    def lower_support_ranks(self, name, game_id):
        """Return confirmed lower Roman ranks from the current gem catalog.

        Match exact display-name families, not uncut acquisition tiers or
        invented metadata suffixes. Unknown, ambiguous and unranked gems
        retain their original recommendation.
        """
        ranks = ('I', 'II', 'III', 'IV', 'V')
        original = self.resolve_gem(game_id, name=name, support=True)
        if (original is None or original.is_support is not True
                or original.game_id != game_id
                or original.name.casefold() != name.casefold()):
            return []
        match = re.fullmatch(r'(.+) (I|II|III|IV|V)', original.name)
        if not match:
            return []
        family, rank = match.groups()
        alternatives = []
        seen = {_gem_id_key(original.game_id)}
        for lower in ranks[:ranks.index(rank)]:
            wanted = f'{family} {lower}'
            candidate = self.resolve_gem(None, name=wanted, support=True)
            if (candidate is None or candidate.is_support is not True
                    or not candidate.game_id
                    or candidate.name.casefold() != wanted.casefold()):
                continue
            key = _gem_id_key(candidate.game_id)
            if key not in seen:
                seen.add(key)
                alternatives.append(candidate)
        return alternatives

    # -- uniques ---------------------------------------------------------
    @property
    def unique_bases(self):
        """Lowercased unique name -> base type."""
        if self._uniques is None:
            self._uniques = {}
            for f in glob.glob(os.path.join(self.path, 'Data', 'Uniques', '*.lua')):
                t = open(f, encoding='utf-8').read()
                for blk in re.findall(r'\[\[\s*\n(.*?)\n\]\]', t, re.S):
                    lines = [l for l in blk.split('\n') if l.strip()]
                    if len(lines) >= 2:
                        self._uniques[lines[0].strip().lower()] = lines[1].strip()
        return self._uniques

    # -- attribute nodes -------------------------------------------------
    @property
    def attribute_options(self):
        """Map of attribute node parent_id -> {option_0based_idx: (attr_name, option_node_id)}.

        Attribute nodes in PoE2 let players pick Strength/Dexterity/Intelligence.
        PoB tracks which option was chosen via AttributeOverride strNodes/dexNodes/intNodes.
        """
        if not hasattr(self, '_attribute_options'):
            result = {}
            tree = self._tree
            # Find all isAttribute=true nodes and parse their options
            for m in re.finditer(r'\[(\d+)\]=\{', tree):
                node_id = m.group(1)
                block_start = m.start()
                # Quick check: isAttribute before scanning the full block
                snippet = tree[m.end():m.end() + 2000]
                if 'isAttribute=true' not in snippet:
                    continue
                # Parse options={[1]={id=X,name="Y"},...}
                opts_m = re.search(r'options=\{(.*?)\n\t\t\}', snippet, re.S)
                if not opts_m:
                    continue
                opts_text = opts_m.group(1)
                options = {}
                for opt in re.finditer(
                        r'\[(\d+)\]=\{.*?id=(\d+).*?name="([^"]+)"', opts_text, re.S):
                    lua_idx = int(opt.group(1)) - 1  # convert 1-based to 0-based
                    opt_id = opt.group(2)
                    opt_name = opt.group(3).lower()
                    options[lua_idx] = (opt_name, opt_id)
                if options:
                    result[node_id] = options
            self._attribute_options = result
        return self._attribute_options

    # -- mod texts -------------------------------------------------------
    @property
    def mod_texts(self):
        """mod_id -> display text string (from all Mod*.lua data files).

        Text strings use (min-max) range notation, e.g.
        '+(5-8) to Strength'.  Callers substitute actual rolled values.
        """
        if not hasattr(self, '_mod_texts'):
            self._mod_texts = {}
            # Pattern: ["ModId"] = { ...optional fields..., "mod text", statOrder
            pattern = re.compile(
                r'\["([A-Za-z][A-Za-z0-9_]+)"\]\s*=\s*\{.*?"([^"]+)",\s*statOrder',
                re.S)
            mod_files = [
                'ModItem.lua', 'ModItemExclusive.lua', 'ModCorrupted.lua',
                'ModCharm.lua', 'ModFlask.lua', 'ModJewel.lua',
            ]
            for fname in mod_files:
                fpath = os.path.join(self.path, 'Data', fname)
                if not os.path.isfile(fpath):
                    continue
                for m in pattern.finditer(open(fpath, encoding='utf-8').read()):
                    if m.group(1) not in self._mod_texts:
                        self._mod_texts[m.group(1)] = m.group(2)
        return self._mod_texts
