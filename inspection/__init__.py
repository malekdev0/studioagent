"""Website inspection: robots-aware fetching and rule-based feature detection.

Everything here is deterministic and local. No AI service, API key or paid
provider is used; pages are fetched once, politely, and analysed with rules.
"""

from inspection.website_checker import (
    INSPECTION_BLOCKED,
    INSPECTION_ERROR,
    INSPECTION_INVALID,
    INSPECTION_OK,
    InspectionResult,
    WebsiteChecker,
)

__all__ = [
    "INSPECTION_BLOCKED",
    "INSPECTION_ERROR",
    "INSPECTION_INVALID",
    "INSPECTION_OK",
    "InspectionResult",
    "WebsiteChecker",
]
