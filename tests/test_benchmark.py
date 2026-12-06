import io
import unittest
from unittest.mock import patch
from lemonmesh.benchmark import events, measure, summarize


class Response(io.BytesIO):
    headers = {"Content-Type": "text/event-stream", "X-LemonMesh-Node": "test"}


class BenchmarkTests(unittest.TestCase):
    def test_multiline_sse_comments_and_incomplete_tail(self):
        stream = io.BytesIO(b': hello\r\ndata: {"a":\r\ndata: 1}\r\n\r\ndata: incomplete')
        self.assertEqual(list(events(stream)), ['{"a":\n1}'])

    def test_role_delta_not_counted_as_first_text_and_usage_not_chunk_count(self):
        body = (b'data: {"choices":[{"delta":{"role":"assistant","content":null}}]}\n\n'
                b'data: {"choices":[{"delta":{"content":"hello world"}}]}\n\n'
                b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
                b'data: {"choices":[],"usage":{"completion_tokens":7}}\n\n'
                b'data: [DONE]\n\n')
        with patch('lemonmesh.benchmark.build_opener') as opener, patch(
                'lemonmesh.benchmark.time.perf_counter', side_effect=[10, 12, 14]):
            opener.return_value.open.return_value = Response(body)
            row = measure('http://localhost/v1', {})
        self.assertEqual(row['first_text_seconds'], 2)
        self.assertEqual(row['total_seconds'], 4)
        self.assertEqual(row['completion_tokens'], 7)
        self.assertEqual(row['effective_tokens_per_second'], 1.75)

    def test_truncated_stream_is_failure(self):
        with patch('lemonmesh.benchmark.build_opener') as opener:
            opener.return_value.open.return_value = Response(
                b'data: {"choices":[{"delta":{"content":"hello"}}]}\n\n')
            with self.assertRaises(ValueError):
                measure('http://localhost/v1', {})

    def test_missing_usage_does_not_invent_tokens(self):
        with patch('lemonmesh.benchmark.build_opener') as opener:
            opener.return_value.open.return_value = Response(
                b'data: {"choices":[{"delta":{"content":"hello"},"finish_reason":"stop"}]}\n\n'
                b'data: [DONE]\n\n')
            row = measure('http://localhost/v1', {})
        self.assertIsNone(row['completion_tokens'])
        self.assertIsNone(row['effective_tokens_per_second'])

    def test_failures_are_excluded_from_latency_but_counted(self):
        rows = [{"route": "direct", "pair": 0, "ok": False},
                {"route": "gateway", "pair": 0, "ok": True, "total_seconds": 3,
                 "first_text_seconds": 1, "answer_sha256": "x"}]
        summary = summarize(rows)
        self.assertEqual(summary['direct']['failures'], 1)
        self.assertIsNone(summary['direct']['total_seconds_median'])
        self.assertIsNone(summary['paired_total_delta_seconds_median'])


if __name__ == '__main__':
    unittest.main()
