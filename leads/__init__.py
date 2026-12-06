"""Lead management package.

``leads.manager`` imports ``discovery.sources.base``, and ``discovery.engine``
imports ``leads.manager``; resolving these names lazily keeps every import
order valid.
"""

from __future__ import annotations

from typing import Any

__all__ = ["LeadManager", "UpsertResult"]


def __getattr__(name: str) -> Any:
    if name in __all__:
        from leads import manager

        return getattr(manager, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(list(globals()) + __all__)
