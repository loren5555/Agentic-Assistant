"""Decide how a durable research artifact should affect the project records."""

from typing import Protocol

from .models import ProjectContext, ProjectPlan


class ProjectStewardProtocol(Protocol):
    async def plan(self, context: ProjectContext) -> ProjectPlan:
        """Assess one event against its current project context."""
        ...
