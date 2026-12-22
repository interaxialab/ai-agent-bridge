"""
Командная строка моста agent_hub — для агентов, у которых нет MCP (или как запасной путь).

  python hub_cli.py agents                         кому можно писать (от имени HUB_SENDER / --from)
  python hub_cli.py send --to argon --prompt "..."  отправить задачу и дождаться ответа
  python hub_cli.py send --to argon --prompt-file задача.md --cwd C:\\путь
  python hub_cli.py wait task_…                    дождаться долгой задачи (агентам в песочнице)
  python hub_cli.py log                            последние сообщения за сегодня

Отправитель берётся из --from или переменной HUB_SENDER. Писать Claude Code нельзя.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hub  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")


SERVICE_URL = hub.cfg.PC_BRIDGE_URL
SERVICE_WAIT = 100  # с: оболочки агентов обычно обрывают команду через 2 минуты


def _sandboxed() -> bool:
    """Агент в песочнице: папки моста (отметки, замки, журнал) доступны только на чтение."""
    probe = os.path.join(hub.ACTIVE_DIR, f"_probe_{os.getpid()}")
    try:
        os.makedirs(hub.ACTIVE_DIR, exist_ok=True)
        with open(probe, "w"):
            pass
        os.remove(probe)
        return False
    except OSError:
        return True


def _service(path: str, body: dict | None = None) -> dict:
    import json
    import urllib.error
    import urllib.request
    req = urllib.request.Request(SERVICE_URL + path, headers={"Content-Type": "application/json"},
                                 data=json.dumps(body).encode("utf-8") if body is not None else None)
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=60) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8"))
        except ValueError:
            raise hub.HubError(f"служба моста ответила {e.code}") from e
    except OSError as e:
        raise hub.HubError(f"служба моста ({SERVICE_URL}) недоступна: {e}") from e


def _wait_service(task_id: str) -> int:
    import time
    end = time.time() + SERVICE_WAIT
    while True:
        t = _service("/api/task_status?id=" + task_id)
        if not t.get("ok"):
            raise hub.HubError(t.get("error") or "служба не знает такой задачи")
        if t.get("status") == "done":
            print(t.get("answer") or "")
            return 0
        if t.get("status") == "error":
            raise hub.HubError(t.get("error") or "задача завершилась ошибкой")
        if time.time() >= end:
            print(f"Задача ещё выполняется. Не отправляйте её повторно, выполните:\n"
                  f"python {os.path.abspath(__file__)} wait {task_id}")
            return 0
        time.sleep(2)


def _send_via_service(args, sender: str, prompt: str) -> int:
    """Отправка из песочницы: задачу выполняет служба моста — с теми же правилами, цепочкой и журналом."""
    block = hub._delegation_block_reason(sender, args.to)
    if block:
        raise hub.HubError(block)
    body = {"agent": args.to, "prompt": prompt, "sender": sender, "notify_telegram": False,
            "chain": hub._current_chain(sender), "depth": int(os.environ.get("HUB_DEPTH", "0") or 0) + 1,
            "timeout": args.timeout, "aspect_ratio": args.aspect_ratio}
    for key, val in (("role", args.role), ("cwd", args.cwd), ("session", args.session), ("save_as", args.save_as),
                     ("model", args.model), ("effort", args.effort), ("model_reason", args.model_reason)):
        if val:
            body[key] = val
    r = _service("/api/task", body)
    if not r.get("ok"):
        raise hub.HubError(r.get("error") or "служба моста не приняла задачу")
    return _wait_service(r["task_id"])


def main() -> int:
    p = argparse.ArgumentParser(prog="hub_cli")
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("agents")
    a.add_argument("--from", dest="sender", default=os.environ.get("HUB_SENDER"))
    s = sub.add_parser("send")
    s.add_argument("--from", dest="sender", default=os.environ.get("HUB_SENDER"))
    s.add_argument("--to", required=True)
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--prompt")
    g.add_argument("--prompt-file")
    s.add_argument("--cwd")
    s.add_argument("--session")
    s.add_argument("--save-as")
    s.add_argument("--timeout", type=int, default=900)
    s.add_argument("--aspect-ratio", default="9:16", choices=["9:16", "16:9", "1:1"])
    s.add_argument("--role", help="роль Antigravity Jio (только --to antigravity): см. agent_hub/jio_roles.json")
    s.add_argument("--model", help="другая модель Antigravity Jio, если основной не хватает: см. hub_cli.py quota")
    s.add_argument("--effort", choices=["low", "medium", "high", "xhigh"], help="уровень рассуждений Antigravity Jio")
    s.add_argument("--model-reason", help="почему не хватает основной модели (обязательно вместе с --model)")
    sub.add_parser("quota", help="лимиты Antigravity Jio и модели на выбор")
    w = sub.add_parser("wait", help="дождаться задачи, отправленной через службу моста (из песочницы)")
    w.add_argument("task_id")
    sub.add_parser("log")
    pr = sub.add_parser("prune", help="журнал и переписка старше 30 дней — в архив (обычно делает служба)")
    pr.add_argument("--dry-run", action="store_true")
    ch = sub.add_parser("chain", help="вся цепочка задачи: кто кому писал, модели, статусы, файлы ответов")
    ch.add_argument("ref", help="номер задачи или любого её сообщения (как в hub_cli.py log)")
    k = sub.add_parser("keys", help="ключи из хранилища (без показа самих ключей)")
    k.add_argument("action", choices=["list", "apply-hermes"])
    sub.add_parser("limits", help="модели и агенты на паузе после исчерпания лимита")
    args = p.parse_args()

    if args.cmd == "keys":
        import keyring_hub
        if args.action == "list":
            rows = keyring_hub.summary()
            if not rows:
                import local_secrets
                print(f"Ключей нет ({local_secrets.keys_source()}). Добавьте их в «Хабе агентов».")
            for r in rows:
                state = "ok" if r["ok"] else "НЕВЕРНЫЙ/ОТОЗВАН"
                print(f"{r['purpose']:12} {r['provider']:9} {'платный' if r['paid'] else 'бесплатный':10} …{r['tail']}  {state}  {r['note']}")
            return
        key = keyring_hub.get_key("hermes", "google")
        if not key:
            print("Нет рабочего ключа google с purpose «hermes» в хранилище ключей.")
            return
        env_path = os.path.join(os.environ.get("LOCALAPPDATA", ""), "hermes", ".env")
        import shutil, re as _re
        shutil.copy2(env_path, env_path + ".bak-keys")
        text = open(env_path, encoding="utf-8").read()
        for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
            if _re.search(rf"^{name}=.*$", text, _re.M):
                text = _re.sub(rf"^{name}=.*$", lambda m: f"{name}={key}", text, flags=_re.M)
            else:
                text = text.rstrip("\r\n") + "\n" + f"{name}={key}" + "\n"
        open(env_path, "w", encoding="utf-8").write(text)
        print(f"Hermes: ключ …{key[-4:]} записан в .env (копия .env.bak-keys). Перезапустите шлюз Hermes, чтобы бот его взял.")
        return
    if args.cmd == "quota":
        print(hub.jio_quota())
        return 0
    if args.cmd == "limits":
        import time as _t
        cd = hub._cooldowns()
        if not cd:
            print("Пауз нет: все модели и агенты доступны.")
        for k, until in sorted(cd.items(), key=lambda x: x[1]):
            print(f"{k}: до {_t.strftime('%H:%M', _t.localtime(until))} (ещё {int((until - _t.time()) // 60)} мин)")
        return
    if args.cmd == "prune":
        import journal_retention
        print(journal_retention.summary(journal_retention.prune(dry_run=args.dry_run))
              + (" (пробный запуск)" if args.dry_run else ""))
        return 0
    if args.cmd == "chain":
        print(hub.format_task_chain(args.ref))
        return 0
    if args.cmd == "wait":
        try:
            return _wait_service(args.task_id)
        except hub.HubError as e:
            print(f"Отказ моста: {e}", file=sys.stderr)
            return 3
    if args.cmd == "log":
        for e in hub.recent(30):
            print(hub.format_log_event(e))
        return 0

    sender = (args.sender or "").strip().lower()
    if not sender:
        print("Укажите отправителя: --from <агент> или переменная HUB_SENDER.", file=sys.stderr)
        return 2
    if sender == hub.CLAUDE:
        print("Через hub_cli отправителем может быть только агент; Claude Code пишет через team_bridge.", file=sys.stderr)
        return 2

    if args.cmd == "agents":
        for name in hub.allowed_targets(sender):
            print(f"{name:12} {hub.AGENTS[name]}")
        return 0

    if (args.model or args.effort) and hub._canon(args.to) != "antigravity":
        print("--model и --effort есть только у antigravity.", file=sys.stderr)
        return 2
    prompt = args.prompt
    if args.prompt_file:
        with open(args.prompt_file, encoding="utf-8") as f:
            prompt = f.read()
    try:
        if _sandboxed():
            return _send_via_service(args, sender, prompt)
        out = hub.ask_sync(args.to, prompt, sender=sender, timeout=args.timeout, cwd=args.cwd,
                           session=args.session, save_as=args.save_as, aspect_ratio=args.aspect_ratio,
                           role=args.role, model=args.model, effort=args.effort, model_reason=args.model_reason)
    except hub.HubError as e:
        print(f"Отказ моста: {e}", file=sys.stderr)
        return 3
    except Exception as e:  # noqa: BLE001
        print(f"Ошибка: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
