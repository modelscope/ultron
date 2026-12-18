# Copyright (c) ModelScope Contributors. All rights reserved.
# Process-wide singletons; tests patch ultron.server_state.ultron.
from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from ultron import Ultron
    from ultron.services.auth import AuthService
    from ultron.services.harness.showcase import ShowcaseService
    from ultron.services.harness.soul_presets import SoulPresetService
    from ultron.services.skill.skill_cluster import KnowledgeClusterService
    from ultron.services.skill.skill_evolution import SkillEvolutionEngine
    from ultron.services.trajectory import TrajectoryService
    from ultron.services.training.sft_trainer import SFTTrainerService

ultron: Optional[Ultron] = None
auth_service: Optional[AuthService] = None
soul_preset_service: Optional[SoulPresetService] = None
showcase_service: Optional[ShowcaseService] = None
cluster_service: Optional[KnowledgeClusterService] = None
evolution_engine: Optional[SkillEvolutionEngine] = None
trajectory_service: Optional["TrajectoryService"] = None
sft_trainer: Optional["SFTTrainerService"] = None

# Route handlers that call the LLM or embedding model are plain ``def`` so FastAPI
# runs them in its worker threadpool instead of blocking the event loop. Reads
# (search, details, stats) run concurrently; writes that dedup/merge memories or
# change skills take this lock so they still happen one at a time, as they did
# when everything ran on the event loop.
write_lock = threading.Lock()
