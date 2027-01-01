"""Allowlisted, stable diagnostics which never include document or exception input."""
from enum import Enum


class DiscoveryReason(Enum):
    OSAKA_ACTIVE_LAYOUT = "osaka-planning.active-layout"
    OSAKA_NAME = "osaka-planning.name-evidence"
    OSAKA_NOTICE_LINK = "osaka-planning.notice-link"
    OSAKA_NOTICE_LAYOUT = "osaka-planning.notice-layout"
    OSAKA_PERIOD = "osaka-planning.inspection-period"
    OSAKA_IDENTITY = "osaka-planning.identity-mismatch"


class DiscoveryValidationError(ValueError):
    def __init__(self, reason):
        if type(reason) is not DiscoveryReason:
            raise TypeError("Discovery reason must be allowlisted")
        self.reason = reason
        super().__init__(reason.value)
