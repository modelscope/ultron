# Copyright (c) ModelScope Contributors. All rights reserved.
"""Long-running background jobs: trajectory, memory, evolution, SFT (wired from server lifespan)."""
from __future__ import annotations

import asyncio
import contextlib
import logging
from contextlib import AbstractContextManager
from typing import Any, Callable, Optional

_logger = logging.getLogger("ultron.services.background")


async def run_decay_loop() -> None:
    """Periodic job: trajectory labeling, memory extraction, rebalance, evolution, consolidation, SFT.

    Every step calls the LLM, the embedding model or SQLite synchronously, so the
    whole cycle runs in a worker thread; otherwise it would freeze the event loop
    and every API request for as long as the cycle takes.
    """
    from ultron import server_state

    u = server_state.ultron
    if u is None:
        return
    interval = u.config.decay_interval_hours * 3600
    while True:
        await asyncio.sleep(interval)
        await asyncio.to_thread(_run_cycle, u, server_state)


def _locked_step(
    lock: AbstractContextManager, label: str, fn: Callable[[], Any]
) -> Optional[Any]:
    """Run one step under ``lock`` (normally the shared write lock); log and return None on failure."""
    try:
        with lock:
            return fn()
    except Exception:
        _logger.exception("%s failed", label)
        return None


def _run_cycle(u, state) -> None:
    """One background cycle. Each step takes ``state.write_lock`` on its own so
    API writes can interleave between steps instead of waiting for the whole cycle."""
    lock = state.write_lock

    ts = state.trajectory_service
    if ts is not None:
        seg_result = _locked_step(
            lock, "Trajectory segmentation", ts.segment_pending_sessions
        )
        if seg_result and seg_result.get("segmented"):
            _logger.info("Trajectory segmentation completed: %s", seg_result)

        label_result = _locked_step(
            lock, "Trajectory metric analysis", ts.label_pending_segments
        )
        if label_result and label_result.get("labeled"):
            _logger.info("Trajectory metric analysis completed: %s", label_result)

        extract_result = _locked_step(
            lock, "Trajectory memory extraction", ts.extract_memories_from_segments
        )
        if extract_result and extract_result.get("extracted"):
            _logger.info("Trajectory memory extraction completed: %s", extract_result)

    summary = _locked_step(lock, "Background tier rebalance", u.run_tier_rebalance)
    if summary is not None:
        _logger.info("Background tier rebalance completed: %s", summary)

    if u.config.evolution_enabled and state.evolution_engine:
        evo_result = _locked_step(
            lock, "Background evolution cycle", state.evolution_engine.run_evolution_cycle
        )
        if evo_result and (evo_result.get("crystallized") or evo_result.get("recrystallized")):
            _logger.info("Background evolution completed: %s", evo_result)

    if u.config.consolidate_enabled:
        result = _locked_step(
            lock, "Background consolidation", u.memory_service.consolidate_memories
        )
        if result and result["merges"] > 0:
            _logger.info("Background consolidation completed: %s", result)

    # SFT trains remotely and can run for a long time; it only reads exported
    # trajectories, so it doesn't take the write lock and won't hold up uploads.
    sft: Optional[object] = state.sft_trainer
    if sft is not None and sft.should_trigger():
        sft_result = _locked_step(
            contextlib.nullcontext(), "SFT self-evolution", sft.run_training
        )
        if sft_result is not None:
            _logger.info("SFT self-evolution completed: %s", sft_result)
