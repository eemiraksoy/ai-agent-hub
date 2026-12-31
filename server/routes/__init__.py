from __future__ import annotations

from typing import TYPE_CHECKING

from aiohttp import web

from server.routes.autopilot import register_autopilot_routes
from server.routes.bridge import register_bridge_routes
from server.routes.checkpoints import register_checkpoint_routes
from server.routes.filesystem import register_filesystem_routes
from server.routes.memory import register_memory_routes
from server.routes.remote import register_remote_routes
from server.routes.team import register_team_routes
from server.routes.threads import register_thread_routes
from server.routes.uploads import register_upload_routes
from server.routes.usage import register_usage_routes
from server.routes.worktree import register_worktree_routes
from server.routes.ws_and_providers import register_ws_and_provider_routes

if TYPE_CHECKING:
    from server.core.hub import OrchestratorHub


def register_all_routes(app: web.Application, hub: OrchestratorHub) -> None:
    register_ws_and_provider_routes(app, hub)
    register_thread_routes(app, hub)
    register_memory_routes(app, hub)
    register_remote_routes(app, hub)
    register_bridge_routes(app, hub)
    register_checkpoint_routes(app, hub)
    register_worktree_routes(app, hub)
    register_usage_routes(app, hub)
    register_upload_routes(app, hub)
    register_filesystem_routes(app, hub)
    register_autopilot_routes(app, hub)
    register_team_routes(app, hub)
