import contextlib
import io
import json
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import urllib.error


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'packaging/bianbu-agent-memory-embedding-provision'
MAIN = runpy.run_path(str(SCRIPT))['main']
MODEL = 'qwen3-embedding-0.6b-q8_0'
Q4 = 'qwen3-embedding-0.6b-q4_0'
BASE = 'http://127.0.0.1:18790/v1/embed'
MODELS = BASE + '/models'
DOWNLOAD = MODELS + '/' + MODEL + '/download'
GOLDEN = ROOT / 'tests/data/embedding_parity_golden.json'
GOLDEN_VECTORS = json.loads(GOLDEN.read_text(encoding='utf-8'))['vectors']


def row(status, model=MODEL, **fields):
    return {'id': model, 'source_type': 'local_url', 'status': status, **fields}


class Clock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class ProvisionTest(unittest.TestCase):
    def execute(self, responses, *args, unit_state='loaded'):
        self.clock = Clock()
        self.calls = []
        self.unit_calls = []
        responses = iter(responses)

        def call(method, url, payload=None, timeout=30.0):
            self.calls.append((method, url, payload, timeout, self.clock.now))
            expected_method, expected_url, response = next(responses)
            self.assertEqual((method, url), (expected_method, expected_url))
            self.assertGreater(timeout, 0)
            if method == 'POST' and payload:
                self.assertEqual(payload['model'], MODEL)
            return response

        def systemctl(args, **kwargs):
            self.unit_calls.append((args, kwargs))
            state = unit_state
            if isinstance(state, Exception):
                raise state
            return subprocess.CompletedProcess(args, 0, stdout=state + '\n')

        output = io.StringIO()
        with (
            patch.dict(MAIN.__globals__, {'call': call, 'time': self.clock}),
            patch.object(subprocess, 'run', side_effect=systemctl),
            patch.object(sys, 'argv', [str(SCRIPT), '--golden', str(GOLDEN), *args]),
            contextlib.redirect_stdout(output),
        ):
            status = MAIN()
        self.assertEqual(list(responses), [])
        return status, output.getvalue()

    @staticmethod
    def models(status):
        return 'GET', MODELS, (200, [row('loaded', Q4), row(status)])

    @staticmethod
    def probe(vectors=GOLDEN_VECTORS):
        return 'POST', BASE + '/embeddings', (200, {'data': [{'embedding': v} for v in vectors]})

    def test_recovers_from_four_second_boot_race_before_downloading_q8(self):
        refused = ('GET', MODELS, (None, 'Connection refused'))
        status, output = self.execute([
            *([refused] * 4), self.models('available'),
            ('POST', DOWNLOAD, (200, {})),
            ('GET', DOWNLOAD, (200, {'status': 'downloading'})),
            ('GET', DOWNLOAD, (200, {'status': 'downloaded'})),
            ('POST', MODELS + '/load', (200, {})), self.probe(), self.models('loaded'),
        ])
        self.assertEqual(status, 0)
        self.assertEqual([call[4] for call in self.calls[:5]], [0, 1, 2, 3, 4])
        self.assertTrue(all(call[3] <= 3 for call in self.calls[:5]))
        self.assertEqual(self.calls[8][2]['extra_args'], MAIN.__globals__['DEFAULT_EXTRA_ARGS'])
        self.assertIn('parity: worst cosine 1.000000', output)

    def test_temporary_errors_stop_at_readiness_deadline(self):
        responses = [('GET', MODELS, (code, 'not ready')) for code in [None, 408, 429, 502, 503, 504] * 5]
        status, output = self.execute(responses, '--skip-if-gateway-unit-missing')
        self.assertEqual(status, 75)
        self.assertEqual(self.clock.now, 30)
        self.assertTrue(all(timeout <= min(3, 30 - when) for _, _, _, timeout, when in self.calls))
        self.assertIn('readiness', output)

    def test_only_a_confirmed_missing_unit_on_default_endpoint_is_skipped(self):
        absent = ('GET', MODELS, (None, 'Connection refused'))
        self.assertEqual(self.execute([absent], '--skip-if-gateway-unit-missing', unit_state='not-found')[0], 77)
        self.assertTrue(self.unit_calls)
        self.assertEqual(self.execute([absent] * 30, unit_state='not-found')[0], 75)
        self.assertFalse(self.unit_calls)
        self.assertEqual(self.execute(
            [absent] * 30, '--skip-if-gateway-unit-missing', unit_state=OSError('no system bus'),
        )[0], 75)
        self.assertEqual(self.execute(
            [('GET', 'http://127.0.0.1:9190/v1/embed/models', (None, 'Connection refused'))] * 30,
            '--skip-if-gateway-unit-missing', '--gateway', 'http://127.0.0.1:9190', unit_state='not-found',
        )[0], 75)
        self.assertFalse(self.unit_calls)
        self.assertEqual(self.execute(
            [absent] * 30, '--skip-if-gateway-unit-missing', '--gateway', 'http://127.0.0.1:18790',
            unit_state='not-found',
        )[0], 75)
        self.assertFalse(self.unit_calls)

    def test_bad_listing_or_missing_model_fails_without_writes(self):
        for result in [(401, {}), (403, {}), (404, {}), (200, {}), (200, [None]),
                       (200, [row('loaded', Q4)]), (200, [row('available', source_type='remote')]),
                       (200, [row('made-up')]), (200, [row('available'), row('available')])]:
            with self.subTest(result=result):
                self.assertEqual(self.execute([('GET', MODELS, result)])[0], 1)

    def test_managed_mode_requires_parity_and_cannot_skip(self):
        for flag in ("--no-verify", "--skip-if-gateway-unit-missing"):
            with self.subTest(flag=flag):
                with patch.object(sys, "argv", ["provision", "--managed", flag]), \
                     contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
                    MAIN()
                self.assertEqual(exc.exception.code, 2)

    def test_managed_classifies_readiness_and_preparation_separately(self):
        status, _ = self.execute([("GET", MODELS, (200, [row("loaded", Q4)]))], "--managed")
        self.assertEqual(status, 75)
        self.assertEqual(len(self.calls), 1)
        for retryable, expected in ((True, 76), (False, 1)):
            status, _ = self.execute([
                self.models("downloading"),
                ("GET", DOWNLOAD, (200, {"status": "error", "retriable": retryable})),
            ], "--managed")
            self.assertEqual(status, expected)

    def test_check_does_not_wait_or_change_gateway_state(self):
        self.assertEqual(self.execute([self.models('available')], '--check')[0], 0)
        self.assertEqual(self.execute([('GET', MODELS, (None, 'Connection refused'))], '--check')[0], 75)
        self.assertEqual(self.clock.now, 0)
        self.assertFalse(self.unit_calls)

    def test_download_worker_may_not_yet_have_marked_first_progress(self):
        status, _ = self.execute([
            self.models('available'), ('POST', DOWNLOAD, (200, {})),
            ('GET', DOWNLOAD, (200, {'status': 'available'})),
            ('GET', DOWNLOAD, (200, {'status': 'downloaded'})),
            ('POST', MODELS + '/load', (200, {})), self.probe(), self.models('loaded'),
        ])
        self.assertEqual(status, 0)

    def test_manual_rerun_can_recover_from_a_stale_permanent_download_error(self):
        status, _ = self.execute([
            self.models('error'), ('POST', DOWNLOAD, (200, {})),
            ('GET', DOWNLOAD, (200, {'status': 'error', 'retriable': False})),
            ('GET', DOWNLOAD, (200, {'status': 'downloaded'})),
            ('POST', MODELS + '/load', (200, {})), self.probe(), self.models('loaded'),
        ])
        self.assertEqual(status, 0)

    def test_concurrent_lazy_load_retries_without_unloading(self):
        self.assertEqual(self.execute([self.models('loading')])[0], 75)

    def test_existing_download_is_joined_and_load_uses_current_state(self):
        status, _ = self.execute([
            self.models('downloading'), ('GET', DOWNLOAD, (200, {'status': 'loaded'})),
            ('POST', MODELS + '/unload', (200, {})), ('POST', MODELS + '/load', (200, {})),
            self.probe(), self.models('loaded'),
        ])
        self.assertEqual(status, 0)

    def test_download_race_is_confirmed_before_joining(self):
        status, _ = self.execute([
            self.models('available'), ('POST', DOWNLOAD, (400, 'already downloading')),
            ('GET', DOWNLOAD, (200, {'status': 'downloading'})),
            ('GET', DOWNLOAD, (200, {'status': 'downloaded'})),
            ('POST', MODELS + '/load', (200, {})), self.probe(), self.models('loaded'),
        ])
        self.assertEqual(status, 0)
        status, _ = self.execute([
            self.models('available'), ('POST', DOWNLOAD, (403, 'forbidden')),
            ('GET', DOWNLOAD, (200, {'status': 'available'})),
        ])
        self.assertEqual(status, 1)
        status, _ = self.execute([
            self.models('available'), ('POST', DOWNLOAD, (503, 'restarting')),
            ('GET', DOWNLOAD, (None, 'Connection refused')),
        ])
        self.assertEqual(status, 75)

    def test_download_errors_obey_retriable_flag(self):
        for retryable, expected in [(True, 75), (False, 1), (None, 1)]:
            with self.subTest(retryable=retryable):
                status, _ = self.execute([
                    self.models('downloading'),
                    ('GET', DOWNLOAD, (200, {'status': 'error', 'error_code': 'mirror', 'retriable': retryable})),
                ])
                self.assertEqual(status, expected)

    def test_download_deadline_caps_post_and_all_polls(self):
        status, output = self.execute([
            self.models('available'), ('POST', DOWNLOAD, (200, {})),
            *[('GET', DOWNLOAD, (200, {'status': 'downloading'}))] * 2,
        ], '--download-timeout', '6')
        self.assertEqual(status, 75)
        self.assertEqual(self.clock.now, 6)
        self.assertEqual([call[3] for call in self.calls[1:]], [6, 6, 1])
        self.assertIn('download', output)

    def test_load_and_parity_failures_are_not_retryable(self):
        self.assertEqual(self.execute([
            self.models('downloaded'), ('POST', MODELS + '/load', (503, 'load failed')),
        ])[0], 1)
        for vectors in [[[-value for value in GOLDEN_VECTORS[0]], *GOLDEN_VECTORS[1:]],
                        [*GOLDEN_VECTORS[:-1], [float('nan')] * 1024],
                        [*GOLDEN_VECTORS[:-1], [0.0] * 1024]]:
            with self.subTest(expected_tail=vectors[-1][0]):
                status, output = self.execute([
                    self.models('downloaded'), ('POST', MODELS + '/load', (200, {})), self.probe(vectors),
                ])
                self.assertEqual(status, 1)
                self.assertNotIn('verified Gateway model', output)

    def test_missing_or_malformed_golden_does_not_report_success(self):
        with tempfile.TemporaryDirectory() as folder:
            absent = Path(folder) / 'absent.json'
            malformed = Path(folder) / 'malformed.json'
            malformed.write_text('{"texts":["probe"],"vectors":[]}', encoding='utf-8')
            for path in [absent, malformed]:
                with self.subTest(path=path):
                    status, output = self.execute([self.models('available')], '--golden', str(path))
                    self.assertEqual(status, 1)
                    self.assertIn('golden', output)

    def test_non_object_http_error_body_preserves_status(self):
        error = urllib.error.HTTPError(MODELS, 503, 'unavailable', {}, io.BytesIO(b'[]'))
        with patch('urllib.request.urlopen', side_effect=error):
            self.assertEqual(MAIN.__globals__['call']('GET', MODELS), (503, []))


if __name__ == '__main__':
    unittest.main()
