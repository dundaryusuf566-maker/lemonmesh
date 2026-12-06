import unittest

from lemonmesh.draft_policy import DraftBlockPolicy
from lemonmesh.draft import generate_with_draft
from test_draft import DraftFixture
from test_verifier import FakeBackend
from lemonmesh.verifier import SessionManager


class BlockPolicyTests(unittest.TestCase):
    def test_fixed_does_not_adapt_and_budget_caps_request(self):
        policy = DraftBlockPolicy(4)
        policy.observe(4, 0)
        self.assertEqual(policy.choose(100), 4)
        self.assertEqual(policy.choose(2), 2)

    def test_low_acceptance_shrinks_to_floor(self):
        policy = DraftBlockPolicy(8, "adaptive")
        sizes = []
        for _ in range(5):
            policy.observe(policy.size, 0)
            sizes.append(policy.size)
        self.assertEqual(sizes, [4, 2, 1, 1, 1])

    def test_growth_requires_two_good_blocks_and_respects_ceiling(self):
        policy = DraftBlockPolicy(7, "adaptive")
        policy.observe(7, 6)
        self.assertEqual(policy.size, 7)
        policy.observe(7, 6)
        self.assertEqual(policy.size, 8)
        for _ in range(4):
            policy.observe(8, 8)
        self.assertEqual(policy.size, 8)

    def test_mixed_acceptance_breaks_growth_streak(self):
        policy = DraftBlockPolicy(4, "adaptive")
        for accepted in (4, 2, 4):
            policy.observe(4, accepted)
        self.assertEqual(policy.size, 4)

    def test_terminal_observation_is_not_used_to_adapt(self):
        policy = DraftBlockPolicy(4, "adaptive")
        policy.observe(4, 0, terminal=True)
        self.assertEqual(policy.size, 4)

    def test_invalid_observations_do_not_mutate_policy(self):
        policy = DraftBlockPolicy(4, "adaptive")
        for proposed, accepted in ((0, 0), (9, 1), (4, 5), (True, 1), (4, -1)):
            with self.assertRaises(ValueError):
                policy.observe(proposed, accepted)
        self.assertEqual(policy.size, 4)

    def test_adaptive_loop_preserves_output_across_acceptance_patterns(self):
        for mode in ("correct", "partial", "wrong"):
            manager = SessionManager(FakeBackend())

            def call(path, body=None, method=None):
                if path == "/sessions":
                    return manager.create(body)
                sid = path.split("/")[2]
                return manager.delete(sid) if method == "DELETE" else manager.verify(sid, body)

            result = generate_with_draft(DraftFixture(mode), call, "test", 24, block_policy="adaptive")
            self.assertEqual(result["tokens"], list(range(100, 124)))
            self.assertIsNone(manager.session)
            sizes = [b["requested_block_size"] for b in result["blocks"]]
            self.assertTrue(all(1 <= n <= 8 for n in sizes))
            if mode == "wrong":
                self.assertEqual(sizes[:4], [4, 2, 1, 1])
            elif mode == "correct":
                self.assertEqual(sizes[:3], [4, 4, 5])
