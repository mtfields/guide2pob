"""Deterministic, human-readable identifiers for guide Build Planner exports."""
import re
import xml.etree.ElementTree as ET

from .poe2data import CLASSES


_ASCENDANCY_NAMES = {
    asc['internalId']: asc['name']
    for cls in CLASSES.values() for asc in cls['ascendancies']
}


def _words(value):
    return ' '.join(re.findall(r'[^\W_]+', (value or '').casefold()))


def _contains(text, phrase):
    return bool(phrase) and f' {phrase} ' in f' {text} '


def _clean_title(title):
    title = re.sub(r'^(?:\s*\[[^\]]+\]\s*)+', '', title or '')
    title = re.sub(r'^\s*v?\d+\.\d+(?:\.\d+)?(?:\s*[:\-–—]\s*|\s+)',
                   '', title, flags=re.I)
    title = re.sub(r'\s+by\s+.+$', '', title, flags=re.I)
    title = re.sub(r'(?:[\s:\-–—]+(?:leveling|levelling|endgame|starter|'
                   r'build|guide|campaign|and))+$', '', title, flags=re.I)
    return ' '.join(title.strip(' -:–—').split())


def _meaningful_title(title):
    """An authored archetype is stronger evidence than support gem counts."""
    words = _words(title)
    # A class/ascendancy-only title or generic campaign label does not
    # identify the build; allow the skill-based fallback in those cases.
    labels = list(CLASSES) + list(_ASCENDANCY_NAMES.values())
    for label in sorted(labels, key=len, reverse=True):
        words = re.sub(r'\b' + re.escape(_words(label)) + r'\b', ' ', words)
    generic = {'build', 'guide', 'leveling', 'levelling', 'campaign',
               'endgame', 'starter', 'league', 'start', 'and', 'progression'}
    return any(word not in generic for word in words.split())


def _active_groups(root):
    """Read enabled active gems and their authored support counts per set.

    The converters put the active gem first; mainActiveSkill is a socket
    index, not an indication of which skill defines the entire guide.
    """
    skills = root.find('Skills')
    if skills is None:
        return []
    stages = []
    for skillset in skills.findall('SkillSet') or [skills]:
        groups = {}
        for skill in skillset.findall('Skill'):
            if skill.get('enabled', 'true').lower() != 'true':
                continue
            gems = [gem for gem in skill.findall('Gem')
                    if gem.get('enabled', 'true').lower() == 'true']
            if not gems:
                continue
            name = gems[0].get('nameSpec', '').strip()
            key = _words(name)
            if not key:
                continue
            count = sum(bool(gem.get('nameSpec')) for gem in gems[1:])
            if key not in groups or count > groups[key][1]:
                groups[key] = (name, count)
        if groups:
            stages.append(groups)
    return stages


def _primary_skill(stages, title):
    """Prefer an actual active skill named by the author, then corroboration.

    Neither captured provider supplies a guide-wide main-skill field.
    A unique active skill named in the guide title is stronger evidence
    than gem order, including when leveling uses a different skill.
    """
    names = {}
    for groups in stages:
        for key, (name, _) in groups.items():
            names.setdefault(key, name)
    matches = [key for key in names if _contains(_words(title), key)]
    if matches:
        # Resolve nested names, but preserve genuinely multi-skill titles.
        longest = max(matches, key=lambda key: (len(key), key))
        if all(_contains(longest, key) for key in matches):
            return names[longest]
        return None

    # A guide title can describe an archetype without naming a cuttable
    # skill (e.g. Frost Wolf). Do not replace it with a convenient gem name.
    if _meaningful_title(title):
        return None

    # Never pick a random aura/utility skill simply because it is present
    # throughout the campaign. Require the same uniquely best-supported
    # candidate across the populated stages, or a sole active skill.
    if not stages:
        return None
    candidates = []
    for groups in stages:
        largest = max(count for _, count in groups.values())
        if largest == 0 and len(groups) > 1:
            return None
        candidates.append({key for key, (_, count) in groups.items()
                           if count == largest})
    common = set.intersection(*candidates)
    if len(common) == 1:
        return names[next(iter(common))]
    return None


def guide_prefix(xml, guide_title, *, ascendancy_id=None):
    """Prefer the authored skill/archetype, then infer a skill if unnamed."""
    root = ET.fromstring(xml)
    title = _clean_title(guide_title)
    primary = _primary_skill(_active_groups(root), title)
    build = root.find('Build')
    asc = _ASCENDANCY_NAMES.get(ascendancy_id)
    if not asc and build is not None:
        asc = build.get('ascendClassName')
        if not asc or asc.casefold() in ('none', 'unknown'):
            asc = build.get('className')
    if asc and asc.casefold() in ('none', 'unknown'):
        asc = None
    prefix = primary or (title if _meaningful_title(title) else None) or asc or title or 'Build'
    if asc and not _contains(_words(prefix), _words(asc)):
        prefix += ' ' + asc
    return prefix


def planner_name(prefix, label):
    """Keep route labels intact and avoid a redundant generic Build suffix."""
    label = ' '.join((label or '').split())
    if not label or label.casefold() == 'build' or _contains(_words(label), _words(prefix)):
        return label if label and label.casefold() != 'build' else prefix
    return f'{prefix} - {label}'
