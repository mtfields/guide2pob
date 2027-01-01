"""Capture and prepare minimized, reviewable guide regression fixtures.

Run from the repository root: python -m scripts.prepare_fixture --help
Capture directly from a public guide URL or supply previously saved HTML.
Regression imports and tests run offline. Raw captures stay outside the repository. Only the converter-relevant
provider payload, its original enclosing JSON path, and relevant markup
are retained. This is minimization, not a guarantee of anonymization or
permission to redistribute: inspect the resulting files before committing.
"""
import argparse
import base64
import contextlib
import datetime
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import tempfile
from unittest.mock import patch
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET
import zlib

from guide2pob import buildfile, cli, scrape, scrape_maxroll


FIXTURE_ROOT = Path(__file__).resolve().parents[1] / 'tests' / 'fixtures'
PROVIDERS = ('maxroll', 'mobalytics')
MOBALYTICS_MARKER = 'window.__PRELOADED_STATE__='
MAXROLL_MARKER = 'window.__remixContext = '
DOCUMENT_KEYS = ('userGeneratedDocumentBySlug', 'userGeneratedDocumentBySlugifiedName')
VARIANT_FIELDS = ('id', 'name', 'passiveTree', 'skillGems', 'equipment')
PLANNER_FIELDS = ('name', 'ascendancy', 'passives', 'skills', 'equipment', 'items')
PRIVATE_KEYS = {
    'accesstoken', 'refreshtoken', 'authtoken', 'idtoken', 'token',
    'authorization', 'cookie', 'cookies', 'sessionid', 'sessiontoken',
    'email', 'emailaddress', 'password', 'secret', 'apikey',
    'ipaddress', 'deviceid', 'trackingid', 'analyticsid',
}


def _select_fields(obj, fields):
    if not isinstance(obj, dict):
        raise ValueError('Expected a provider JSON object')
    return {key: obj[key] for key in fields if key in obj}


def _strip_private_fields(obj):
    if isinstance(obj, list):
        return [_strip_private_fields(value) for value in obj]
    if isinstance(obj, dict):
        return {
            key: _strip_private_fields(value)
            for key, value in obj.items()
            if re.sub(r'[^a-z0-9]', '', key.casefold()) not in PRIVATE_KEYS
        }
    return obj


def _embedded_json(html, marker):
    # Independent JSON boundary reader: unlike a brace counter, the decoder
    # understands escaped strings and braces. Do not evaluate JavaScript.
    start = html.find(marker)
    if start < 0:
        raise ValueError(f'Capture does not contain {marker!r}')
    tail = html[start + len(marker):].lstrip()
    obj, _ = json.JSONDecoder().raw_decode(tail)
    if not isinstance(obj, dict):
        raise ValueError('Embedded provider state is not an object')
    return obj


def _find_document_path(obj, path=()):
    if isinstance(obj, dict):
        for key in DOCUMENT_KEYS:
            entry = obj.get(key)
            if isinstance(entry, dict):
                data = entry.get('data')
                doc = data.get('data') if isinstance(data, dict) else None
                if isinstance(doc, dict) and isinstance(doc.get('buildVariants'), dict):
                    return path + (key, 'data', 'data'), doc
        for key, value in obj.items():
            found = _find_document_path(value, path + (key,))
            if found:
                return found
    elif isinstance(obj, list):
        for index, value in enumerate(obj):
            found = _find_document_path(value, path + (index,))
            if found:
                return found
    return None


def _at_original_path(path, value):
    # Preserve the original envelope and list index, not a normalized
    # converter-specific document. Unrelated branches are removed.
    for key in reversed(path):
        value = [None] * key + [value] if isinstance(key, int) else {key: value}
    return value


def _state_html(marker, state, fragments=()):
    payload = json.dumps(_strip_private_fields(state), ensure_ascii=True,
                         separators=(',', ':')).replace('<', r'\u003c')
    # The fixture is data, never executable JavaScript.
    return ('<!doctype html>\n' + '\n'.join(fragments) + '\n'
            '<script type="text/plain">' + marker + payload + ';</script>\n')


def _tab_fragments(html, variants):
    fragments = []
    for variant in variants:
        vid = variant.get('id')
        if not vid:
            continue
        match = re.search(r'<[A-Za-z][^<>]*\bdata-key="' + re.escape(str(vid))
                          + r'"[^<>]*>', html)
        if not match:
            continue
        # Keep the original markup prefix containing the tab label. Do not
        # invent a label or rewrite data-key. The real scraper will read it.
        segment = html[match.start():match.start() + 4000]
        for label in re.finditer(r'>([^<>]+?)<', segment):
            text = label.group(1).strip()
            if text and len(text) <= 40:
                fragment = segment[:label.end() - 1] + '</fixture-tab>'
                # Inert comment retains literal markup for the text parser.
                fragments.append('<!--' + fragment.replace('-->', '-- >') + '-->')
                break
    return fragments


def minimize_mobalytics(html):
    state = _embedded_json(html, MOBALYTICS_MARKER)
    found = _find_document_path(state)
    if not found:
        raise ValueError('No Mobalytics build document in captured state')
    path, doc = found
    variants = doc['buildVariants'].get('values')
    if not isinstance(variants, list) or not variants:
        raise ValueError('Captured document has no variants')
    kept = _select_fields(doc, ('name',))
    kept['buildVariants'] = {'values': [
        _select_fields(variant, VARIANT_FIELDS) for variant in variants
    ]}
    return _state_html(MOBALYTICS_MARKER, _at_original_path(path, kept),
                       _tab_fragments(html, variants))


def minimize_maxroll(guide_html, planner_html):
    match = re.search(r'maxroll\.gg/poe2/planner/([A-Za-z0-9_-]+)', guide_html)
    if not match:
        raise ValueError('Captured Maxroll guide has no planner reference')
    planner_url = 'https://' + match.group(0)
    path = ('state', 'loaderData', 'poe2-planner-by-id', 'profile')
    profile = _embedded_json(planner_html, MAXROLL_MARKER)
    for key in path:
        if not isinstance(profile, dict) or key not in profile:
            raise ValueError('Captured Maxroll planner has an unexpected envelope')
        profile = profile[key]
    raw = profile.get('data')
    if not isinstance(raw, str):
        raise ValueError('Maxroll profile data is not a JSON string')
    outer = json.loads(raw)
    kept = _select_fields(outer, ('items',))
    if outer.get('planner'):
        kept['planner'] = _select_fields(outer['planner'], PLANNER_FIELDS)
    else:
        profiles = outer.get('profiles')
        index = outer.get('activeProfile') or 0
        if not isinstance(profiles, list) or type(index) is not int or not 0 <= index < len(profiles):
            raise ValueError('Captured Maxroll planner has an invalid active profile')
        # Keep the active profile at the exact original index.
        kept['profiles'] = [None] * index + [_select_fields(profiles[index], PLANNER_FIELDS)]
        if 'activeProfile' in outer:
            kept['activeProfile'] = outer['activeProfile']
    minimal_profile = _select_fields(profile, ('name', 'ascendancy'))
    minimal_profile['data'] = json.dumps(_strip_private_fields(kept),
                                        ensure_ascii=True, separators=(',', ':'))
    # Retain the exact captured planner reference (the guide scraper searches
    # for this literal URL substring); omit the rest of the guide article.
    minimal_guide = '<!doctype html>\n<!-- ' + match.group(0) + ' -->\n'
    minimal_planner = _state_html(MAXROLL_MARKER, _at_original_path(path, minimal_profile))
    return planner_url, minimal_guide, minimal_planner


def _validate_url(url, provider, planner=False):
    parsed = urlsplit(url)
    hosts = ('maxroll.gg', 'www.maxroll.gg') if provider == 'maxroll' else (
        'mobalytics.gg', 'www.mobalytics.gg')
    if (parsed.scheme != 'https' or parsed.netloc not in hosts or parsed.query
            or parsed.fragment):
        raise ValueError('Use the public HTTPS guide URL without credentials, query or fragment')
    if provider == 'maxroll':
        route = r'/poe2/planner/[A-Za-z0-9_-]+/?' if planner else (
            r'/poe2/build-guides/[A-Za-z0-9-]+/?')
    else:
        route = r'/poe-2/(?:profile/[^/]+/)?builds/[A-Za-z0-9-]+/?'
    if not re.fullmatch(route, parsed.path):
        raise ValueError(f'Unexpected {provider} URL path: {parsed.path}')


def _ids(text):
    return sorted((text or '').split(',') if text else [], key=int)


def summarize(xml):
    """Semantic golden data, independent of XML whitespace and item IDs."""
    root = ET.fromstring(xml)
    if root.tag != 'PathOfBuilding2':
        raise ValueError('Expected PoE2 build XML')
    build = root.find('Build')
    if build is None:
        raise ValueError('Generated XML has no Build')
    items = {}
    for item in root.findall('./Items/Item'):
        iid = item.get('id')
        if not iid or iid in items:
            raise ValueError('Missing or duplicate item ID')
        items[iid] = (item.text or '').strip()

    def item_text(iid):
        if iid == '0':
            return None
        if iid not in items:
            raise ValueError(f'Unresolved item reference: {iid}')
        return items[iid]

    specs = []
    for spec in root.findall('./Tree/Spec'):
        nodes = _ids(spec.get('nodes'))
        if not nodes or len(nodes) != len(set(nodes)):
            raise ValueError('Empty or duplicate passive allocation')
        weapons = {}
        assigned = set()
        for mode in (1, 2, 3):
            element = spec.find(f'WeaponSet{mode}')
            if element is None:
                continue
            ids = _ids(element.get('nodes'))
            if (set(ids) - set(nodes) or assigned.intersection(ids)
                    or len(ids) != len(set(ids))):
                raise ValueError('Invalid weapon-set allocation')
            weapons[str(mode)] = ids
            assigned.update(ids)
        notes = {note.get('nodeId'): note.text or ''
                 for note in spec.findall('./Notes/Note')}
        if set(notes) - set(nodes):
            raise ValueError('Native note refers to an unallocated node')
        attrs = {}
        override = spec.find('./Overrides/AttributeOverride')
        if override is not None:
            attrs = {key: _ids(override.get(key))
                     for key in ('strNodes', 'dexNodes', 'intNodes')}
        specs.append({
            'title': spec.get('title'), 'nodes': nodes,
            'class_id': spec.get('classId'), 'ascendancy_id': spec.get('ascendClassId'),
            'weapon_sets': weapons, 'attributes': attrs, 'node_notes': notes,
            'jewels': {socket.get('nodeId'): item_text(socket.get('itemId'))
                       for socket in spec.findall('./Sockets/Socket')},
        })

    skillsets = []
    for skillset in root.findall('./Skills/SkillSet'):
        groups = []
        for skill in skillset.findall('Skill'):
            groups.append({
                'label': skill.get('label', ''), 'enabled': skill.get('enabled', 'true'),
                'gems': [
                    {key: gem.get(key) for key in
                     ('nameSpec', 'level', 'quality', 'enabled', 'note')
                     if key in gem.attrib}
                    for gem in skill.findall('Gem')
                ],
            })
        skillsets.append({'title': skillset.get('title'), 'groups': groups})

    itemsets = [{
        'title': itemset.get('title'),
        'slots': {slot.get('name'): item_text(slot.get('itemId'))
                  for slot in itemset.findall('Slot')},
    } for itemset in root.findall('./Items/ItemSet')]
    if not specs or not skillsets or not itemsets:
        raise ValueError('Missing tree, skill or equipment selections')
    return {
        'class': build.get('className'), 'ascendancy': build.get('ascendClassName'),
        'level': build.get('level'), 'tree_specs': specs,
        'skill_sets': skillsets, 'item_sets': itemsets,
    }


def _fixture_buildfile(xml, semantic, source_url, output):
    # Captured tests deliberately do not depend on changing PoB/GGG data.
    # Exercise the real .build parser/serializer with deterministic stand-in
    # IDs; the synthetic integration suite covers real PoB-data file readers.
    nodes = {nid: 'fixture-node-' + nid for spec in semantic['tree_specs']
             for nid in spec['nodes']}
    gems = {gem['nameSpec'].casefold()
            for skillset in semantic['skill_sets'] for group in skillset['groups']
            for gem in group['gems'] if gem.get('nameSpec')}
    metadata = {
        name: {'id': 'fixture-gem-' + hashlib.sha256(name.encode('utf-8')).hexdigest()[:16],
               'tier': 0}
        for name in gems
    }
    with patch('guide2pob.buildfile._gem_name_to_meta', return_value=metadata):
        doc = buildfile.build_dotbuild(buildfile.parse_pob_progression(xml),
                                       node_id_map=nodes, name='Fixture',
                                       source_url=source_url)
    path = buildfile.write_buildfile(doc, str(output), 'fixture.build')
    return json.loads(Path(path).read_text(encoding='utf-8'))


def run_fixture(manifest, pages):
    """Feed captured HTML into the normal CLI, replacing only I/O boundaries."""
    provider = manifest['provider']
    url = manifest['source_url']
    if provider not in PROVIDERS or manifest.get('schema_version') != 1:
        raise ValueError('Unsupported captured fixture manifest')
    _validate_url(url, provider)
    urls = [url]
    if provider == 'maxroll':
        planner_url = manifest['planner_url']
        _validate_url(planner_url, provider, planner=True)
        urls.append(planner_url)
    visited = []

    def respond(req, *args, **kwargs):
        actual = req.full_url if hasattr(req, 'full_url') else req
        visited.append(actual)
        if actual not in pages:
            raise AssertionError(f'Unexpected network request: {actual}')
        return io.BytesIO(pages[actual].encode('utf-8'))

    with tempfile.TemporaryDirectory() as tmp:
        output = Path(tmp)
        argv = [url, '--no-pob', '--no-save-pob', '--no-buildfile',
                '--xml', '-o', str(output)]
        if provider == 'mobalytics':
            argv.extend(('--ascendancy', manifest['ascendancy']))
        stderr = io.StringIO()
        with patch('urllib.request.urlopen', side_effect=respond), \
                patch('guide2pob.cli.upload_pobbin', side_effect=AssertionError('Unexpected upload')), \
                patch('guide2pob.cli._open_pob2', side_effect=AssertionError('Unexpected PoB launch')), \
                patch('guide2pob.cli._open_url', side_effect=AssertionError('Unexpected URL launch')), \
                contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(io.StringIO()):
            result = cli.main(argv)
        if result != 0:
            raise ValueError(f'Captured import failed ({result}):\n{stderr.getvalue()}')
        if visited != urls:
            raise ValueError(f'Unexpected provider requests: {visited!r}')
        files = list(output.glob('*/*.xml'))
        if len(files) != 1:
            raise ValueError(f'Expected exactly one merged XML, found {len(files)}')
        xml = files[0].read_text(encoding='utf-8')
        code = files[0].with_suffix('.txt').read_text(encoding='utf-8')
        # Normalize platform line endings on both sides (Windows file writes).
        decoded = zlib.decompress(base64.b64decode(code)).decode('utf-8')
        if decoded.replace('\r\n', '\n') != xml.replace('\r\n', '\n'):
            raise ValueError('Import code and saved XML differ')
        if url not in (ET.fromstring(xml).findtext('Notes') or ''):
            raise ValueError('Missing original source URL in build Notes')
        semantic = summarize(xml)
        semantic['buildfile'] = _fixture_buildfile(xml, semantic, url, output)
        return semantic


def _json_file(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=True, sort_keys=True) + '\n',
                    encoding='utf-8')


def load_fixture(path):
    manifest = json.loads((path / 'manifest.json').read_text(encoding='utf-8'))
    pages = {manifest['source_url']: (path / 'guide.html').read_text(encoding='utf-8')}
    if manifest['provider'] == 'maxroll':
        pages[manifest['planner_url']] = (path / 'planner.html').read_text(encoding='utf-8')
    return manifest, pages


def _case_destination(root, provider, name, source_url):
    if provider not in PROVIDERS or not re.fullmatch(r'[a-z0-9][a-z0-9-]*', name):
        raise ValueError('Use a supported provider and a lowercase hyphenated fixture name')
    _validate_url(source_url, provider)
    dest = root / provider / name
    if dest.exists():
        raise ValueError(f'Fixture already exists: {dest}; use a new name for a new capture')
    return dest


def _validate_capture_options(provider, has_guide, has_planner, ascendancy):
    if provider == 'maxroll':
        if ascendancy is not None:
            raise ValueError('Maxroll ascendancy comes from the capture')
        if has_guide != has_planner:
            raise ValueError('Supply both Maxroll guide and planner HTML or neither')
    elif has_planner or not ascendancy:
        raise ValueError('Mobalytics needs --ascendancy and no planner HTML')


def prepare_case(root, provider, name, source_url, guide_html, *,
                 planner_html=None, ascendancy=None, captured_on=None):
    dest = _case_destination(root, provider, name, source_url)
    _validate_capture_options(provider, True, planner_html is not None, ascendancy)
    captured_on = captured_on or datetime.date.today().isoformat()
    datetime.date.fromisoformat(captured_on)
    manifest = {'schema_version': 1, 'provider': provider,
                'source_url': source_url, 'captured_on': captured_on}
    original = {source_url: guide_html}
    if provider == 'maxroll':
        planner_url, guide, planner = minimize_maxroll(guide_html, planner_html)
        manifest['planner_url'] = planner_url
        original[planner_url] = planner_html
        minimized = {source_url: guide, planner_url: planner}
    else:
        manifest['ascendancy'] = ascendancy
        minimized = {source_url: minimize_mobalytics(guide_html)}

    # Run both the original and minimized capture. Refuse to create a
    # fixture if minimization changes the structural import result.
    candidate = run_fixture(manifest, original)
    if run_fixture(manifest, minimized) != candidate:
        raise ValueError('Minimization changed semantic import output; inspect the raw capture')
    # Never overwrite an existing fixture or silently bless a new baseline.
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp) / name
        stage.mkdir()
        _json_file(stage / 'manifest.json', manifest)
        (stage / 'guide.html').write_text(minimized[source_url], encoding='utf-8')
        if provider == 'maxroll':
            (stage / 'planner.html').write_text(minimized[manifest['planner_url']], encoding='utf-8')
        _json_file(stage / 'expected.candidate.json', candidate)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(stage, dest)
    return dest


def capture_case(root, source_url, *, provider=None, name=None,
                 guide_path=None, planner_path=None, ascendancy=None,
                 captured_on=None):
    """Acquire source HTML using the same fetchers as the normal importer.

    Validate all arguments and existing destinations before performing network
    I/O. Local captures are strictly offline; downloaded raw HTML is held
    only in memory, and never written to the fixture directory.
    """
    parsed = urlsplit(source_url)
    if provider is None:
        if parsed.hostname in ('maxroll.gg', 'www.maxroll.gg'):
            provider = 'maxroll'
        elif parsed.hostname in ('mobalytics.gg', 'www.mobalytics.gg'):
            provider = 'mobalytics'
        else:
            raise ValueError('Expected a Maxroll or Mobalytics guide URL')
    name = name if name is not None else parsed.path.rstrip('/').rsplit('/', 1)[-1]
    _case_destination(root, provider, name, source_url)
    _validate_capture_options(provider, guide_path is not None,
                              planner_path is not None, ascendancy)
    if captured_on is not None:
        datetime.date.fromisoformat(captured_on)

    planner_html = None
    if guide_path is not None:
        guide_html = Path(guide_path).read_text(encoding='utf-8')
        if planner_path is not None:
            planner_html = Path(planner_path).read_text(encoding='utf-8')
    elif provider == 'maxroll':
        guide_html = scrape_maxroll.fetch_html(source_url)
        planner_id = scrape_maxroll._guide_planner_id(guide_html)
        if not planner_id:
            raise ValueError('Maxroll guide has no planner reference')
        planner_html = scrape_maxroll.fetch_html(
            f'https://maxroll.gg/poe2/planner/{planner_id}')
    else:
        # Reuse the normal urllib -> optional curl_cffi on HTTP 403
        # implementation rather than maintaining another HTTP client here.
        guide_html = scrape.fetch_html(source_url)

    return prepare_case(root, provider, name, source_url, guide_html,
                        planner_html=planner_html, ascendancy=ascendancy,
                        captured_on=captured_on)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--provider', choices=PROVIDERS,
                        help='provider (default: inferred from URL)')
    parser.add_argument('--name', help='fixture directory name (default: URL slug)')
    parser.add_argument('--source-url', required=True, help='public guide URL')
    parser.add_argument('--guide-html', type=Path,
                        help='use saved HTML instead of downloading the guide')
    parser.add_argument('--planner-html', type=Path,
                        help='saved planner HTML, required with a local Maxroll guide')
    parser.add_argument('--ascendancy', help='required for Mobalytics fixtures')
    parser.add_argument('--captured-on', help='Capture date (YYYY-MM-DD; default: today)')
    args = parser.parse_args(argv)
    try:
        dest = capture_case(
            FIXTURE_ROOT, args.source_url, provider=args.provider, name=args.name,
            guide_path=args.guide_html, planner_path=args.planner_html,
            ascendancy=args.ascendancy, captured_on=args.captured_on)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        parser.exit(1, f'error: {exc}\n')
    print(f'Prepared {dest}')
    print('Inspect guide/planner HTML for redistribution/privacy and independently review the candidate.')
    print('After verification, rename expected.candidate.json to expected.json.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
