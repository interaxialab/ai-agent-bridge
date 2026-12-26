"""Реестр агентов моста.

Каждый агент — один файл в этой папке с переменной AGENT = Agent(...). Хаб (hub.py), MCP-фасады
(hub_mcp.py, claude_unified_mcp.py), «Хаб агентов» и таблицы «Кто кому пишет» в документах берут
список агентов отсюда. Чтобы добавить агента: файл-адаптер здесь и строка в rules.json → allow.

Виды агентов:
  direct — вызывается напрямую, без общей очереди (claude, antigravity, codex);
  local  — программа на этом ПК, задачи по очереди (замок), запасные модели из rules.json (deepseek, hermes);
  web    — исполнитель в окне браузера: только выполняет задачи и никому не пишет (argon, neon, flow, vids, music)
           или через API (voice).
"""

from __future__ import annotations

import importlib
import pkgutil
from dataclasses import dataclass, field
from typing import Any, Callable, Optional


@dataclass
class Call:
    """Всё, что адаптер получает от хаба для одного вызова."""
    prompt: str               # уже обёрнутая задача (с правилами моста)
    sender: str
    msg_id: str
    depth: int
    timeout: int
    cwd: Optional[str] = None
    session: Optional[str] = None
    conversation_id: Optional[str] = None
    model: Optional[str] = None
    effort: Optional[str] = None
    save_as: Optional[str] = None
    save_dir: Optional[str] = None
    aspect_ratio: str = "9:16"
    reference_image_path: Optional[str] = None
    project_id: Optional[str] = None
    new_chat: bool = True
    extra: dict = field(default_factory=dict)   # прочие именованные параметры ask()
    meta: dict = field(default_factory=dict)    # адаптер пишет сюда подробности ответа (модель и т. п.)


@dataclass(frozen=True)
class Agent:
    name: str
    description: str          # для людей и моделей: что умеет агент (в описании инструмента ask_agent)
    kind: str                 # direct | local | web
    call: Callable[..., Any]  # direct/local: call(c: Call, model_cfg) -> str; web: async call(c: Call) -> str
    title: str = ""           # короткое имя в «Хабе агентов»
    app_kind: str = ""        # подпись под именем в «Хабе агентов»
    color: str = "#888888"
    aliases: tuple = ()
    inbound: bool = True      # можно ли писать этому агенту через мост (claude и antigravity_main — нет)
    in_app: bool = True       # показывать карточку в «Хабе агентов»
    no_delegate_outside: bool = False  # вне своей папки work/ не пересылает задачи дальше
    not_ready: Optional[Callable[[], Optional[str]]] = None  # почему сейчас не ответит (мост возьмёт запасного); None — готов
    label: Optional[Callable[[Call], str]] = None  # подпись «кто ответил» для журнала
    order: int = 100

    @property
    def execute_only(self) -> bool:
        return self.kind == "web"

    @property
    def queued(self) -> bool:
        return self.kind == "local"

    def served_label(self, c: Call, model_cfg: Optional[dict] = None) -> str:
        if self.label:
            return self.label(c)
        model = (model_cfg or {}).get("model")
        return f"{self.name}/{model}" if model else self.name


KINDS = ("direct", "local", "web")


def discover() -> dict:
    """{имя: Agent} по всем модулям этой папки, в порядке Agent.order."""
    found = []
    for info in pkgutil.iter_modules(__path__):
        if info.name.startswith("_"):
            continue
        mod = importlib.import_module(f"{__name__}.{info.name}")
        agent = getattr(mod, "AGENT", None)
        if not isinstance(agent, Agent):
            raise RuntimeError(f"agents/{info.name}.py: нет AGENT = Agent(...)")
        if agent.kind not in KINDS:
            raise RuntimeError(f"agents/{info.name}.py: неизвестный вид «{agent.kind}» (есть {', '.join(KINDS)})")
        found.append(agent)
    found.sort(key=lambda a: (a.order, a.name))
    names = [a.name for a in found]
    if len(set(names)) != len(names):
        raise RuntimeError(f"agents/: повторяются имена агентов: {names}")
    return {a.name: a for a in found}
