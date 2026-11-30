"""A current-task replacement prepared from human feedback."""

from typing import Literal
from pydantic import BaseModel
from assistant.components.data.sources.models import SourceHistory


class Reconciliation(BaseModel):
    """Describe the storage effects of one human decision.

    Attributes:
        status: Terminal state of the old Workbench task.
        feedback: Current task and feedback receipt, absent when work was rejected.
    """

    status: Literal["Superseded", "Deprecated"]
    feedback: SourceHistory | None = None
