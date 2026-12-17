"""Реестр агентов (agents/<имя>.py), загружается при первом обращении.

Ленивый, потому что файлы агентов сами импортируют модули hubcore: при обычном импорте был бы круг.
"""

from __future__ import annotations

_CACHE: dict = {}


def _load() -> dict:
    if not _CACHE:
        import agents
        reg = agents.discover()
        _CACHE.update(
            REGISTRY=reg,
            AGENTS={a.name: a.description for a in reg.values()},
            TARGET_ALIASES={alias: a.name for a in reg.values() for alias in a.aliases},
            EXECUTE_ONLY={a.name for a in reg.values() if a.execute_only},
            NO_DELEGATE_AGENTS=tuple(a.name for a in reg.values() if a.no_delegate_outside),
        )
    return _CACHE


def __getattr__(name: str):
    if name in ("REGISTRY", "AGENTS", "TARGET_ALIASES", "EXECUTE_ONLY", "NO_DELEGATE_AGENTS"):
        return _load()[name]
    raise AttributeError(f"module 'hubcore.registry' has no attribute {name!r}")
