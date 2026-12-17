"""
Улучшатель промтов хаба: делает задачу подробнее под конкретного агента и советует,
кому её отдать и какими инструментами пользоваться. Сам ничего никому не отправляет.

Движок (rules.json → improver):
- "auto": ключ Gemini с purpose «hub» из api_keys.json (модель improver.model),
          если ключа нет или лимит исчерпан — по очереди improver.fallback_agents (Hermes, DeepSeek);
- "argon": Argon (умнее, но ~30 с и занимает приложение Gemini).
"""
import asyncio
import json
import re
import time
import urllib.error
import urllib.request

import hub
import keyring_hub

PROFILES = {
    "deepseek": "DeepSeek Harness: агент с инструментами (файлы, командная строка, офисные документы), "
                "аналитика и расчёты, короткие задачи. Модель лёгкая — нужна чёткая постановка и формат ответа.",
    "hermes": "Hermes: быстрые ответы, планирование, рутина, cron и kanban, отправка в Telegram. "
              "Модель лёгкая — давать короткие конкретные задачи.",
    "antigravity": "Antigravity: программист в репозитории проекта, читает и правит код, "
                   "ревью PR, проверка в браузере. Нужны пути файлов, критерии готовности, что не трогать.",
    "argon": "Argon (Gemini, режим «Задача»): сильная математика и физика, веб-поиск, HTML/SVG-анимации, "
             "работа с Google Диском, длинные исследования. Медленный (минуты), один за раз.",
    "flow": "Google Flow: генерирует одно видео 4–8 с. Нужен режиссёрский текст: что в кадре, действие, "
            "свет, камера (план, движение), стиль, звук. Без текста на экране и формул — их нейросеть искажает.",
}

SYSTEM = """Ты — редактор задач для ИИ-агентов команды. Тебе дают черновик задачи от человека и маршрут:
кому она уйдёт. Перепиши задачу так, чтобы выбранный агент сделал её с первого раза.

Правила:
- Пиши по-русски, тем же голосом, что человек: задача от первого лица, без лишней вежливости.
- Сохрани смысл и все факты черновика. Ничего не выдумывай: нет данных — задай вопрос в questions.
- Добавь: цель, контекст, что именно сделать по шагам, формат результата, критерии «готово», чего не делать.
- Учитывай сильные стороны и ограничения агента (ниже). Для Flow — только описание сцены, без обвязки.
- Не раздувай: простая задача — короткий промт.
- Если задачу лучше отдать другому агенту или связке, скажи об этом в advice и recommended.

Агенты:
{profiles}

Ответь строго JSON без пояснений:
{{"prompt": "улучшенный промт для первого агента маршрута",
  "advice": "1–3 предложения: почему так, кому лучше отдать, на что обратить внимание",
  "recommended": ["id агентов по порядку, если советуешь другой маршрут, иначе маршрут как есть"],
  "tools": ["какие инструменты или возможности агента использовать"],
  "questions": ["что уточнить у человека, если чего-то не хватает; иначе пусто"]}}"""


def _settings() -> dict:
    r = hub.load_rules().get("improver", {}) or {}
    return {"engine": r.get("engine", "auto"), "model": r.get("model", "gemini-3.5-flash-lite"),
            "fallback_agents": r.get("fallback_agents", ["hermes", "deepseek"])}


def _user_text(task: str, route: list) -> str:
    names = " → ".join(route) if route else "не выбран"
    return f"Маршрут: {names}\n\nЧерновик задачи:\n{task}"


def _system() -> str:
    return SYSTEM.format(profiles="\n".join(f"- {k}: {v}" for k, v in PROFILES.items()))


def _parse(text: str) -> dict:
    t = (text or "").strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    m = re.search(r"\{.*\}", t, re.S)
    data = json.loads(m.group(0) if m else t)
    return {"prompt": str(data.get("prompt") or "").strip(),
            "advice": str(data.get("advice") or "").strip(),
            "recommended": [a for a in (data.get("recommended") or []) if a in hub.AGENTS],
            "tools": [str(x) for x in (data.get("tools") or [])][:8],
            "questions": [str(x) for x in (data.get("questions") or [])][:6]}


def _gemini(key: str, model: str, task: str, route: list) -> str:
    body = {"systemInstruction": {"parts": [{"text": _system()}]},
            "contents": [{"role": "user", "parts": [{"text": _user_text(task, route)}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.4}}
    req = urllib.request.Request(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        data=json.dumps(body).encode("utf-8"),
        headers={"x-goog-api-key": key, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{e.code} {e.read().decode('utf-8', 'replace')[:400]}")
    return data["candidates"][0]["content"]["parts"][0]["text"]


def _via_agent(agent: str, task: str, route: list) -> str:
    prompt = (_system() + "\n\n" + _user_text(task, route) +
              "\n\nВерни только JSON, ничего не выполняй и никому не пиши.")
    return asyncio.run(hub.ask(agent, prompt, sender=hub.USER, depth=1, timeout=300))


def improve(task: str, route: list, engine: str = None) -> dict:
    task = (task or "").strip()
    if not task:
        raise ValueError("Сначала напишите задачу.")
    st = _settings()
    engine = engine or st["engine"]
    t0, tried = time.time(), []

    def done(raw: str, by: str) -> dict:
        res = _parse(raw)
        if not res["prompt"]:
            raise ValueError("Улучшатель вернул пустой промт.")
        res.update(by=by, seconds=round(time.time() - t0, 1), skipped=tried)
        hub._log({"event": "improve", "by": by, "seconds": res["seconds"], "route": route})
        return res

    if engine == "argon":
        return done(_via_agent("argon", task, route), "argon")

    label = f"hub/{st['model']}"
    if keyring_hub.candidates("hub", "google") and not hub.on_cooldown("hub", {"model": st["model"]}):
        try:
            raw = keyring_hub.call_with_key("hub", lambda k: _gemini(k, st["model"], task, route))
            return done(raw, label)
        except Exception as e:  # noqa: BLE001
            err = str(e)
            if hub.is_quota_error(err):
                hub.set_cooldown("hub", {"model": st["model"]},
                                 min(hub.retry_minutes(err) or hub.cooldown_minutes(), 24 * 60))
            tried.append(f"{label}: {err[:160]}")
    else:
        tried.append(f"{label}: нет ключа с назначением «hub» или он на паузе")

    for agent in st["fallback_agents"]:
        try:
            return done(_via_agent(agent, task, route), agent)
        except Exception as e:  # noqa: BLE001
            tried.append(f"{agent}: {str(e)[:160]}")
    raise ValueError("Не получилось улучшить: " + "; ".join(tried))
