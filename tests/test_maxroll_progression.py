"""Regression tests for independent Maxroll progression and grouped history."""
import base64
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET
import zlib

from guide2pob import cli, pobdata
from guide2pob.convert_maxroll import convert_merged, _parse_history
from guide2pob.scrape_maxroll import load_build
from tests.fixtures import sample_maxroll_planner


class MaxrollProgressionTests(unittest.TestCase):
    def planner(self):
        planner = sample_maxroll_planner()
        planner['passives']['variants'] = [
            {'name': 'Damage First', 'history': [
                {'add': [100, 200]}, {'add': [300]},
                {'remove': [200], 'add': [400, {'id': 500, 'set': 2}]},
            ], 'attributes': {'400': 1}},
            {'name': 'Speed First', 'history': [
                {'add': [100, 400]}, {'add': [300, {'id': 500, 'set': 2}]},
            ]},
        ]
        planner['skills']['steps'] = [
            {'name': 'Act 1', 'skills': []},
            {'name': 'Act 2', 'skills': []},
            {'name': 'Act 3', 'skills': []},
            {'name': 'Act 4', 'skills': []},
            {'name': 'Act 5', 'skills': []},
        ]
        planner['equipment']['variants'] = [
            {'name': 'Act 1', 'items': {}}, {'name': 'Act 3', 'items': {}},
        ]
        planner['widgetNotes'] = {'passives': {'root': {'children': [
            {'type': 'paragraph', 'children': [{'text': 'Choose damage first.'}]}
        ]}}}
        return planner

    def test_independent_sets_and_refunds(self):
        planner = self.planner()
        meta = convert_merged(planner, {'ascendancy': 'Witch3'})
        root = ET.fromstring(meta['xml'])
        specs = root.findall('./Tree/Spec')
        self.assertEqual(len(specs), 5)
        self.assertEqual([s.get('nodes') for s in specs],
                         ['100,200', '100,200,300', '100,300,400,500',
                          '100,400', '100,400,300,500'])
        self.assertEqual(specs[2].find('WeaponSet2').get('nodes'), '500')
        self.assertEqual(specs[0].find('./Overrides/AttributeOverride').get('dexNodes'), '')
        self.assertEqual(specs[2].find('./Overrides/AttributeOverride').get('dexNodes'), '400')
        self.assertEqual([s.get('title') for s in root.findall('./Skills/SkillSet')],
                         ['Act 1', 'Act 2', 'Act 3', 'Act 4', 'Act 5'])
        self.assertEqual([s.get('title') for s in root.findall('./Items/ItemSet')],
                         ['Act 1', 'Act 3'])
        self.assertEqual(meta['variant_count'], 5)
        self.assertIn('Choose damage first.', root.findtext('Notes'))
        self.assertEqual(zlib.decompress(base64.b64decode(meta['code'])).decode(), meta['xml'])

    def test_legacy_and_grouped_history(self):
        self.assertEqual(_parse_history([1, {'id': 2, 'set': 2}]), (['1'], ['2']))
        self.assertEqual(_parse_history([{'add': [1, 2]}, {'remove': [1]}]), (['2'], []))
        with self.assertRaises(ValueError):
            _parse_history([{'add': [1]}, {'remove': [2]}])
        with self.assertRaises(ValueError):
            _parse_history([{'unknown': [1]}])

    def test_empty_final_tree_fails(self):
        planner = self.planner()
        planner['passives']['variants'][0]['history'] = [{'add': [1]}, {'remove': [1]}]
        with self.assertRaisesRegex(ValueError, 'empty final'):
            convert_merged(planner, {'ascendancy': 'Witch3'})

    def test_local_json_and_info(self):
        planner = self.planner()
        planner['ascendancy'] = 'Witch3'
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'planner.json'
            path.write_text(json.dumps(planner), encoding='utf-8')
            self.assertEqual(load_build(str(path))[1]['passives'], planner['passives'])
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                rc = cli.main([str(path), '--no-pob', '--info'])
            self.assertEqual(rc, 0)
            self.assertIn('tree snapshots: 5', output.getvalue())
            self.assertIn('skill sets: 5', output.getvalue())
            self.assertIn('equipment sets: 2', output.getvalue())

    def test_upload_is_opt_in(self):
        args = cli._build_parser().parse_args(['https://maxroll.gg/poe2/planner/example'])
        self.assertFalse(args.open)
        self.assertFalse(args.upload)

    def test_installed_tree_lookup(self):
        with tempfile.TemporaryDirectory() as directory:
            tree = Path(directory) / 'TreeData' / '1_0'
            tree.mkdir(parents=True)
            (tree / 'tree.lua').write_text('nodes={[100]={}, [200] = {}}', encoding='utf-8')
            with patch.object(pobdata, '_DEFAULT_PATHS', [directory]), patch.dict('os.environ', {'POB2_PATH': ''}):
                self.assertEqual(pobdata.find_install(), directory)
            pob = pobdata.PoBData(directory)
            self.assertEqual(pob.passive_node_ids, {'100', '200'})
            from guide2pob.convert_maxroll import _validate_nodes
            with self.assertRaisesRegex(ValueError, 'Nodes absent'):
                _validate_nodes([100, 300], pob)
