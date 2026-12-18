# Copyright (c) ModelScope Contributors. All rights reserved.
"""Slow LLM-backed routes must not freeze the server.

Route handlers that call the LLM or embedding model run in FastAPI's threadpool,
so a slow upload must not delay a search, while memory writes stay serialized
through ``server_state.write_lock``.
"""
import asyncio
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import httpx

SLOW_UPLOAD_SECONDS = 1.0


def _record(memory_id: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=memory_id, memory_type="pattern", tier="warm", hit_count=1, status="active"
    )


def _mock_ultron() -> MagicMock:
    m = MagicMock()
    m.config.async_embedding = False
    m.config.decay_interval_hours = 24.0
    m.search_memories.return_value = []
    return m


class TestRouteConcurrency(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import ultron.server as srv
        import ultron.server_state as st

        self.mock_ultron = _mock_ultron()
        self.patcher = patch.object(st, "ultron", self.mock_ultron)
        self.patcher.start()
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=srv.app), base_url="http://test"
        )

    async def asyncTearDown(self):
        await self.client.aclose()

    def tearDown(self):
        self.patcher.stop()

    async def test_search_not_blocked_by_slow_upload(self):
        def slow_upload(**_kwargs):
            time.sleep(SLOW_UPLOAD_SECONDS)
            return _record("slow")

        self.mock_ultron.upload_memory.side_effect = slow_upload

        upload = asyncio.create_task(
            self.client.post("/memory/upload", json={"content": "slow one"})
        )
        await asyncio.sleep(0.1)  # let the upload start

        started = time.monotonic()
        search = await self.client.post("/memory/search", json={"query": "anything"})
        elapsed = time.monotonic() - started

        self.assertEqual(search.status_code, 200)
        self.assertLess(elapsed, SLOW_UPLOAD_SECONDS / 2)
        self.assertFalse(upload.done(), "search should finish while the upload is still running")

        upload_response = await upload
        self.assertEqual(upload_response.status_code, 200)
        self.assertEqual(upload_response.json()["data"]["id"], "slow")

    async def test_concurrent_uploads_are_serialized(self):
        guard = threading.Lock()
        state = {"active": 0, "peak": 0}

        def tracked_upload(**kwargs):
            with guard:
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
            time.sleep(0.2)
            with guard:
                state["active"] -= 1
            return _record(kwargs["content"])

        self.mock_ultron.upload_memory.side_effect = tracked_upload

        responses = await asyncio.gather(
            *(
                self.client.post("/memory/upload", json={"content": f"m{i}"})
                for i in range(3)
            )
        )

        self.assertTrue(all(r.status_code == 200 for r in responses))
        self.assertEqual(state["peak"], 1)
        self.assertEqual(self.mock_ultron.upload_memory.call_count, 3)


class TestBackgroundCycle(unittest.TestCase):
    def test_steps_hold_write_lock_and_failures_do_not_stop_the_cycle(self):
        from ultron.services.background import _run_cycle

        lock = threading.Lock()
        seen_locked = []

        def step(result):
            def run():
                seen_locked.append(lock.locked())
                return result

            return run

        def failing_rebalance():
            raise RuntimeError("boom")

        ts = MagicMock()
        ts.segment_pending_sessions.side_effect = step({"segmented": 1})
        ts.label_pending_segments.side_effect = step({"labeled": 1})
        ts.extract_memories_from_segments.side_effect = step({"extracted": 1})

        u = MagicMock()
        u.config.evolution_enabled = True
        u.config.consolidate_enabled = False
        u.run_tier_rebalance.side_effect = failing_rebalance

        evolution = MagicMock()
        evolution.run_evolution_cycle.side_effect = step({"crystallized": 1})

        state = SimpleNamespace(
            write_lock=lock,
            trajectory_service=ts,
            evolution_engine=evolution,
            sft_trainer=None,
        )

        with self.assertLogs("ultron.services.background", level="ERROR") as logs:
            _run_cycle(u, state)

        self.assertEqual(seen_locked, [True, True, True, True])
        evolution.run_evolution_cycle.assert_called_once()
        self.assertFalse(lock.locked())
        self.assertTrue(any("Background tier rebalance failed" in line for line in logs.output))


if __name__ == "__main__":
    unittest.main()
