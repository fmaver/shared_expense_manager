"""
Events related to the monitoring of the application.
"""

import os
from typing import Literal

from pydantic import Field

from template.domain.schema_model import CamelCaseModel


class LivenessProbed(CamelCaseModel):
    """
    Event that is sent when the application is probed for liveness.
    """

    status: Literal["Ok", "Error"] = Field(
        description="The status of the application.",
        default="Ok",
    )
    commit: str | None = Field(
        description="Deployed git commit; Render sets RENDER_GIT_COMMIT.",
        default_factory=lambda: os.getenv("RENDER_GIT_COMMIT"),
    )


class ReadinessProbed(CamelCaseModel):
    """
    Event that is sent when the application is probed for readiness.
    """

    status: Literal["Ready", "Error"] = Field(
        description="The readiness probe of the application.",
        default="Ready",
    )
