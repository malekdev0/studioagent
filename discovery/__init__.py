"""Discovery engine package.

Exports are resolved lazily: ``discovery.engine`` imports ``leads.manager``,
which imports ``discovery.sources.base``. Eagerly importing the engine here
would make that cycle order-dependent (it broke as soon as another package
imported ``leads`` first), so the public names are looked up on first use.
"""

from __future__ import annotations

from typing import Any

__all__ = ["CycleResult", "DiscoveryEngine", "build_default_engine"]


def __getattr__(name: str) -> Any:
    if name in __all__:
        from discovery import engine

        return getattr(engine, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(list(globals()) + __all__)
