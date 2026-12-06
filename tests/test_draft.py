import struct
import tempfile
from pathlib import Path
import unittest

from lemonmesh.draft import generate_with_draft
from lemonmesh.gguf_metadata import tokenizer_signature
from lemonmesh.model_pool import SerialModelPool
from lemonmesh.verifier import SessionManager
from test_verifier import FakeBackend


class DraftFixture:
    def __init__(self, mode):
        self.mode, self.prefixes = mode, []
        self.resets = self.syncs = 0

    def tokenize(self, prompt):
        return [10, 20]

    def reset(self, tokens):
        self.resets += 1
        self.prefixes.append(list(tokens))

    def synchronize(self, tokens):
        self.syncs += 1
        self.prefixes.append(list(tokens))

    def generate(self, count):
        first = 100 + len(self.prefixes[-1]) - 2
        result = list(range(first, first + count))
        if self.mode == "wrong":
            result[0] = 999
        elif self.mode == "partial" and count > 1:
            result[1] = 999
        elif self.mode == "empty":
            return []
        return result


class DraftLoopTests(unittest.TestCase):
    def setUp(self):
        self.manager = SessionManager(FakeBackend())

    def call(self, path, body=None, method=None):
        if path == "/sessions":
            return self.manager.create(body)
        sid = path.split("/")[2]
        if method == "DELETE":
            return self.manager.delete(sid)
        return self.manager.verify(sid, body)

    def test_all_accept_partial_accept_and_full_rejection_resynchronize(self):
        for mode in ("correct", "partial", "wrong"):
            with self.subTest(mode=mode):
                draft = DraftFixture(mode)
                result = generate_with_draft(draft, self.call, "test", 9, 4)
                self.assertEqual(result["tokens"], list(range(100, 109)))
                self.assertEqual(draft.resets, 1)
                self.assertEqual(draft.syncs, len(result["blocks"]) - 1)
                for prefix in draft.prefixes:
                    self.assertEqual(prefix, [10, 20] + list(range(100, 100 + len(prefix) - 2)))
                self.assertIsNone(self.manager.session)

    def test_empty_draft_cleans_session(self):
        with self.assertRaises(ValueError):
            generate_with_draft(DraftFixture("empty"), self.call, "test", 8)
        self.assertIsNone(self.manager.session)

    def test_reset_comparison_mode_keeps_full_prefill(self):
        draft = DraftFixture("partial")
        result = generate_with_draft(draft, self.call, "test", 9, sync_mode="reset")
        self.assertEqual(result["tokens"], list(range(100, 109)))
        self.assertEqual(draft.resets, len(result["blocks"]))
        self.assertEqual(draft.syncs, 0)

    def test_prompt_tokenizer_mismatch_never_generates(self):
        draft = DraftFixture("correct")
        draft.tokenize = lambda _: [30]
        with self.assertRaisesRegex(ValueError, "tokenization mismatch"):
            generate_with_draft(draft, self.call, "test", 8)
        self.assertEqual(draft.prefixes, [])
        self.assertEqual(self.manager.backend.verifies, 0)
        self.assertIsNone(self.manager.session)

    def test_bad_commit_is_not_used_for_next_draft(self):
        draft = DraftFixture("correct")

        def corrupt(path, body=None, method=None):
            reply = self.call(path, body, method)
            if path.endswith("/verify"):
                reply["prefix_sha256"] = "invalid"
            return reply

        with self.assertRaisesRegex(ValueError, "Invalid verifier"):
            generate_with_draft(draft, corrupt, "test", 9)
        self.assertEqual(len(draft.prefixes), 1)
        self.assertIsNone(self.manager.session)

    def test_eos_stops_before_budget(self):
        backend = self.manager.backend
        verify = backend.verify

        def eos(tokens, budget):
            result = verify(tokens, budget)
            result["terminal"] = True
            return result

        backend.verify = eos
        result = generate_with_draft(DraftFixture("correct"), self.call, "test", 9, 1)
        self.assertEqual(len(result["tokens"]), 2)
        self.assertEqual(len(result["blocks"]), 1)


def string(value):
    value = value.encode()
    return struct.pack("<Q", len(value)) + value


class TokenizerMetadataTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "fixture.gguf"

    def write(self, token="one", quant=2, reverse=False):
        fields = [("tokenizer.ggml.model", struct.pack("<I", 8) + string("gpt2")),
                  ("tokenizer.ggml.tokens", struct.pack("<IIQ", 9, 8, 1) + string(token)),
                  ("general.file_type", struct.pack("<II", 4, quant))]
        if reverse:
            fields.reverse()
        self.path.write_bytes(b"GGUF" + struct.pack("<IQQ", 3, 0, len(fields)) +
                              b"".join(string(k) + v for k, v in fields))

    def test_same_tokenizer_different_quantization_and_order(self):
        self.write()
        signature = tokenizer_signature(self.path)
        self.write(quant=8, reverse=True)
        self.assertEqual(tokenizer_signature(self.path), signature)
        self.write(token="two")
        self.assertNotEqual(tokenizer_signature(self.path), signature)

    def test_truncated_and_unbounded_metadata_rejected(self):
        for data in (b"GGUF", b"GGUF" + struct.pack("<IQQQ", 3, 0, 1, 2 ** 63)):
            self.path.write_bytes(data)
            with self.assertRaises(ValueError):
                tokenizer_signature(self.path)


class SerialPoolTests(unittest.TestCase):
    def test_swap_closes_old_model_and_restores_only_committed_tokens(self):
        workers = []

        class Worker(FakeBackend):
            def __init__(self, *args):
                super().__init__()
                self.ready = True
                self.engine_version = "test"
                self.generate_calls = 0
                if any(w.ready for w in workers):
                    raise AssertionError("Two models resident")
                workers.append(self)

            def generate(self, count):
                self.generate_calls += 1
                self.tokens.extend([999])
                return [999]

            def state(self):
                return {"terminal": True}

            def synchronize(self, tokens):
                self.tokens = list(tokens)
                return {"terminal": False}

        with tempfile.TemporaryDirectory() as directory:
            model = Path(directory) / "model.gguf"
            model.write_bytes(b"fixture weights")
            pool = SerialModelPool("runtime", "worker", worker_factory=Worker)
            self.addCleanup(pool.close)
            target, draft = pool.slot(model, "log1"), pool.slot(model, "log2")
            target.reset([10, 20])
            result = target.verify([100, 999], 8)
            self.assertEqual(result["emitted"], [100, 101])
            draft.reset([10, 20, 100, 101])
            self.assertFalse(workers[0].ready)
            draft.generate(4)
            target.verify([102, 999], 6)
            self.assertEqual(target.tokens, [10, 20, 100, 101, 102, 103])
            self.assertEqual(workers[-1].resets, 1)
            # A swapped-out draft that already reached EOS must not resume generation.
            self.assertEqual(draft.generate(4), [])
            self.assertEqual(pool.loads, 3)
            target.synchronize([10, 20, 100])
            self.assertEqual(target.tokens, [10, 20, 100])
            self.assertEqual(pool.loads, 3)
            draft.synchronize([10, 20, 100, 101])
            self.assertEqual(pool.loads, 4)
            self.assertEqual(workers[-1].resets, 1)
            self.assertEqual(workers[-1].tokens, [10, 20, 100, 101])
            self.assertFalse(draft.terminal)
            target.clear()
            self.assertEqual(target.tokens, [])
            pool.close()
            self.assertFalse(any(w.ready for w in workers))


if __name__ == "__main__":
    unittest.main()
