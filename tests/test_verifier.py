import copy
from concurrent.futures import ThreadPoolExecutor
import json
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, build_opener, ProxyHandler

from lemonmesh.native_worker import WorkerError
from lemonmesh.verifier import SessionManager, ProtocolError, make_verifier_server


class FakeBackend:
    """Protocol-only fixture. Native KV correctness is covered by the real probe."""
    model_sha256 = "a" * 64
    tokenizer_fingerprint = "b" * 64
    vocab_size = 1000
    ready = True

    def __init__(self):
        self.tokens = []
        self.resets = self.verifies = self.clears = 0

    def tokenize(self, prompt):
        return [10, 20]

    def reset(self, tokens):
        self.tokens = list(tokens)
        self.resets += 1

    def verify(self, draft, budget):
        self.verifies += 1
        expected = 100 + len(self.tokens) - 2
        accepted = 0
        while accepted < min(len(draft), budget) and draft[accepted] == expected + accepted:
            accepted += 1
        emitted = list(range(expected, expected + min(accepted + 1, budget)))
        self.tokens.extend(emitted)
        return dict(accepted=accepted, emitted=emitted, terminal=False,
                    position=len(self.tokens), kv_tail=len(self.tokens) - 1)

    def clear(self):
        self.tokens = []
        self.clears += 1

    def close(self):
        self.ready = False


def proposal(state, rid="block-1", draft=None):
    return {"request_id": rid, "expected_version": state["version"], "position": state["position"],
            "prefix_sha256": state["prefix_sha256"], "model_sha256": state["model_sha256"],
            "tokenizer_fingerprint": state["tokenizer_fingerprint"],
            "draft_tokens": [100, 101] if draft is None else draft}


class VerifierProtocolTests(unittest.TestCase):
    def setUp(self):
        self.backend = FakeBackend()
        self.now = [0]
        self.manager = SessionManager(self.backend, ttl=10, clock=lambda: self.now[0])
        self.open_body = {"request_id": "open-1", "prompt": "hello", "max_output_tokens": 8}
        self.state = self.manager.create(self.open_body)
        self.sid = self.state["session_id"]

    def assert_error(self, code, callback):
        with self.assertRaises(ProtocolError) as error:
            callback()
        self.assertEqual(error.exception.status, code)

    def test_creation_replay_does_not_reset_even_after_progress(self):
        self.manager.verify(self.sid, proposal(self.state))
        self.assertEqual(self.manager.create(self.open_body), self.state)
        self.assertEqual(self.backend.resets, 1)
        self.assertEqual(self.manager.get(self.sid)["version"], 1)

    def test_duplicate_verify_commits_once(self):
        body = proposal(self.state)
        with ThreadPoolExecutor(max_workers=2) as executor:
            replies = list(executor.map(lambda _: self.manager.verify(self.sid, body), range(2)))
        self.assertEqual(replies[0], replies[1])
        self.assertEqual(self.backend.verifies, 1)
        self.assertEqual(self.manager.get(self.sid)["version"], 1)

    def test_old_receipt_after_later_commit_does_not_rewind(self):
        first_body = proposal(self.state)
        first = self.manager.verify(self.sid, first_body)
        second = self.manager.verify(self.sid, proposal(first, "block-2", [103, 104]))
        self.assertEqual(self.manager.verify(self.sid, first_body), first)
        self.assertEqual(self.manager.get(self.sid)["version"], second["version"])
        self.assertEqual(self.backend.verifies, 2)

    def test_id_reuse_with_changed_content_rejected(self):
        body = proposal(self.state)
        self.manager.verify(self.sid, body)
        body["draft_tokens"] = [99]
        self.assert_error(409, lambda: self.manager.verify(self.sid, body))
        self.assertEqual(self.backend.verifies, 1)

    def test_all_state_fingerprints_checked_before_native_call(self):
        for field, value in [("expected_version", 1), ("position", 99), ("prefix_sha256", "wrong"),
                             ("model_sha256", "wrong"), ("tokenizer_fingerprint", "wrong")]:
            with self.subTest(field=field):
                body = proposal(self.state)
                body[field] = value
                self.assert_error(409, lambda: self.manager.verify(self.sid, body))
        self.assertEqual(self.backend.verifies, 0)

    def test_competing_different_requests_use_one_version(self):
        def invoke(rid):
            try:
                self.manager.verify(self.sid, proposal(self.state, rid))
                return 200
            except ProtocolError as error:
                return error.status
        with ThreadPoolExecutor(max_workers=2) as executor:
            self.assertEqual(sorted(executor.map(invoke, ["a", "b"])), [200, 409])
        self.assertEqual(self.backend.verifies, 1)

    def test_invalid_token_blocks_rejected_without_mutation(self):
        for tokens in ([], [-1], [1000], [True], [100] * 9):
            body = proposal(self.state, draft=tokens)
            self.assert_error(400, lambda: self.manager.verify(self.sid, body))
        self.assertEqual(self.backend.verifies, 0)

    def test_expiry_clears_native_state_and_receipts(self):
        self.now[0] = 11
        self.assert_error(410, lambda: self.manager.verify(self.sid, proposal(self.state)))
        self.assertEqual(self.backend.clears, 1)
        self.assertEqual(self.backend.tokens, [])
        reopened = self.manager.create(self.open_body)
        self.assertNotEqual(reopened["session_id"], self.sid)

    def test_only_one_active_session(self):
        self.assert_error(409, lambda: self.manager.create({**self.open_body, "request_id": "open-2"}))
        self.manager.delete(self.sid)
        self.assertEqual(self.backend.tokens, [])
        self.assertNotEqual(self.manager.create(self.open_body)["session_id"], self.sid)

    def test_oversized_prompt_and_context_budget_do_not_reset_engine(self):
        self.manager.delete(self.sid)
        self.assert_error(400, lambda: self.manager.create({**self.open_body, "prompt": "a" * 2049}))
        self.backend.tokenize = lambda _: [10] * 500
        self.assert_error(400, lambda: self.manager.create(self.open_body))
        self.assertEqual(self.backend.resets, 1)

    def test_budget_completion_and_replay(self):
        result = self.manager.verify(self.sid, proposal(self.state, draft=list(range(100, 108))))
        self.assertTrue(result["terminal"])
        self.assertEqual(result["remaining_tokens"], 0)
        self.assertEqual(len(result["emitted_tokens"]), 8)
        self.assert_error(409, lambda: self.manager.verify(self.sid, proposal(result, "late")))
        self.assertEqual(self.manager.verify(self.sid, proposal(self.state, draft=list(range(100, 108)))), result)

    def test_returned_reply_cannot_change_cached_receipt(self):
        body = proposal(self.state)
        result = self.manager.verify(self.sid, body)
        original = copy.deepcopy(result)
        result["emitted_tokens"].clear()
        self.assertEqual(self.manager.verify(self.sid, body), original)

    def test_inconsistent_native_result_invalidates_session(self):
        self.backend.verify = lambda *_: dict(accepted=0, emitted=[100], terminal=False, position=999, kv_tail=998)
        with self.assertRaises(WorkerError):
            self.manager.verify(self.sid, proposal(self.state))
        self.assertIsNone(self.manager.session)
        self.assertFalse(self.backend.ready)


class VerifierHTTPTests(unittest.TestCase):
    def setUp(self):
        self.manager = SessionManager(FakeBackend())
        self.server = make_verifier_server(self.manager, port=0, api_key="test-key")
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.opener = build_opener(ProxyHandler({}))

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def call(self, path, body=None, headers=None):
        req = Request(self.base + path, data=json.dumps(body).encode() if body is not None else None,
                      headers=headers or {"Authorization": "Bearer test-key", "Content-Type": "application/json"})
        return self.opener.open(req, timeout=3)

    def test_auth_and_browser_origin_rejection(self):
        for headers, expected in [({"Authorization": "wrong"}, 401),
                                  ({"Authorization": "Bearer test-key", "Origin": "http://example.test"}, 403)]:
            with self.assertRaises(HTTPError) as error:
                self.call("/health", headers=headers)
            self.assertEqual(error.exception.code, expected)
            error.exception.close()

    def test_lost_response_retry_does_not_commit_twice(self):
        with self.call("/sessions", {"request_id": "open", "prompt": "hello"}) as response:
            state = json.load(response)
        body = proposal(state)
        path = f"/sessions/{state['session_id']}/verify"
        # Receive headers but discard the committed response body.
        self.call(path, body).close()
        with self.call(path, body) as response:
            result = json.load(response)
        self.assertEqual(result["version"], 1)
        self.assertEqual(self.manager.backend.verifies, 1)

    def test_worker_failure_invalidates_session_and_reports_unavailable(self):
        with self.call("/sessions", {"request_id": "open", "prompt": "hello"}) as response:
            state = json.load(response)
        def failure(*_):
            self.manager.backend.close()
            raise WorkerError("test failure")
        self.manager.backend.verify = failure
        with self.assertRaises(HTTPError) as error:
            self.call(f"/sessions/{state['session_id']}/verify", proposal(state))
        self.assertEqual(error.exception.code, 503)
        error.exception.close()
        self.assertIsNone(self.manager.session)
        self.assertEqual(self.manager.metrics["native_failures"], 1)
        with self.assertRaises(HTTPError) as error:
            self.call("/health")
        self.assertEqual(error.exception.code, 503)
        error.exception.close()


if __name__ == "__main__":
    unittest.main()
