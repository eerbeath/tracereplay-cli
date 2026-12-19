import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / 'src'
sys.path.insert(0, str(SRC))

import replay_engine as engine
import tracereplay


def make_trace(**overrides):
    record = {'id': 't-1', 'method': 'get', 'url': 'http://127.0.0.1:9/x', 'status': 503}
    record.update(overrides)
    return engine.parse_trace(record, 1)


class ParseTraceTest(unittest.TestCase):
    def test_uppercases_method(self):
        self.assertEqual(make_trace().method, 'GET')

    def test_generates_id_from_line(self):
        trace = engine.parse_trace({'method': 'GET', 'url': 'http://x/y'}, 4)
        self.assertEqual(trace.trace_id, 'line-4')

    def test_requires_url(self):
        with self.assertRaises(engine.TraceError):
            engine.parse_trace({'method': 'GET'}, 2)


class ReadTracesTest(unittest.TestCase):
    def test_skips_blank_and_comment_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'traces.jsonl'
            path.write_text(
                '# capture\n\n'
                '{"id": "a", "method": "GET", "url": "http://x/1", "status": 500}\n'
                '{"id": "b", "method": "POST", "url": "http://x/2", "status": 200}\n',
                encoding='utf-8',
            )
            traces = engine.read_traces(path)
        self.assertEqual([trace.trace_id for trace in traces], ['a', 'b'])

    def test_reports_line_number(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'traces.jsonl'
            path.write_text('{not json}\n', encoding='utf-8')
            with self.assertRaises(engine.TraceError) as ctx:
                engine.read_traces(path)
        self.assertIn('line 1', str(ctx.exception))


class BackoffTest(unittest.TestCase):
    def test_doubles_per_retry(self):
        self.assertAlmostEqual(engine.backoff_delay(1), 0.25)
        self.assertAlmostEqual(engine.backoff_delay(3), 1.0)

    def test_caps_at_eight_seconds(self):
        self.assertEqual(engine.backoff_delay(12), 8.0)


class ReplayTest(unittest.TestCase):
    def test_retries_then_succeeds(self):
        codes = [503, 200]

        def send(trace):
            return codes.pop(0)

        result = engine.replay(make_trace(), send, max_retries=2, sleep=lambda _: None)
        self.assertEqual(result.outcome, 'replayed')
        self.assertEqual(len(result.attempts), 2)

    def test_exhausts_budget(self):
        result = engine.replay(make_trace(), lambda trace: 500, max_retries=1, sleep=lambda _: None)
        self.assertEqual(result.outcome, 'exhausted')
        self.assertEqual(len(result.attempts), 2)

    def test_abandons_client_error(self):
        result = engine.replay(make_trace(), lambda trace: 404, max_retries=3, sleep=lambda _: None)
        self.assertEqual(result.outcome, 'abandoned')

    def test_transport_error_is_retryable(self):
        def send(trace):
            raise OSError('connection refused')

        result = engine.replay(make_trace(), send, max_retries=1, sleep=lambda _: None)
        self.assertEqual(result.outcome, 'exhausted')
        self.assertEqual(result.attempts[0].error, 'connection refused')

    def test_healthy_trace_is_skipped(self):
        result = engine.replay(make_trace(status=200), lambda trace: 200, sleep=lambda _: None)
        self.assertEqual(result.outcome, 'skipped')
        self.assertEqual(result.attempts, [])


class CliTest(unittest.TestCase):
    def write_log(self, directory, lines):
        path = Path(directory) / 'failures.jsonl'
        path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
        return path

    def test_dry_run_lists_failures(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = self.write_log(
                tmp,
                [
                    '{"id": "a", "method": "GET", "url": "http://x/1", "status": 503}',
                    '{"id": "b", "method": "GET", "url": "http://x/2", "status": 200}',
                ],
            )
            buffer = StringIO()
            with redirect_stdout(buffer):
                code = tracereplay.main([str(log), '--dry-run'])
        self.assertEqual(code, 0)
        self.assertEqual(buffer.getvalue().strip(), 'a\tGET\thttp://x/1')

    def test_exit_code_after_exhaustion(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = self.write_log(
                tmp, ['{"id": "a", "method": "GET", "url": "http://x/1", "status": 500}']
            )
            with redirect_stdout(StringIO()):
                code = tracereplay.main(
                    [str(log), '--db', str(Path(tmp) / 'runs.sqlite3'), '--max-retries', '0'],
                    send=lambda trace: 500,
                    sleep=lambda _: None,
                )
        self.assertEqual(code, 1)

    def test_writes_summary_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = self.write_log(
                tmp, ['{"id": "a", "method": "GET", "url": "http://x/1", "status": 503}']
            )
            csv_path = Path(tmp) / 'summary.csv'
            with redirect_stdout(StringIO()):
                tracereplay.main(
                    [
                        str(log),
                        '--db',
                        str(Path(tmp) / 'runs.sqlite3'),
                        '--summary-csv',
                        str(csv_path),
                    ],
                    send=lambda trace: 200,
                    sleep=lambda _: None,
                )
            rows = csv_path.read_text(encoding='utf-8').splitlines()
        self.assertEqual(rows[0], 'trace_id,outcome,attempts,last_status')
        self.assertEqual(rows[1], 'a,replayed,1,200')


if __name__ == '__main__':
    unittest.main()
