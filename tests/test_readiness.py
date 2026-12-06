import io
import json
import unittest
from unittest.mock import patch
from lemonmesh.gateway import Node, Pool


class HealthResponse(io.BytesIO):
    status = 200


class ReadinessTests(unittest.TestCase):
    def probe(self, body):
        node = Node("cpu", "http://localhost:1/v1", ["a", "b"], health_mode="lemonade")
        pool = Pool([node])
        with patch("lemonmesh.gateway.open_upstream", return_value=HealthResponse(json.dumps(body).encode())):
            pool.refresh()
        return pool, node

    def test_service_up_without_model_is_not_routable(self):
        pool, node = self.probe({"all_models_loaded": []})
        self.assertTrue(node.healthy)
        self.assertEqual(pool.acquire("a"), (None, 503))
        self.assertEqual(node.dispatched, 0)

    def test_only_ready_matching_model_is_routable(self):
        pool, node = self.probe({"all_models_loaded": [
            dict(model_name="a", loaded=True, backend_alive=True, backend_health="ready"),
            dict(model_name="b", loaded=True, backend_alive=False, backend_health="ready")]})
        self.assertEqual(pool.acquire("b"), (None, 503))
        self.assertEqual(pool.acquire("a"), (node, 200))
        pool.release(node, True)

    def test_busy_backend_is_routable_but_errors_are_not(self):
        pool, node = self.probe({"all_models_loaded": [
            dict(model_name="a", loaded=True, backend_alive=True, backend_health="busy", status="in_use"),
            dict(model_name="b", loaded=True, backend_alive=True, backend_health="error")]})
        self.assertEqual(node.ready_models, ["a"])
        self.assertEqual(node.present_models, ["a", "b"])

    def test_missing_readiness_fails_closed(self):
        pool, node = self.probe({"status": "ok"})
        self.assertFalse(node.healthy)
        self.assertEqual(pool.acquire("a"), (None, 503))

    def test_ready_model_loading_transition_invalidates_previous_state(self):
        pool, node = self.probe({"all_models_loaded": [
            dict(model_name="a", loaded=True, backend_alive=True, backend_health="ready")]})
        pool.checked_at = 0
        with patch("lemonmesh.gateway.open_upstream", return_value=HealthResponse(b'{"all_models_loaded":[]}')):
            pool.refresh()
        self.assertEqual(node.ready_models, [])
        self.assertEqual(pool.acquire("a"), (None, 503))
