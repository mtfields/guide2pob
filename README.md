# guide2pob

[![CI](https://github.com/mtfields/guide2pob/actions/workflows/ci.yml/badge.svg)](https://github.com/mtfields/guide2pob/actions/workflows/ci.yml)

Convert [Mobalytics](https://mobalytics.gg/poe-2) and [Maxroll](https://maxroll.gg/poe2)
Path of Exile build guides into [Path of Building](https://pathofbuilding.community/) import codes.

Build guides rarely ship with a PoB export. guide2pob scrapes the guide's structured build data
(passive tree, skill gems, equipment) straight from the page and **reconstructs a PoB import code**
from it.

## Features

- **Mobalytics** (PoE1 + PoE2) and **Maxroll** (PoE2) build guide support.
- **Scrape** any public guide URL - no login, no browser automation, no API key.
- **Convert** every build variant / phase into a Path of Building import code.
- **Auto-detect** class and ascendancy from the allocated passive nodes.
- **Merge** all variants into one build with switchable Tree specs, Item Sets, and Skill Sets.
- **Guide text** injected into PoB Notes so the full write-up travels with the build.
- **Path of Building integration** (optional) - uses a local PoB2 install for accurate gem names,
  unique item base types, and the current tree version.
- Python 3.9+ with no required runtime dependencies; optional Mobalytics HTTP support.

## Install

```sh
git clone https://github.com/mtfields/guide2pob
cd guide2pob
pip install -e .          # provides the `guide2pob` command
```

For Mobalytics guides that return HTTP 403, install the optional HTTP client
in the same Python environment used to run guide2pob:

```sh
python -m pip install -e '.[mobalytics]'
```

The converter tries the standard library first and retries a 403 once with
`curl_cffi` when installed. Other HTTP failures are reported normally.
If retrieval is still denied, use a locally saved copy of a public guide
instead.

Or run it without installing:

```sh
python -m guide2pob <url>
```

## Usage

```sh
# Convert a Mobalytics build (all variants merged, default)
guide2pob https://mobalytics.gg/poe-2/builds/ronarray-minion-lich

# Convert a Maxroll build guide
guide2pob https://maxroll.gg/poe2/build-guides/disciple-of-varashta-plant-build-guide

# Convert a specific variant/phase by index
guide2pob <url> --no-merge --variant 1 -o build.txt

# Convert every variant into ./out/<guide-slug>/ as separate builds
guide2pob <url> --no-merge --variant all -o out/

# Upload to pobb.in and print a shareable link (opt-in)
guide2pob <url> --upload

# Import a previously exported Maxroll planner JSON
guide2pob ~/Downloads/planner.json --no-save-pob
```

### Portable exports

By default each guide gets its own folder at
`~/guide2pob-exports/<guide-slug>/`, containing:

- `<guide-slug>.pob.txt`: encoded import code.
- `<guide-slug>.pob.xml`: portable native build XML (identical to the automatic PoB copy).
- With `--buildfile`: one or more named `.build` files for the in-game
  Build Planner website.
- `.guide2pob-exports.json`: SHA-256 hashes and ownership of generated
  portable files, plus the last generated native PoB copy.

Non-merged imports append the variant label or index to the guide slug before
`.pob.txt` and `.pob.xml`. The automatic PoB copy retains its native `.xml`
filename. Older portable exports with generic names are left untouched.
Use `-o DIR` to change the export root, even if it does not yet exist.
For existing single-build scripts, an explicit `-o build.txt` still writes
that file and its sibling XML, with opted-in planner files alongside.
`--xml` is retained for compatibility and is now the default;
`--no-xml` suppresses only the portable XML copy.
No existing downloads or old BuildPlanner exports are moved or removed.

### Reimport protection

Reimports compare local bytes to the hashes of the last generated files,
not to the new guide contents. Untouched generated exports are refreshed
in place; identical owned outputs are not rewritten. Modified or untracked
portable files are preserved, and the new export receives a numeric suffix.
A PoB code/XML pair always shares the same suffix. Complete merged reimports
remove only obsolete, unchanged files in the refreshed export category.
Skipping XML or Build Planner generation does not delete prior exports;
individual variant imports do not clean up other variants. Version 1
Build Planner manifests migrate automatically. Untracked older files are
not assumed to be generated just because their names match.

Native PoB copies are protected separately. An unchanged tracked copy can
be replaced; an identical existing copy can be adopted without rewriting.
A modified or untracked native copy is preserved and a warning identifies
the path; the new XML remains in the portable folder. Use `--force` to
explicitly replace the native copy, not to overwrite protected portable
files. Native copies are never automatically deleted. Close PoB before
reimporting: protection detects local edits but is not a lock against a
concurrent writer. A malformed export manifest stops the affected export
rather than guessing file ownership.

### Local builds and Linux Flatpak

After launching the PoE2 Flatpak at least once, guide2pob detects the standard
Builds directory under its userdata folder. The Builds directory belonging
to the selected PoB installation takes precedence over generic Documents
paths when both exist. An explicit `POB2_BUILDS_PATH` still takes precedence
as the Builds root. Saved guide XML is placed in its `Imported Guides`
subfolder, created automatically on the first successful save. A missing
Builds directory is reported as a warning rather than silently skipping
automatic saving. Previously saved builds are not moved or deleted.

PoB caches its build list. To refresh without restarting, navigate into
`Imported Guides` from the Builds root (or leave and re-enter the folder
if it is already open). If the new folder is not visible on the first
import, open PoB's Options from the build selection screen and click Save
to rescan the root. Close any build being regenerated before importing it
again, to avoid PoB overwriting the new file on save or exit.

Local Mobalytics HTML/JSON inputs use the input filename (or the guide name
for generic filenames such as `build.html`) instead of always saving as
`build.xml`. Converting a source again refreshes only an unchanged or explicitly forced
native copy, as described above.

### Mobalytics PoE2 guide priorities

Explicit passive and ascendancy priorities are written as per-node notes,
and gem priorities are written as per-gem notes scoped to the associated
active skill. Current PoB2 versions display author notes in tooltips and
allow editing with Shift+right-click. Each imported variant retains its own
ordering. The build Notes tab also lists all priorities, including entries
that cannot be matched to an allocated node or an imported gem. Unranked
entries are not given invented priorities. Maxroll continues to preserve its
allocation history and guide notes rather than inferring a separate ranking.

### Maxroll campaign progression

Merged builds preserve each passive route and its cumulative allocation steps
as separate Tree specs, while the Skills and Items tabs retain their own
named sets. These lists need not have the same lengths. Tree step numbers
describe the planner's allocation history, not campaign acts. Attribute and
jewel selections use the final choices supplied by Maxroll for nodes already
allocated in each snapshot. Verify character and gem levels in PoB.

On Linux, the Rusty Path of Building 2 data directory, including the standard
Flathub installation, is detected automatically after PoB has been launched.
Use `--pob-path` or `POB2_PATH` to override detection. Upload/open is opt-in;
the import code and XML are written locally by default. For portable exports
without the native PoB copy, use `--no-save-pob`.

`--no-merge --variant N` exports the final tree for passive route N, selecting
equipment and skills by index (or the last available set). Use merged mode
for complete progression and independent selection.

### Generate in-game .build files

PoE2 patch 0.5 added a native Build Planner that reads `.build` JSON files
from `Documents/My Games/Path of Exile 2/BuildPlanner/`. Format
spec: https://www.pathofexile.com/developer/docs/game

**In-game Build Planner export is opt-in.** Normal imports write the PoB
import code and XML into the portable guide folder and copy the XML to
the detected PoB Builds directory, without fetching the GGG passive-tree
export or writing a `.build` file.

Use `--buildfile` to additionally generate in-game `.build` files in the
same portable guide folder. The filename and internal display name use
the same build identifier and provider route label, for example
`Lightning Arrow Deadeye - Damage First.build` or
`Sunder Titan - Campaign.build`. The identifier is derived from an active
skill named in the guide title, otherwise its meaningful cleaned archetype
name (e.g. `Frost Wolf Oracle` rather than `Lunar Assault Oracle`).
Only generic/unnamed guides fall back to a consistently best-supported
active skill. Append the ascendancy (or base class) if it is not already present. No abbreviation
dictionary or provider-specific naming rules are required.
Upload the desired file to the official
Build Planner website, or copy it into the game's top-level BuildPlanner
directory for local discovery.

```sh
guide2pob <url> --buildfile
guide2pob <url> --buildfile --no-save-pob
guide2pob <url> --buildfile --buildfile-dir /path/to/export-root
```

Planner exports do not require saving to PoB's native Builds directory.
The installed PoB catalog is still used for accurate gem identities.
`--buildfile-dir` optionally chooses a separate export root; the
`<guide-slug>/` layout still applies. It does not enable export by itself.
Existing scripts using `--no-buildfile` remain valid. Existing flat exports
outside the new guide folders are left untouched.

The `.build` mirrors the official Mobalytics "Build Planner Export" schema:

- **Passives** — route checkpoints, including weapon-set modes,
  per-node priority notes and attribute allocation hints as supported by
  PoE2's Build Planner. Node string IDs come from GGG's
  [poe2-skilltree-export](https://github.com/grindinggear/poe2-skilltree-export).
- **Skills** — gem groups with `support_skills`, per-gem priority notes and
  a `level_interval` (see *progression* below). Gem IDs come from your local
  PoB2 install's `Data/Gems.lua`. Each recommended ranked support also includes
  its confirmed lower ranks (e.g. Chain III includes Chain I and II) for the
  same recommendation interval. Lower-rank alternatives are annotated; an
  explicitly recommended rank keeps its own notes. The in-game gem filter
  decides which ranks are available to cut; no character-level cutoff is
  inferred from uncut support gem tiers. Unranked or unresolved support
  families are left unchanged. This applies to both guide imports and the
  standalone .build exporter, not the saved PoB skill sets.
- **Inventory** — recommendations per slot with `additional_text` (the item's base
  and explicit mods), `level_interval`, and slot position. Uses the game's exact
  inventory IDs (e.g. `Helm1`, `BodyArmour1`, `Ring1`) rather than display
  names. Life/mana flasks and charms share `Flask1` with distinct horizontal
  coordinates, matching PoB2's game-derived inventory mapping.

Before writing any .build file the exporter validates the published GGG
format, inventory coordinates, interval bounds and overlapping passive or
equipment recommendations. Game IDs come from canonical PoB gem metadata
and GGG's passive tree; ambiguous/unresolved gems and missing passive IDs
are reported rather than guessed. Use `--buildfile --refresh-tree` if the
cached passive tree is stale. The published format documents passive
weapon modes 0–2; mode 3 remains in PoB XML but .build output is rejected
until that mode's loader compatibility is verified. Game acceptance still
requires testing with the actual client.

**Guide progression.** Merged Maxroll imports export each allocation/refund
route separately. Independent skill and equipment tracks are staged only
when their own explicit stage labels establish an increasing chronology.
Ambiguous independent alternatives are exported separately rather than
paired by passive checkpoint index. Mobalytics imports keep paired passive,
skill and equipment variants together, combining sufficiently overlapping,
increasing campaign trees and keeping ambiguous/endgame variants separate.
Overlap includes common and weapon-specific allocations, so changing a
node's weapon-set mode does not hide a genuine progression relationship.
However, live-game testing found that the client uses the first occurrence
of a passive ID for its allocation mode, even when that occurrence's level
interval has expired. The exporter therefore splits a rendered route only
at tree checkpoints where a previously recommended passive ID changes
between general points and weapon-specific points (or between weapon sets),
including changes after refund gaps. For example, Sunder Titan produces
`Campaign 1-30` and `Campaign 31+`. Choose the applicable build at the
indicated level; the labels describe switching recommendations, not a
guarantee that the author supplies a tree through the end of the campaign.
All passive, skill, support and equipment intervals are clipped to the
file's stage without changing the underlying recommendations or priority
numbers. A new weapon-only passive or same-mode refund does not trigger a
split. The final validator rejects conflicting modes even in disjoint
intervals.
Unambiguous consecutive act labels or contiguous level ranges also allow
larger respecs when the class/ascendancy is compatible and the passive
point budget increases. Unlabelled or ambiguous transitions still require
substantial overlap; endgame variants remain separate.
Where a matching GGG graph is available, Maxroll's grouped allocation
history and Mobalytics' main-tree priority lists guide a connected sequence
of individual passive allocations within each checkpoint. Estimated
character-level starts and bare-number tooltip annotations (e.g. `23`)
help distinguish forks in the route, even when several points become
available together. Common, each weapon set, and ascendancy points use
separate connected numbering sequences. All orderable small/travel nodes
are included. Previously allocated nodes retain their numbers;
refunded/reallocated nodes receive a new number. Respec connectors needed
to retain an existing path appear at the transition boundary. The exporter
never adds nodes outside the guide's selected tree. Ascendancy and
weapon-specific allocations keep their checkpoint timing. Authored notes
and attribute hints remain below the number; redundant provider ranking
headers are omitted for numbered nodes.
Temporary allocations receive a red `Refund at level N` tooltip line
immediately below their priority number. Passives that stay selected but
change point pools instead receive `Reallocate to Weapon Set N at level X`
(or a general-passive instruction). The applicable build description
includes each planned respec's affected node names and counts, grouped by
point pool and action, so the instructions remain accessible after the
old recommendations expire. Only actual transitions within an established
route generate these hints; unrelated alternatives are left unchanged.
Levels remain estimates, not mandatory respec milestones.
If connectivity cannot be established, the exporter warns and keeps the
affected checkpoint grouped rather than inventing an order.

Level intervals are inclusive. Removed or replaced recommendations expire;
unchanged adjacent recommendations are combined. Timing is approximate:
passive point estimates exclude ascendancy points and account for shared
weapon-set budgets and estimated quest rewards; clearly labelled stages
supply additional timing evidence. Active gem tier requirements still bound
skill recommendations, and support recommendations remain within their
parent skill's interval. No inferred route changes the saved PoB XML.
Check the results in game, especially refunds and same-mode reallocated
nodes; the experimental format does not specify every duplicate-ID case.
Switch to the next stage's build at a weapon-mode conflict boundary. Complete merged reimports replace their own unchanged generated files
and remove stale routes using a hidden per-guide export manifest. Untracked
files, manually edited files, other sources and individual variant exports
are preserved. Non-merged variant imports never perform stale-route cleanup.
Duplicate labels and occupied filenames get unique numeric suffixes.

The standalone exporter and non-merged imports retain their previous
snapshot behavior (largest or active tree, with approximate gem timing).
The standalone command retains its flat output layout.
To export the selections active in a saved PoB file, use
`guide2pob-buildfile --prefer active`.

`guide2pob-buildfile` (re)generates `.build` files for an existing Builds
directory. It recurses into subfolders (skipping `_backup*` / `_duplicates`)
and de-dupes by build name.

```sh
# Regenerate .build files for every build in the auto-detected PoB2 Builds dir
guide2pob-buildfile

# Preview without writing
guide2pob-buildfile --dry-run

# Custom source / destination
guide2pob-buildfile "C:\path\to\Builds" -o "C:\path\to\BuildPlanner"
```

### Customize a loot filter for a build

`guide2pob-filter` turns a NeverSink/FilterBlade base filter into a
build-tailored one. It installs the base filters from a zip (backing up any
existing `*.filter` to `_old_filters_<date>/` first), reads the build's
class/ascendancy/skills from its PoB2 XML to pick an archetype, and injects a
highlight block into NeverSink's OVERRIDE AREA (first-match-wins, so build gear
is loud regardless of strictness). The base filter is never edited in place.

```sh
# Install a base zip and customize the Strict filter for a build
guide2pob-filter --zip "0.5 witch campaign.zip" --build "ED Contagion" --strictness 3

# Reuse already-installed base filters (no zip)
guide2pob-filter --build "ED Contagion"

# No PoB build — classify manually
guide2pob-filter --zip base.zip --name "My Build" --archetype caster
```

Archetypes (`caster`, `minion`, `attack_armour`, `attack_bow`, `crossbow`) are
auto-detected from class/ascendancy and upgraded to `minion` when the build's
skills look summoner-y; override with `--archetype`. Output is written as
`<build name> [<strictness>].filter` into the PoE2 filter folder.

### Sync an existing PoB Builds folder

`guide2pob-sync` walks a Path of Building Builds directory, re-scrapes every
XML that contains a guide URL in its `<Notes>` block, and rewrites the ones
that substantively changed (ignoring PoB runtime state like `PlayerStat`
and `Buffs`). Originals are copied into `_backup_YYYYMMDD/` first.

Sync regenerates `<Notes>` from the source guide, so hand-written notes are
normally lost. To keep your own notes, wrap them in a marked block inside the
build's Notes and sync carries it across automatically (disable with
`--no-preserve-notes`):

```
=== USER NOTES (kept across guide2pob sync) ===
your own leveling reminders, gearing targets, etc.
=== END USER NOTES ===
```

```sh
# Refresh every build in the auto-detected PoB2 Builds dir
guide2pob-sync

# Or point at a specific directory and preview without writing
guide2pob-sync "C:\path\to\Path of Building (PoE2)\Builds" --dry-run

# Audit against a specific patch tag (default 0.5)
guide2pob-sync --target-patch 0.5
```

The report shows class/ascendancy, the patch number parsed from the title
or notes, and flags any builds tagged for a different patch.


Paste the resulting code into Path of Building 2:
**Import/Export build -> Import from Code**.

### Options

| Flag | Description |
|------|-------------|
| `--variant N` / `--variant all` | Which build variant/phase to convert (default: last/all merged). |
| `--merge` | Merge all variants into one build with switchable Tree specs, Item Sets, and Skill Sets (default: on). |
| `-o, --out PATH` | Export root (default: ~/guide2pob-exports), or explicit .txt file for a single build. |
| `--xml` / `--no-xml` | Write/skip the portable XML (default: on). |
| `--buildfile` / `--no-buildfile` | Enable/disable in-game Build Planner export (default: off). |
| `--buildfile-dir DIR` | Override the planner export root; defaults to the portable guide folder. |
| `--force` | Explicitly overwrite the native PoB copy; portable files remain protected. |
| `--upload` | Upload to [pobb.in](https://pobb.in) and print both a web link and a `pob2://` link. |
| `--open` | Open Path of Building; may upload to pobb.in (opt-in). |
| `-p, --print-code` | Print the import code to stdout even when `-o` is set. |
| `--info` | Print build name, variants, and class without converting. |
| `--json` | Dump the scraped build data as JSON and exit. |
| `--class NAME` | Override the detected class. |
| `--ascendancy NAME` | Override the detected ascendancy. |
| `--level N` | Character level to record (default: 90). |
| `--pob-path DIR` | Path of Building (PoE2) install directory. |
| `--no-pob` | Ignore any Path of Building install. |

### Path of Building integration

If a *Path of Building Community (PoE2)* install is found, guide2pob reads its
data files for accurate results. Detection order:

1. `--pob-path`
2. `POB2_PATH` environment variable
3. Common install locations.

Without an install, conversion still works but gem names are approximate and
you must pass `--ascendancy` so the class can be resolved.

## How it works

**Mobalytics** is a Next.js app that embeds the full build in a `window.__PRELOADED_STATE__`
blob in the page HTML. guide2pob extracts that blob and locates the build document.

**Maxroll** uses a Remix framework; build guide pages embed a planner link
(`/poe2/planner/<id>`), and the planner page contains the full structured build state in
`window.__remixContext`. guide2pob fetches both pages automatically from a guide URL.

In both cases each variant's passive tree, skill gems, and equipment are translated into
Path of Building XML, then zlib-deflated and base64-encoded into a PoB import code.
Passive node IDs are the same numeric values PoB uses, so the tree maps across directly.

## Accuracy and limitations

- **Passive tree** maps 1:1 and is reliable.
- **Gem names** come from Path of Building's own data when available; a gem
  shown red in PoB just needs a name touch-up.
- **Items** are reconstructed from guide data. Unique item base types are resolved
  from PoB data; rare items use a best-effort base type derived from the item metadata.
- Mobalytics may change its page structure; Maxroll similarly. If scraping breaks, open an issue.

This is an unofficial tool. Path of Exile and Path of Building are the
property of their respective owners.

## Development

```sh
git clone https://github.com/maxrenke/guide2pob
cd guide2pob
pip install -e .
python -m pytest
```

CI runs the test suite on Python 3.9-3.13 on Ubuntu and Windows.

## License

MIT - see [LICENSE](LICENSE).

### Offline import integration tests

The CLI integration suite uses synthetic Maxroll/Mobalytics documents and a
minimal temporary PoB installation plus a cached passive-tree export. It
checks local imports, mocked provider HTTP, progression, priority annotations,
weapon-set modes, generated XML/import codes and `.build` files, reimports,
batch failures, and opt-in/opt-out behavior without contacting live services.

Run it on its own with:

```sh
python -m unittest tests.test_import_integration -v
```

Run all tests with `python -m unittest discover -v`. GitHub Actions runs the
same suite on Ubuntu and Windows across the supported Python versions.

For real-provider regression captures, see [tests/fixtures/README.md](tests/fixtures/README.md).
The capture utility downloads guides through the normal importer or accepts saved
HTML. Regression replay runs offline and requires explicit review of semantic
expectations before adding a captured guide to CI.

### Gem identity compatibility

When a PoB2 installation is detected (or selected with `--pob-path`), the
Maxroll and Mobalytics converters use its `Data/Gems.lua` to emit the same
`nameSpec`, `gemId`, `skillId` and `variantId` fields as desktop PoB. This
preserves the identity of renamed and tiered support gems in other PoB code
importers as well. Without usable PoB data, or if a gem cannot be resolved
unambiguously, the existing name-only fallback remains available; no
unverified gem or skill identifiers are invented.
