import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import auto_update as updater, cloud_report
from tools.server_depot import PINNED_STOCK
from tests.test_auto_update import REPO, full_report, stable


NEW_COUNTS = {'shooter_desired': 1399, 'engine_desired': 21}


class TranslationCountTests(unittest.TestCase):
    def test_channel_accepts_previous_and_current_reviewed_counts_only(self):
        with patch.object(updater, 'DESIRED_COUNTS', NEW_COUNTS, create=True):
            for counts in ({'shooter_desired': 1243, 'engine_desired': 21},
                           {'shooter_desired': 1357, 'engine_desired': 21},
                           {'shooter_desired': 1396, 'engine_desired': 21},
                           {'shooter_desired': 1483, 'engine_desired': 33},
                           {'shooter_desired': 1484, 'engine_desired': 33},
                           {'shooter_desired': 1484, 'engine_desired': 40}, NEW_COUNTS):
                value = stable()
                value['build'].update(counts)
                try:
                    updater.validate_channel(value, {'schema': 1}, REPO)
                except ValueError as exc:
                    self.fail(f'previous/current release must remain readable: {exc}')
            value['build']['shooter_desired'] -= 1
            with self.assertRaises(ValueError):
                updater.validate_channel(value, {'schema': 1}, REPO)

    def test_live_counts_match_reviewed_datasets(self):
        data = Path(__file__).resolve().parents[1] / 'data'
        counts = {'shooter_desired': 1490, 'engine_desired': 40}
        self.assertEqual(updater.DESIRED_COUNTS, counts)
        for name, key in (('shootergame', 'shooter_desired'), ('engine', 'engine_desired')):
            desired = json.loads((data / f'{name}_ru.json').read_text(encoding='utf-8'))
            self.assertEqual(len(desired), counts[key])

    def test_success_writes_current_reviewed_counts(self):
        with patch.object(updater, 'DESIRED_COUNTS', NEW_COUNTS, create=True):
            updated = updater.update_stable(stable(), full_report(), None)
        self.assertEqual({key: updated['build'][key] for key in NEW_COUNTS}, NEW_COUNTS)

    def test_release_manifest_carries_verified_report_counts(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            pak = root / updater.PAK_NAME
            pak.write_bytes(b'verified fixture')
            report = full_report()
            report['final_pak'] = {'size': pak.stat().st_size, 'sha256': hashlib.sha256(pak.read_bytes()).hexdigest()}
            report['translation_counts'] = NEW_COUNTS.copy()
            updater.stage_release(root, REPO, '1.0.4', 'c' * 40, report, pak, 'live-build-report.json')
            manifest = json.loads((root / 'work/release-staging/v1.0.4/release-manifest.json').read_text())
            self.assertEqual({key: manifest['build'][key] for key in NEW_COUNTS}, NEW_COUNTS)

    def test_live_report_requires_all_current_desired_values(self):
        build = {
            'profile': 'live', 'counts': NEW_COUNTS.copy(),
            'source': {'kind': 'steam-dedicated-server', 'manifest': '1', 'app_id': '2430930',
                       'depot_id': '2430931', 'downloaded_bytes': 10},
            'translation_validation': {'status': 'PASS', 'issues': 0},
            'package': {'list_info_unpack': 'PASS'},
            'stock_input_validation': {key: {'status': 'PASS'} for key in PINNED_STOCK},
            'resources': {}, 'pak_size': 12, 'pak_sha256': 'a' * 64,
        }
        for name, total in (('ShooterGame', NEW_COUNTS['shooter_desired']), ('Engine', 21)):
            build['resources'][name] = {
                'classification': {'corrections': total, 'additions': 0, 'already_correct': 0,
                                   'missing': 0, 'source_changed': 0},
                'desired_verification': {'expected': total, 'actual': total, 'mismatches': 0},
            }
        probe = {'manifest_id': '1'}
        with patch.object(cloud_report, 'DESIRED_COUNTS', NEW_COUNTS, create=True):
            try:
                report = cloud_report.make_live_report(build, {'result': 'PASS', 'count': 230}, probe,
                    fingerprint='f' * 64, commit='c' * 40, run_id='1', previous_sha=None)
            except RuntimeError as exc:
                self.fail(f'complete extended translation batch must pass: {exc}')
            self.assertEqual(report['translation_counts'], NEW_COUNTS)
            broken = copy.deepcopy(build)
            broken['resources']['ShooterGame']['desired_verification']['actual'] -= 1
            with self.assertRaises(RuntimeError):
                cloud_report.make_live_report(broken, {'result': 'PASS', 'count': 230}, probe,
                    fingerprint='f' * 64, commit='c' * 40, run_id='1', previous_sha=None)
