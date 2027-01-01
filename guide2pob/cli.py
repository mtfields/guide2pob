"""Command-line interface for guide2pob."""
import os
import sys
import re
import json
import zlib
import base64
import argparse
import subprocess
import urllib.request

from . import __version__
from .scrape import (
    load_build, build_variants, variant_labels, slug_from_url, ScrapeError,
    build_description, guide_text)
from .scrape_maxroll import (
    load_build as load_build_maxroll, passive_variants, equipment_variants,
    skill_steps, slug_from_url as slug_from_url_maxroll,
    guide_text as guide_text_maxroll,
    ScrapeError as MaxrollScrapeError)
from .convert import convert, convert_merged
from .convert_maxroll import (
    convert as convert_maxroll,
    convert_merged as convert_merged_maxroll,
    _resolve as _resolve_maxroll, _tree_progression)
from .convert_poe1 import (
    convert as convert_poe1,
    convert_merged as convert_merged_poe1,
)
from .pobdata import find_install, find_builds_dir, find_exe, PoBData
from .upload import upload_pobbin, UploadError


def _class_from_pobcode(doc):
    """Try to extract the ascendancy name from a doc-level pobCode.

    Returns the ascendancy string (e.g. 'Amazon') or None on failure.
    The pobCode may be a raw base64+zlib blob or a pobb.in URL.
    """
    code = (doc or {}).get('pobCode') or ''
    if not code:
        return None
    try:
        # If it's a pobb.in URL, fetch the actual code first.
        if code.startswith('http'):
            m = re.search(r'pobb\.in/([A-Za-z0-9_-]+)/?$', code.strip())
            if not m:
                return None
            req = urllib.request.Request(
                f'https://pobb.in/pob/{m.group(1)}',
                headers={'User-Agent': 'guide2pob'})
            code = urllib.request.urlopen(req, timeout=10).read().decode().strip()
        std = code.replace('-', '+').replace('_', '/')
        xml = zlib.decompress(base64.b64decode(std + '==')).decode()
        m = re.search(r'ascendClassName="([^"]+)"', xml)
        return m.group(1) if m and m.group(1) not in ('None', '') else None
    except Exception:  # noqa: BLE001
        return None


def _detect_game(source):
    """Return 'poe1' or 'poe2' based on the URL path."""
    if '/poe-2/' in source or '/poe2/' in source:
        return 'poe2'
    if '/poe/' in source and '/poe2' not in source and '/poe-2' not in source:
        return 'poe1'
    return 'poe2'  # default for local files and unknown URLs


def _is_maxroll(source):
    if 'maxroll.gg' in source:
        return True
    if source.lower().endswith('.json') and os.path.isfile(source):
        try:
            with open(source, encoding='utf-8-sig') as file:
                data = json.load(file)
            return isinstance(data, dict) and ('passives' in data or
                isinstance(data.get('planner'), dict) and 'passives' in data['planner'] or
                isinstance(data.get('profiles'), list) and
                any(isinstance(p, dict) and 'passives' in p for p in data['profiles']))
        except (OSError, ValueError):
            return False
    return False


def _default_export_root():
    return os.path.join(os.path.expanduser('~'), 'guide2pob-exports')


def _build_parser():
    p = argparse.ArgumentParser(
        prog='guide2pob',
        description='Convert a Mobalytics or Maxroll PoE build guide into a '
                    'Path of Building import code.',
        fromfile_prefix_chars='@')
    p.add_argument('source', nargs='+',
                   help='one or more Mobalytics or Maxroll build URLs, or local '
                        '.html/.json files; prefix a filename with @ to read URLs '
                        'from it (one per line)')
    p.add_argument('--game', choices=['poe1', 'poe2'],
                   help='game version (default: auto-detected from URL)')
    p.add_argument('--variant', default='all',
                   help="variant index to convert, or 'all' (default: all); "
                        "for PoE1 pass a specific index to skip the embedded pobCode")
    p.add_argument('--merge', action='store_true', default=True,
                   help='merge all variants into one build with switchable '
                        'Tree specs, Item Sets, and Skill Sets (default: on)')
    p.add_argument('--no-merge', dest='merge', action='store_false',
                   help='disable merge; convert each variant separately')
    p.add_argument('--no-reorder', action='store_true',
                   help='keep Mobalytics variant order instead of sorting '
                        'by progression (leveling -> endgame)')
    p.add_argument('-o', '--out', default=_default_export_root(),
                   help='export root containing one folder per guide '
                        '(default: ~/guide2pob-exports); explicit .txt file '
                        'supported for a single build')
    xml = p.add_mutually_exclusive_group()
    xml.add_argument('--xml', action='store_true', default=True,
                     help='write the portable PoB XML (default: on)')
    xml.add_argument('--no-xml', dest='xml', action='store_false',
                     help='skip the portable XML copy, not the native PoB save')
    p.add_argument('--save-pob', action='store_true', default=True,
                   help='save build XML in the Imported Guides subfolder of '
                        'the Path of Building (PoE2) builds directory (default: on)')
    p.add_argument('--no-save-pob', dest='save_pob', action='store_false',
                   help='skip saving to Path of Building builds directory')
    p.add_argument('--force', action='store_true',
                   help='replace a modified/untracked native PoB copy; '
                        'portable exports remain protected')
    p.add_argument('--upload', action='store_true',
                   help='upload to pobb.in and print a shareable link')
    p.add_argument('-p', '--print-code', action='store_true',
                   help='print the import code to stdout even when -o is set')
    p.add_argument('--open', action='store_true', default=False,
                   help='open the build in Path of Building (may upload to pobb.in; opt-in)')
    p.add_argument('--no-open', dest='open', action='store_false',
                   help='disable auto-open in Path of Building')
    p.add_argument('--info', action='store_true',
                   help='print build name, variants, and class without converting')
    p.add_argument('--json', action='store_true',
                   help='dump the scraped build data as JSON and exit')
    p.add_argument('--class', dest='cls', metavar='NAME',
                   help='override the detected class')
    p.add_argument('--ascendancy', metavar='NAME',
                   help='override the detected ascendancy')
    p.add_argument('--level', type=int, default=90,
                   help='character level to record (default: 90)')
    p.add_argument('--pob-path', metavar='DIR',
                   help='Path of Building install directory')
    p.add_argument('--no-pob', action='store_true',
                   help='ignore any Path of Building install')
    buildfile = p.add_mutually_exclusive_group()
    buildfile.add_argument('--buildfile', action='store_true', default=False,
                           help='also emit PoE2 in-game .build files alongside '
                                'the portable guide export (opt-in)')
    buildfile.add_argument('--no-buildfile', dest='buildfile', action='store_false',
                           help='skip in-game .build generation (default; retained for compatibility)')
    p.add_argument('--refresh-tree', action='store_true',
                   help='refresh GGG passive-tree data for .build exports')
    p.add_argument('--buildfile-dir', metavar='DIR',
                   help='override the .build export root (default: same guide folder '
                        'as the portable PoB files; requires --buildfile)')
    p.add_argument('--version', action='version',
                   version=f'guide2pob {__version__}')
    return p


def _load_pob(args):
    args._pob_builds_dir = None
    if args.no_pob:
        args._pob = None
        return None
    install = find_install(args.pob_path)
    if args.save_pob:
        args._pob_builds_dir = find_builds_dir(install=install)
        if not args._pob_builds_dir:
            print('warning: could not locate Path of Building (PoE2) Builds '
                  'directory; skipping automatic save to Imported Guides '
                  '(set POB2_BUILDS_PATH to the Builds root)',
                  file=sys.stderr)
    if not install:
        print('note: no Path of Building (PoE2) install found - gem names '
              'will be approximate and class detection needs --ascendancy',
              file=sys.stderr)
        args._pob = None
        return None
    print(f'using Path of Building data: {install}', file=sys.stderr)
    exe = find_exe(install)
    if exe:
        args._pob_exe = exe
    pob = PoBData(install)
    args._pob = pob
    return pob


def _make_notes(name, source, labels, description=None, html=None):
    """Build the base Notes string: URL, description, guide text, variant list."""
    parts = []

    # Header: build name + source URL
    header = [name, source]
    parts.append('\n'.join(header))

    # Short description from og:description (skip if it just restates the name)
    if description and description.lower() != name.lower():
        parts.append(description)

    # Full guide text extracted from Lexical rich-text blocks in the page HTML
    gt = guide_text(html) if html else ''
    if gt:
        parts.append(gt)

    # Variant index -> label map
    if any(labels):
        lines = ['Variants:']
        for i, lbl in enumerate(labels):
            lines.append(f'  {i}: {lbl or "Variant " + str(i)}')
        parts.append('\n'.join(lines))

    return '\n\n'.join(parts)


def _label_slug(label):
    """Turn a variant label into a safe filename fragment, e.g. 'Endgame' -> 'Endgame'."""
    safe = re.sub(r'[^\w\s-]', '', label or '').strip()
    safe = re.sub(r'[\s]+', '-', safe)
    return safe[:40] or None  # cap length; None if empty after sanitising


def _mobalytics_slug(source, name):
    """Prefer the URL slug or a descriptive local input filename."""
    if source.startswith(('http://', 'https://')):
        return slug_from_url(source) or 'build'
    stem = os.path.splitext(os.path.basename(source))[0]
    if stem.lower() not in ('', 'build', 'index'):
        slug = _label_slug(stem)
        if slug:
            return slug
    return _label_slug(name) or 'build'


def _print_info(doc, html, source):
    """Print build metadata to stdout without running conversion."""
    variants = build_variants(doc)
    labels = variant_labels(html, variants)
    name = doc.get('name', 'build')
    game = _detect_game(source)
    slug = _mobalytics_slug(source, name)
    desc = build_description(html)

    print(f'name:     {name}')
    print(f'slug:     {slug}')
    print(f'game:     PoE{"1" if game == "poe1" else "2"}')
    if desc:
        print(f'summary:  {desc[:120]}')
    print(f'variants: {len(variants)}')
    for i, (v, lbl) in enumerate(zip(variants, labels)):
        pt = v.get('passiveTree') or {}
        n_main = len((pt.get('mainTree') or {}).get('selectedSlugs') or [])
        n_asc = len((pt.get('ascendancyTree') or {}).get('selectedSlugs') or [])
        label_str = f'  [{i}] {lbl or "Variant " + str(i)}'
        print(f'{label_str:<30}  {n_main} main + {n_asc} ascendancy nodes')


# -- PoE2 helpers -----------------------------------------------------------

def _convert_one_poe2(variant, idx, args, pob, labels, notes=None):
    title = labels[idx] if idx < len(labels) else None
    meta = convert(variant, pob=pob, class_override=args.cls,
                   ascendancy_override=args.ascendancy, level=args.level,
                   title=title, notes=notes)
    detected = ' (detected)' if meta['detected_ascendancy'] else ''
    label = f' "{title}"' if title else ''
    print(f"# variant {idx}{label}: {meta['class']} / {meta['ascendancy']}{detected}  "
          f"- {meta['node_count']} nodes, {meta['skill_count']} skill groups, "
          f"tree {meta['tree_version']}", file=sys.stderr)
    return meta


def _run_poe2(doc, html, args, slug):
    variants = build_variants(doc)
    labels = variant_labels(html, variants)
    name = doc.get('name', 'build')
    notes = _make_notes(name, args.source, labels,
                        description=build_description(html), html=html)
    pob = _load_pob(args)

    if args.merge:
        return _run_merge_poe2(variants, slug, args, pob, labels, notes, doc=doc)

    variant_arg = args.variant if args.variant is not None else '0'
    if variant_arg == 'all':
        indices = list(range(len(variants)))
    else:
        try:
            indices = [int(variant_arg)]
        except ValueError:
            print(f'error: bad --variant {variant_arg!r}', file=sys.stderr)
            return 2
        if not 0 <= indices[0] < len(variants):
            print(f'error: variant {indices[0]} out of range '
                  f'(0..{len(variants) - 1})', file=sys.stderr)
            return 2

    out_dir = args.out if (args.out and len(indices) > 1) else None
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)

    rc = 0
    for idx in indices:
        try:
            meta = _convert_one_poe2(variants[idx], idx, args, pob, labels,
                                     notes=notes)
        except ValueError as e:
            print(f'error: variant {idx}: {e}', file=sys.stderr)
            rc = 1
            continue

        _output(meta, slug, idx, args, out_dir, game='poe2',
                label=labels[idx] if idx < len(labels) else None, guide_name=name)

    return rc


def _run_merge_poe2(variants, slug, args, pob, labels, notes=None, doc=None):
    titles = [labels[i] or f'Variant {i}' for i in range(len(variants))]
    asc_override = args.ascendancy
    cls_override = args.cls
    # If class can't be detected from any variant's tree, fall back to the
    # doc-level pobCode (some builds have null ascendancy trees).
    if not asc_override and not cls_override:
        asc_override = _class_from_pobcode(doc) if doc else None
        if asc_override:
            print(f'note: class detected from pobCode: {asc_override}',
                  file=sys.stderr)
    try:
        meta = convert_merged(variants, pob=pob, class_override=cls_override,
                              ascendancy_override=asc_override,
                              level=args.level, titles=titles,
                              notes=notes,
                              progression_order=not args.no_reorder)
    except ValueError as e:
        print(f'error: {e}', file=sys.stderr)
        return 1
    print(f"# merged: {meta['class']} / {meta['ascendancy']}  "
          f"- {meta['variant_count']} variants, tree {meta['tree_version']}",
          file=sys.stderr)
    _output(meta, slug, None, args, None, game='poe2',
            planner_source=('mobalytics', variants, not args.no_reorder),
            guide_name=doc.get('name') if doc else None)
    return 0


# -- PoE1 helpers -----------------------------------------------------------

def _run_poe1(doc, html, args, slug):
    variants = build_variants(doc)
    labels = variant_labels(html, variants)
    name = doc.get('name', 'build')
    notes = _make_notes(name, args.source, labels,
                        description=build_description(html), html=html)

    if args.merge:
        return _run_merge_poe1(doc, slug, args, labels, notes)

    # For PoE1, omitting --variant uses the embedded pobCode (best quality).
    if args.variant is None:
        try:
            meta = convert_poe1(doc, variant_idx=None, notes=notes,
                                 level=args.level,
                                 class_override=args.cls,
                                 ascendancy_override=args.ascendancy)
        except Exception as e:
            print(f'error: {e}', file=sys.stderr)
            return 1
        print(f"# pobCode: {meta['class']} / {meta['ascendancy']}",
              file=sys.stderr)
        _output(meta, slug, None, args, None, game='poe1')
        return 0

    if args.variant == 'all':
        indices = list(range(len(variants)))
    else:
        try:
            indices = [int(args.variant)]
        except ValueError:
            print(f'error: bad --variant {args.variant!r}', file=sys.stderr)
            return 2
        if not 0 <= indices[0] < len(variants):
            print(f'error: variant {indices[0]} out of range '
                  f'(0..{len(variants) - 1})', file=sys.stderr)
            return 2

    out_dir = args.out if (args.out and len(indices) > 1) else None
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)

    rc = 0
    for idx in indices:
        label = labels[idx] if idx < len(labels) else None
        try:
            meta = convert_poe1(doc, variant_idx=idx, notes=notes,
                                 level=args.level,
                                 class_override=args.cls,
                                 ascendancy_override=args.ascendancy)
        except ValueError as e:
            print(f'error: variant {idx}: {e}', file=sys.stderr)
            rc = 1
            continue
        label_str = f' "{label}"' if label else ''
        print(f"# variant {idx}{label_str}: {meta['class']} / {meta['ascendancy']}  "
              f"- {meta.get('node_count', '?')} nodes",
              file=sys.stderr)
        _output(meta, slug, idx, args, out_dir, game='poe1',
                label=labels[idx] if idx < len(labels) else None)

    return rc


def _run_merge_poe1(doc, slug, args, labels, notes=None):
    variants = build_variants(doc)
    titles = [labels[i] or f'Variant {i}' for i in range(len(variants))]
    try:
        meta = convert_merged_poe1(doc, notes=notes, level=args.level,
                                   class_override=args.cls,
                                   ascendancy_override=args.ascendancy,
                                   titles=titles,
                                   progression_order=not args.no_reorder)
    except ValueError as e:
        print(f'error: {e}', file=sys.stderr)
        return 1
    print(f"# merged: {meta['class']} / {meta['ascendancy']}  "
          f"- {meta['variant_count']} variants",
          file=sys.stderr)
    _output(meta, slug, None, args, None, game='poe1')
    return 0


# -- .build file emission ---------------------------------------------------

def _node_id_map(args):
    """Lazily load + cache the GGG passive-tree node id map on args."""
    cached = getattr(args, '_node_id_map_cache', None)
    if cached is not None:
        return cached
    from .buildfile import load_tree_export, build_node_id_map
    args._tree_export_cache = load_tree_export(refresh=getattr(args, 'refresh_tree', False))
    m = build_node_id_map(args._tree_export_cache)
    args._node_id_map_cache = m
    return m


def _emit_buildfile(xml_text, portable_xml_path, args, *, planner_source=None,
                    guide_slug=None, guide_name=None, variant_index=None,
                    variant_label=None, export_dir=None):
    """Emit PoE2 in-game .build files into the guide's own export folder.

    Best-effort: any failure is reported but never aborts the import.
    """
    from .buildfile import parse_pob_progression, build_dotbuild
    from .planner_files import write_guide_buildfiles
    from .planner_naming import guide_prefix, planner_name
    from .planner_validation import validate_build_document
    try:
        node_map = _node_id_map(args)
        base = os.path.splitext(os.path.basename(portable_xml_path))[0]
        override = getattr(args, 'buildfile_dir', None)
        out_dir = override or _default_export_root()
        pob = getattr(args, '_pob', None)
        source_url = getattr(args, 'source', None)
        name = guide_name or base
        if planner_source is None:
            parsed = parse_pob_progression(xml_text)
            label = (variant_label or f'Variant {variant_index + 1}'
                     if variant_index is not None else 'Build')
            display_name = f'{name} - {label}' if variant_index is not None else name
            documents = [(label, build_dotbuild(parsed, pob=pob,
                                                node_id_map=node_map, name=display_name,
                                                source_url=source_url))]
        else:
            from .planner_progression import guide_documents
            documents = guide_documents(
                xml_text, planner_source, node_id_map=node_map, pob=pob,
                tree_export=getattr(args, '_tree_export_cache', None),
                name=name, source_url=source_url)
            print('note: Build Planner progression levels are estimates; '
                  'verify recommendations in game', file=sys.stderr)
        # One naming convention for filenames and the website/in-game
        # display name; the underlying route label and content stay intact.
        named = []
        export = getattr(args, '_tree_export_cache', {}) or {}
        ascendancies = {n['ascendancyId'] for n in (export.get('nodes') or {}).values()
                        if isinstance(n, dict) and n.get('ascendancyId')}
        for label, doc in documents:
            prefix = guide_prefix(xml_text, name, ascendancy_id=doc.get('ascendancy'))
            display = planner_name(prefix, label)
            doc = dict(doc, name=display)
            validate_build_document(doc, ascendancies=ascendancies)
            named.append((display, doc))
        kind = 'merged' if variant_index is None else f'variant-{variant_index}'
        paths = write_guide_buildfiles(
            out_dir, guide_slug or base, named, source=source_url, kind=kind,
            directory=export_dir if not override else None)
        for path in paths:
            print(f'.build {path}', file=sys.stderr)
        return paths[0] if paths else None
    except Exception as e:  # noqa: BLE001 - .build is a bonus, never fatal
        print(f'note: could not write .build: {e}', file=sys.stderr)
        return None


# -- shared output ----------------------------------------------------------

def _output(meta, slug, idx, args, out_dir, game='poe2', label=None,
            planner_source=None, guide_name=None):
    from .planner_files import ExportError, ExportManifest, guide_export_dir

    # Directory outputs are roots, even when they do not exist yet. Retain
    # the explicit single-file form used by guide2pob-sync and older scripts.
    output = os.path.expanduser(args.out) if args.out else None
    explicit_file = (output and not out_dir and not os.path.isdir(output)
                     and (os.path.isfile(output) or output.lower().endswith('.txt')))
    lslug = _label_slug(label)
    suffix = f'-{lslug}' if lslug else f'-v{idx}' if idx is not None else ''
    export_dir = None
    if explicit_file:
        export_dir = os.path.dirname(os.path.abspath(output))
        stem, extension = os.path.splitext(os.path.basename(output))
        code_extension, xml_extension = extension, '.xml'
        code_type, xml_type = 'explicit-code', 'explicit-xml'
        if extension.casefold() == '.xml':
            raise ExportError('Use an explicit .txt output path, not an XML path')
    elif output or out_dir:
        export_dir = str(guide_export_dir(out_dir or output, slug))
        stem = os.path.basename(export_dir) + suffix
        code_extension, xml_extension = '.pob.txt', '.pob.xml'
        code_type, xml_type = 'pob-code', 'pob-xml'
    else:
        stem = slug + suffix
        code_extension, xml_extension = '.pob.txt', '.pob.xml'
        code_type, xml_type = 'pob-code', 'pob-xml'

    source = getattr(args, 'source', None)
    kind = 'merged' if idx is None else f'variant-{idx}'
    code_path = None
    portable_xml_path = stem + xml_extension
    if export_dir:
        manifest = ExportManifest(export_dir, source=source, slug=slug, kind=kind)
        entries = [(code_extension, meta['code'].encode('utf-8'), code_type)]
        if args.xml:
            entries.append((xml_extension, meta['xml'].encode('utf-8'), xml_type))
        paths = manifest.write_group(stem, entries)
        code_path = str(paths[0])
        print(f'wrote {code_path}', file=sys.stderr)
        if args.xml:
            portable_xml_path = str(paths[1])
            print(f'wrote {portable_xml_path}', file=sys.stderr)
        else:
            portable_xml_path = os.path.splitext(code_path)[0] + '.xml'
        if not explicit_file:
            manifest.cleanup({entry[2] for entry in entries})
        manifest.save()
    if args.print_code or not code_path:
        print(meta['code'])

    # Planner files are portable exports independent of the native PoB save.
    if game == 'poe2' and getattr(args, 'buildfile', False):
        _emit_buildfile(meta['xml'], portable_xml_path, args,
                        planner_source=planner_source, guide_slug=slug,
                        guide_name=guide_name or slug, variant_index=idx,
                        variant_label=label, export_dir=export_dir)

    saved_path = None
    if game == 'poe2' and getattr(args, '_pob_builds_dir', None) and args.save_pob:
        import_dir = os.path.join(args._pob_builds_dir, 'Imported Guides')
        try:
            os.makedirs(import_dir, exist_ok=True)
            native_path = os.path.join(import_dir, f'{slug}{suffix}.xml')
            # Reload after the independent planner export, which may have
            # added records to this same manifest.
            native_manifest_dir = export_dir or guide_export_dir(
                _default_export_root(), slug)
            native_manifest = ExportManifest(native_manifest_dir, source=source,
                                             slug=slug, kind=kind)
            if native_manifest.write_native(native_path, meta['xml'].encode('utf-8'),
                                            force=getattr(args, 'force', False)):
                saved_path = native_path
                print(f'saved  {saved_path}', file=sys.stderr)
        except (OSError, ExportError) as exc:
            print(f'warning: could not save native PoB build: {exc}', file=sys.stderr)
    if args.upload or args.open:
        if args.open and saved_path and getattr(args, '_pob_exe', None):
            # Signal main() to launch PoB2 once after all sources are done.
            args._should_open_pob2 = True
        else:
            _print_pobbin(meta['code'], open_in_pob=args.open, game=game)


def _print_pobbin(code, open_in_pob=False, game='poe2'):
    try:
        info = upload_pobbin(code)
    except UploadError as e:
        print(f'pobb.in upload failed: {e}', file=sys.stderr)
        return
    print(f"pobb.in:  {info['url']}")
    proto_url = info.get('pob2_url', '')
    if game == 'poe1':
        # PoE1 uses pob:// (not pob2://)
        proto_url = f"pob://pobbin/{info['id']}"
    print(f"open PoB: {proto_url}")
    if open_in_pob:
        _open_url(proto_url)


def _open_pob2(exe_path):
    """Launch the PoB2 executable (build appears in the saved list)."""
    try:
        if sys.platform == 'win32':
            os.startfile(exe_path)  # noqa: S606
        elif sys.platform == 'darwin':
            subprocess.run(['open', exe_path], check=False)
        else:
            subprocess.Popen([exe_path])
    except OSError as e:
        print(f'could not launch {exe_path}: {e}', file=sys.stderr)


def _open_url(url):
    """Open a URL via the OS handler."""
    try:
        if sys.platform == 'win32':
            os.startfile(url)  # noqa: S606
        elif sys.platform == 'darwin':
            subprocess.run(['open', url], check=False)
        else:
            subprocess.run(['xdg-open', url], check=False)
    except OSError as e:
        print(f'could not open {url}: {e}', file=sys.stderr)


def _write(path, text):
    with open(path, 'w', encoding='utf-8') as f:
        f.write(text)


# -- Maxroll helpers ---------------------------------------------------------

def _run_maxroll(source, args):
    """Process a Maxroll build guide or planner URL."""
    pob = _load_pob(args)
    try:
        profile, planner, guide_html = load_build_maxroll(source)
    except MaxrollScrapeError as e:
        print(f'error: {e}', file=sys.stderr)
        return 2

    p_vars = passive_variants(planner)
    e_vars = equipment_variants(planner)
    s_steps_list = skill_steps(planner)
    n = len(p_vars)

    name = profile.get('name') or planner.get('name') or 'build'
    print(f'build: {name}  ({n} passive variant{"s" if n != 1 else ""})',
          file=sys.stderr)
    print('game:  PoE2', file=sys.stderr)

    titles = [variant.get('name') or f'Tree {i + 1}'
              for i, variant in enumerate(p_vars)]
    slug = slug_from_url_maxroll(source) or os.path.splitext(os.path.basename(source))[0] or 'build'

    notes_parts = [name, source]
    if guide_html:
        desc = build_description(guide_html)
        if desc and desc.lower() != name.lower():
            notes_parts.append(desc)
        gt = guide_text_maxroll(guide_html)
        if gt:
            notes_parts.append(gt)
    if titles:
        lines = ['Passive variants:'] + [f'  {i}: {t}' for i, t in enumerate(titles)]
        notes_parts.append('\n'.join(lines))
    notes = '\n\n'.join(p for p in notes_parts if p)

    if args.info:
        print(f'name:     {name}')
        print(f'slug:     {slug}')
        print(f'game:     PoE2')
        if guide_html:
            desc = build_description(guide_html)
            if desc and desc.lower() != name.lower():
                print(f'summary:  {desc[:120]}')
        try:
            _info = _resolve_maxroll(planner, profile, args.cls, args.ascendancy)
            print(f'class:    {_info["class_name"]} / {_info["ascend_name"]}')
        except ValueError:
            asc_raw = planner.get('ascendancy', '')
            print(f'class:    {asc_raw} (unresolved - use --ascendancy)')
        try:
            progression = _tree_progression(planner, progression_order=not args.no_reorder)
        except ValueError as e:
            print(f'error: {e}', file=sys.stderr)
            return 1
        print(f'tree snapshots: {len(progression)}')
        for i, (title, history, _) in enumerate(progression):
            main, second = _parse_history(history)
            print(f'  [{i}] {title}: {len(main) + len(second)} nodes')
        print(f'skill sets: {len(s_steps_list)}')
        print(f'equipment sets: {len(e_vars)}')
        return 0

    if args.json:
        json.dump(planner, sys.stdout, indent=1)
        return 0

    if args.merge:
        try:
            meta = convert_merged_maxroll(
                planner, profile, pob=pob,
                class_override=args.cls,
                ascendancy_override=args.ascendancy,
                level=args.level, titles=titles, notes=notes,
                progression_order=not args.no_reorder)
        except ValueError as e:
            print(f'error: {e}', file=sys.stderr)
            return 1
        print(f"# merged: {meta['class']} / {meta['ascendancy']}  "
              f"- {meta['variant_count']} trees, {meta['skill_set_count']} skill sets, "
              f"{meta['item_set_count']} equipment sets, tree {meta['tree_version']}",
              file=sys.stderr)
        _output(meta, slug, None, args, None, game='poe2',
                planner_source=('maxroll', planner, not args.no_reorder),
                guide_name=name)
        return 0

    # A standalone export selects the final tree of a passive route, using
    # the corresponding skill/equipment index (or last available set).
    if not n:
        print('error: no passive variants', file=sys.stderr)
        return 1
    variant_arg = args.variant if args.variant is not None else str(n - 1)
    if variant_arg == 'all':
        indices = list(range(n))
    else:
        try:
            indices = [int(variant_arg)]
        except ValueError:
            print(f'error: bad --variant {variant_arg!r}', file=sys.stderr)
            return 2

    out_dir = args.out if (args.out and len(indices) > 1) else None
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)

    rc = 0
    for idx in indices:
        title = titles[idx] if 0 <= idx < len(titles) else None
        try:
            meta = convert_maxroll(
                planner, profile, variant_idx=idx, pob=pob,
                class_override=args.cls,
                ascendancy_override=args.ascendancy,
                level=args.level, title=title, notes=notes)
        except ValueError as e:
            print(f'error: phase {idx}: {e}', file=sys.stderr)
            rc = 1
            continue
        print(f"# phase {idx} \"{title or ''}\": {meta['class']} / "
              f"{meta['ascendancy']}  - {meta['node_count']} nodes, "
              f"{meta['skill_count']} skill groups, tree {meta['tree_version']}",
              file=sys.stderr)
        _output(meta, slug, idx, args, out_dir, game='poe2',
                label=title, guide_name=name)
    return rc


def _parse_history(history):
    """Extract set-1 node IDs from a Maxroll passive history (for --info)."""
    from .convert_maxroll import _parse_history as _ph
    return _ph(history)


# -- dispatch ----------------------------------------------------------------

def _process_one(source, args):
    """Process a single source URL/file. Returns an exit code (0=ok, 1=err, 2=fatal)."""
    args.source = source  # make source available to helpers that read args.source

    if _is_maxroll(source):
        return _run_maxroll(source, args)

    try:
        doc, html = load_build(source)
    except ScrapeError as e:
        print(f'error: {e}', file=sys.stderr)
        return 2

    variants = build_variants(doc)
    if not variants:
        print('error: build has no variants', file=sys.stderr)
        return 2

    if args.info:
        _print_info(doc, html, source)
        return 0

    if args.json:
        json.dump(doc, sys.stdout, indent=1)
        return 0

    name = doc.get('name', 'build')
    n = len(variants)
    print(f'build: {name}  ({n} variant{"s" if n != 1 else ""})',
          file=sys.stderr)

    game = args.game or _detect_game(source)
    print(f'game:  PoE{"1" if game == "poe1" else "2"}', file=sys.stderr)

    slug = _mobalytics_slug(source, name)

    if game == 'poe1':
        return _run_poe1(doc, html, args, slug)
    return _run_poe2(doc, html, args, slug)


def main(argv=None):
    args = _build_parser().parse_args(argv)

    from .planner_files import ExportError

    results = []  # list of (source, exit_code)
    for source in args.source:
        if len(args.source) > 1:
            print(f'\n--- {source} ---', file=sys.stderr)
        try:
            result = _process_one(source, args)
        except (ExportError, OSError) as exc:
            print(f'error: {exc}', file=sys.stderr)
            result = 1
        results.append((source, result or 0))

    if len(results) > 1 and not args.info:
        ok = sum(1 for _, r in results if r == 0)
        fail = len(results) - ok
        print(f'\n--- summary: {ok} ok'
              + (f', {fail} failed' if fail else '')
              + ' ---', file=sys.stderr)
        if fail:
            for src, r in results:
                if r:
                    print(f'  failed: {src}', file=sys.stderr)

    if getattr(args, '_should_open_pob2', False):
        print('opening Path of Building...', file=sys.stderr)
        _open_pob2(args._pob_exe)

    return max(r for _, r in results) if results else 0


if __name__ == '__main__':
    sys.exit(main())
