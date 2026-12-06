import ssl
import unittest
from unittest.mock import patch
from urllib.request import Request, HTTPSHandler

from lemonmesh.gateway import open_upstream, _TLS_CONTEXT, NoRedirect


class TransportTests(unittest.TestCase):
    def test_requests_share_verified_tls_context_but_not_mutable_openers(self):
        with patch('lemonmesh.gateway.build_opener') as build:
            open_upstream(Request('http://127.0.0.1/health'), 2)
            open_upstream(Request('https://example.invalid/health'), 2)
        self.assertEqual(build.call_count, 2)
        contexts = []
        for call in build.call_args_list:
            handlers = call.args
            contexts.append(next(h._context for h in handlers if isinstance(h, HTTPSHandler)))
            self.assertTrue(any(isinstance(h, NoRedirect) for h in handlers))
        self.assertIs(contexts[0], contexts[1])
        self.assertIs(contexts[0], _TLS_CONTEXT)
        self.assertEqual(_TLS_CONTEXT.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(_TLS_CONTEXT.check_hostname)


if __name__ == '__main__':
    unittest.main()
