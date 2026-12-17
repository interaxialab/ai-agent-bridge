"""
backup_ai_setup.py — резервная копия всех настроек ИИ-агентов, мостов, заготовок и инструментов ПК.

Что получается (папка Agent_AI_Backup на рабочем столе и на каждом подключённом Google Диске):
    ai_setup_<дата>.zip          — настройки без секретов (открыто);
    ai_secrets_<дата>.zip.gpg    — ключи, пароли, cookies, токены (зашифровано паролем, AES-256);
    RESTORE.md                   — как всё вернуть.
Хранятся последние KEEP наборов.

Запуск:
    python backup_ai_setup.py                 # настройки + секреты (gpg спросит пароль в своём окне)
    python backup_ai_setup.py --no-secrets    # только настройки (можно по расписанию)

Секреты никогда не попадают в открытый архив: файлы, похожие на секреты, идут в зашифрованный,
а открытую часть перед упаковкой проверяет gitleaks — всё, что он найдёт, тоже уходит в зашифрованный.
"""

import argparse
import fnmatch
import json
import os
import shutil
import string
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import sys as _bsys, os as _bos  # корень мостов — для bridge_config
_bsys.path.insert(0, _bos.path.dirname(_bos.path.dirname(_bos.path.abspath(__file__))))
import bridge_config as bridge_cfg  # noqa: E402
HOME = bridge_cfg.OWNER_HOME
JIO = bridge_cfg.JIO_HOME
DESKTOP = bridge_cfg.DESKTOP
MEDIA = bridge_cfg.MEDIA_ROOT
BRIDGE = bridge_cfg.BRIDGE_ROOT  # мосты и инструменты агентов (отдельный репозиторий)
REPO = bridge_cfg.PROJECT_REPO
HERMES = bridge_cfg.HERMES_DIR
PUBLIC = bridge_cfg.PUBLIC_DIR
STARTUP = bridge_cfg.STARTUP_DIR
PY310 = bridge_cfg.PYTHON_EXE
GPG = Path(r"C:\Program Files\Git\usr\bin\gpg.exe")
RESTORE_DOC = Path(__file__).with_name("RESTORE_AI_SETUP.md")

BACKUP_DIR_NAME = "Agent_AI_Backup"
KEEP = 5
MAX_FILE = 50 * 1024 * 1024
SKIP_DIRS = {"__pycache__", ".git", "cache", "Cache", "logs", "log", "sessions", "image_cache", "audio_cache"}
SKIP_FILES = ("*.bak", "*.bak-*", "*.bak*", "*.pyc", "*.lock", "*.pid", "*.log")
SECRET_PATTERNS = (".env", ".env.*", "*cookies*", "*token*.json", "*token*.pickle", "*session*.json",
                   "client_secret*", "credentials*.json", "api_keys*.json", "oauth_creds.json",
                   "google_accounts.json", "auth.json", "*.patch.yml")
NOT_SECRET = (".env.example",)

# (куда в архиве, откуда, раздел). Раздел "secret" — целиком в зашифрованный архив.
SOURCES = [
    # Claude Code
    ("claude/settings.json", HOME / ".claude" / "settings.json", "config"),
    ("claude/skills", HOME / ".claude" / "skills", "config"),
    ("claude/plugins", HOME / ".claude" / "plugins", "config"),
    ("claude/memory_project", HOME / ".claude" / "projects" / "C--Users-Owner-Desktop-project" / "memory", "config"),
    # Antigravity / Gemini (основной и Jio)
    ("antigravity/GEMINI.md", HOME / ".gemini" / "GEMINI.md", "config"),
    ("antigravity/config", HOME / ".gemini" / "config", "config"),
    ("antigravity/mcp", HOME / ".gemini" / "antigravity" / "mcp", "config"),
    ("antigravity_jio/GEMINI.md", JIO / ".gemini" / "GEMINI.md", "config"),
    # C:\Users\Jio\.gemini\config — ссылка (junction) на ~\.gemini\config владельца, отдельно не копируется
    ("agents/AGENTS.md", HOME / ".agents" / "AGENTS.md", "config"),
    # Библиотека веб-дизайна и монтажа (скилл design-motion-vault; копии скилла — в claude/skills и antigravity/config/skills)
    ("design_motion_library", DESKTOP / "Design_Motion_Library", "config"),
    # Hermes
    ("hermes/config.yaml", HERMES / "config.yaml", "config"),
    ("hermes/SOUL.md", HERMES / "SOUL.md", "config"),
    ("hermes/channel_directory.json", HERMES / "channel_directory.json", "config"),
    ("hermes/memories", HERMES / "memories", "config"),
    ("hermes/skills", HERMES / "skills", "config"),
    ("hermes/cron", HERMES / "cron", "config"),
    ("hermes/bot_relay", HERMES / "bot_relay", "config"),
    ("hermes/kanban.db", HERMES / "kanban.db", "config"),
    ("hermes/projects.db", HERMES / "projects.db", "config"),
    # Скрипты запуска и прокси
    ("public_scripts", PUBLIC, "config:*.ps1,*.js,*.py,*.bat,*.vbs"),
    ("startup_folder", STARTUP, "config"),
    ("desktop", DESKTOP, "config:*.lnk,*.bat,*.url"),
    # Заготовки: промты и отчёты агентов проекта (их нет в git)
    ("prompts_local", REPO / ".prompts.local", "config"),
    # Секреты
    ("secrets/api_keys.json", DESKTOP / "api_keys.json", "secret"),
    ("secrets/agent_media", MEDIA, "secret:.env,*cookies*.json,*session*.json,youtube_token.json,client_secret*.json"),
    ("secrets/project.env", REPO / ".env", "secret"),
    ("secrets/gemini/oauth_creds.json", HOME / ".gemini" / "oauth_creds.json", "secret"),
    ("secrets/gemini/google_accounts.json", HOME / ".gemini" / "google_accounts.json", "secret"),
    ("secrets/gemini/miro_token.json", HOME / ".gemini" / "miro_token.json", "secret"),
    ("secrets/hermes/.env", HERMES / ".env", "secret"),
    ("secrets/hermes/auth.json", HERMES / "auth.json", "secret"),
    ("secrets/hermes/vault", HERMES / "vault", "secret"),
    ("secrets/deepseek_profiles", HOME / ".dsh" / "profiles", "secret"),
]


LOG_FILE = Path(__file__).with_name("log") / "backup_ai_setup.log"


def log(msg: str) -> None:
    """В консоль (если есть) и в журнал agent_hub/log/backup_ai_setup.log — для запуска по расписанию."""
    try:
        print(msg, flush=True)
    except Exception:  # noqa: BLE001 — у pythonw нет консоли
        pass
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        if LOG_FILE.is_file() and LOG_FILE.stat().st_size > 512 * 1024:
            LOG_FILE.replace(LOG_FILE.with_suffix(".log.1"))
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
    except OSError:
        pass


def _match(name: str, patterns) -> bool:
    return any(fnmatch.fnmatch(name.lower(), p.lower()) for p in patterns)


def is_secret_name(name: str) -> bool:
    return not _match(name, NOT_SECRET) and _match(name, SECRET_PATTERNS)


def copy_tree(src: Path, dst_cfg: Path, dst_sec: Path, rel: str, only: tuple, force_secret: bool, stats: dict) -> None:
    """Копирует файл или папку (по ссылкам — содержимое), раскладывая секреты отдельно."""
    if src.is_file():
        items = [(src, Path(rel))]
    elif only:  # маски — только файлы верхнего уровня (рабочий стол, Public, корень agent_media)
        items = [(p, Path(rel) / p.name) for p in src.iterdir() if p.is_file()]
    else:
        items = []
        for root, dirs, files in os.walk(src, followlinks=True):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for f in files:
                p = Path(root) / f
                items.append((p, Path(rel) / p.relative_to(src)))
    for p, r in items:
        name = p.name
        if only and not _match(name, only):
            continue
        if _match(name, SKIP_FILES) and not force_secret:
            continue
        try:
            size = p.stat().st_size
        except OSError:
            continue
        if size > MAX_FILE:
            stats["skipped_big"].append(f"{p} ({size // 2**20} МБ)")
            continue
        secret = force_secret or is_secret_name(name)
        dst = (dst_sec if secret else dst_cfg) / r
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copy2(p, dst)
            stats["secret" if secret else "config"] += 1
        except OSError as e:
            stats["errors"].append(f"{p}: {e}")


def ascii_path(path: Path) -> str:
    """Короткий путь 8.3 без кириллицы: gpg из Git для Windows не понимает «C:\\Users\\Owner»."""
    import ctypes
    buf = ctypes.create_unicode_buffer(1024)
    if ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, len(buf)):
        return buf.value
    return str(path)


def export_secret_store(sec: Path, stats: dict) -> None:
    """Ключи из зашифрованного DPAPI-хранилища — в архив секретов (он шифруется паролем gpg).

    Сам файл хранилища в копию не идёт: DPAPI расшифровывается только на этом компьютере.
    Восстановление на новом ПК: положить api_keys.json на рабочий стол и выполнить python secret_store.py migrate.
    """
    try:
        import secret_store
        if not secret_store.exists():
            return
        rows = secret_store.load()
    except Exception as e:  # noqa: BLE001
        stats["errors"].append(f"хранилище ключей не прочитано: {e}")
        return
    sec.mkdir(parents=True, exist_ok=True)
    (sec / "api_keys.json").write_text(json.dumps({"keys": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
    stats["secret"] += 1


def gpg_env() -> dict:
    """Папка ключей gpg — ~/.gnupg, но путём без кириллицы (иначе gpg падает, не открыв окна пароля)."""
    home = HOME / ".gnupg"
    home.mkdir(exist_ok=True)
    env = os.environ.copy()
    short = ascii_path(home).replace(chr(92), "/")
    if len(short) > 1 and short[1] == ":":  # gpg из Git (MSYS) ждёт /c/..., а не C:/...
        short = "/" + short[0].lower() + short[2:]
    env["GNUPGHOME"] = short
    return env


def run(cmd, **kw) -> str:
    kw.setdefault("timeout", 300)
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), **kw)
    return (r.stdout or "") + (r.stderr or "")


def write_inventory(dst: Path, stats: dict) -> None:
    """Списки установленного: чтобы после переустановки системы знать, что ставить."""
    inv = dst / "inventory"
    inv.mkdir(parents=True, exist_ok=True)
    claude_json = HOME / ".claude.json"
    if claude_json.is_file():
        try:
            servers = json.loads(claude_json.read_text(encoding="utf-8")).get("mcpServers", {})
            (dst / "claude").mkdir(parents=True, exist_ok=True)
            (dst / "claude" / "mcp_servers.json").write_text(json.dumps(servers, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as e:  # noqa: BLE001
            stats["errors"].append(f"~/.claude.json: {e}")
    pairs = {
        "npm_global.txt": ["cmd", "/c", "npm", "ls", "-g", "--depth=0"],
        "pip_python310.txt": [str(PY310), "-m", "pip", "freeze"],
        "scheduled_tasks.txt": ["powershell", "-NoProfile", "-Command",
                                "Get-ScheduledTask | ? { $_.TaskPath -notlike '\\Microsoft\\*' } | "
                                "Select TaskName,State,@{n='Action';e={($_.Actions|%{\"$($_.Execute) $($_.Arguments)\"}) -join ';'}} | Format-List | Out-String -Width 400"],
        "startup_run_key.txt": ["reg", "query", r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run"],
        "desktop_shortcuts.txt": ["powershell", "-NoProfile", "-Command",
                                  "$s=New-Object -ComObject WScript.Shell; Get-ChildItem \"$env:USERPROFILE\\Desktop\\*.lnk\" | % { $l=$s.CreateShortcut($_.FullName); \"$($_.Name)`n  -> $($l.TargetPath) $($l.Arguments)`n  в папке: $($l.WorkingDirectory)\" }"],
        "programs.txt": ["powershell", "-NoProfile", "-Command",
                         "Get-ItemProperty HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*,HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*,HKLM:\\Software\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\* -ErrorAction SilentlyContinue | ? DisplayName | Sort DisplayName | % { \"$($_.DisplayName)  $($_.DisplayVersion)\" }"],
    }
    for fname, cmd in pairs.items():
        try:
            (inv / fname).write_text(run(cmd), encoding="utf-8")
        except Exception as e:  # noqa: BLE001
            stats["errors"].append(f"{fname}: {e}")
    for task in ("AG Unlocker DNS", "AG Unlocker Reopen"):
        xml = run(["schtasks", "/Query", "/TN", task, "/XML"])
        if xml.lstrip().startswith("<?xml"):
            (inv / f"task_{task.replace(' ', '_')}.xml").write_text(xml, encoding="utf-8")


def git_bundle(dst: Path, stats: dict) -> None:
    for repo in (BRIDGE, MEDIA):
        if not (repo / ".git").is_dir():
            continue
        out = dst / f"{repo.name}.bundle"
        res = run(["git", "-C", str(repo), "bundle", "create", str(out), "--all"])
        if not out.is_file():
            stats["errors"].append(f"git bundle {repo.name}: {res.strip()[:300]}")
        # Незакоммиченные правки агентов (изменённые и новые файлы по .gitignore) — копией поверх бандла
        listing = run(["git", "-C", str(repo), "-c", "core.quotepath=false", "ls-files", "-m", "-o", "--exclude-standard"])
        for line in listing.splitlines():
            src = repo / line.strip()
            if src.is_file() and src.stat().st_size <= MAX_FILE:
                target = dst / f"{repo.name}_uncommitted" / line.strip()
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, target)


def gitleaks_sweep(cfg: Path, sec: Path, stats: dict) -> None:
    """Всё, что gitleaks считает секретом, переносится из открытой части в зашифрованную."""
    exe = shutil.which("gitleaks")
    if not exe:
        stats["errors"].append("gitleaks не найден — открытая часть не проверена сканером")
        return
    report = cfg.parent / "gitleaks.json"
    run([exe, "dir", str(cfg), "--redact", "--no-banner", "-f", "json", "-r", str(report)], timeout=900)
    try:
        findings = json.loads(report.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        findings = []
    moved = set()
    for f in findings:
        p = Path(f.get("File", ""))
        if p.is_file() and p not in moved:
            rel = p.relative_to(cfg)
            dst = sec / "found_by_gitleaks" / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(p), str(dst))
            moved.add(p)
            stats["moved_by_gitleaks"].append(str(rel))
    report.unlink(missing_ok=True)


def google_drives() -> list[Path]:
    out = []
    for letter in string.ascii_uppercase:
        p = Path(f"{letter}:\\Мой диск")
        try:
            if p.is_dir():
                out.append(p)
        except OSError:
            pass
    return out


def prune(folder: Path) -> None:
    for prefix in ("ai_setup_", "ai_secrets_"):
        files = sorted(folder.glob(prefix + "*"), key=lambda p: p.name, reverse=True)
        for old in files[KEEP:]:
            old.unlink(missing_ok=True)


def main() -> int:
    ap = argparse.ArgumentParser(description="Резервная копия настроек ИИ-агентов и мостов")
    ap.add_argument("--no-secrets", action="store_true", help="только настройки, без зашифрованных секретов")
    ap.add_argument("--no-drive", action="store_true", help="не копировать на Google Диски")
    args = ap.parse_args()

    stamp = time.strftime("%Y-%m-%d_%H%M")
    log(f"--- Старт копии {stamp} ({'без секретов' if args.no_secrets else 'с секретами'})")
    work = Path(tempfile.mkdtemp(prefix="ai_backup_"))
    cfg, sec = work / "ai_setup", work / "ai_secrets"
    stats = {"config": 0, "secret": 0, "skipped_big": [], "errors": [], "moved_by_gitleaks": []}
    try:
        for rel, src, kind in SOURCES:
            if not src.exists():
                continue
            section, _, masks = kind.partition(":")
            only = tuple(m.strip() for m in masks.split(",") if m.strip())
            force_secret = section == "secret"
            rel_in = rel[len("secrets/"):] if rel.startswith("secrets/") else rel
            copy_tree(src, cfg, sec, rel_in, only, force_secret, stats)
        if not args.no_secrets:
            export_secret_store(sec, stats)
        write_inventory(cfg, stats)
        git_bundle(cfg, stats)
        gitleaks_sweep(cfg, sec, stats)
        if RESTORE_DOC.is_file():
            shutil.copy2(RESTORE_DOC, cfg / "RESTORE.md")
        (cfg / "backup_info.json").write_text(json.dumps({
            "created": stamp, "files_config": stats["config"], "files_secret": stats["secret"],
            "skipped_big": stats["skipped_big"], "moved_by_gitleaks": stats["moved_by_gitleaks"],
            "errors": stats["errors"],
        }, ensure_ascii=False, indent=2), encoding="utf-8")

        produced = [Path(shutil.make_archive(str(work / f"ai_setup_{stamp}"), "zip", cfg))]
        if not args.no_secrets:
            plain = Path(shutil.make_archive(str(work / f"ai_secrets_{stamp}"), "zip", sec))
            enc = work / f"ai_secrets_{stamp}.zip.gpg"
            log("Шифрую секреты: gpg откроет окно — введите пароль дважды (его нужно запомнить).")
            subprocess.run([str(GPG), "--symmetric", "--cipher-algo", "AES256", "--yes", "--output", str(enc), str(plain)],
                           check=False, timeout=900, env=gpg_env())
            plain.unlink(missing_ok=True)
            if enc.is_file() and enc.stat().st_size > 0:
                produced.append(enc)
            else:
                stats["errors"].append("секреты не зашифрованы (окно gpg закрыто или пароль не введён) — в копию не попали")

        targets = [DESKTOP / BACKUP_DIR_NAME]
        if not args.no_drive:
            targets += [d / BACKUP_DIR_NAME for d in google_drives()]
        for t in targets:
            try:
                t.mkdir(parents=True, exist_ok=True)
                for f in produced:
                    shutil.copy2(f, t / f.name)
                if RESTORE_DOC.is_file():
                    shutil.copy2(RESTORE_DOC, t / "RESTORE.md")
                prune(t)
                log(f"OK  {t}")
            except OSError as e:
                stats["errors"].append(f"{t}: {e}")
                log(f"ERR {t}: {e}")

        log(f"Файлов: настройки {stats['config']}, секреты {stats['secret']}; "
            f"архивы: {', '.join(f'{p.name} ({p.stat().st_size // 1024} КБ)' for p in produced)}")
        for k in ("moved_by_gitleaks", "skipped_big", "errors"):
            if stats[k]:
                log(f"{k}: " + "; ".join(stats[k][:20]))
        return 1 if any("не зашифрованы" in e for e in stats["errors"]) else 0
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
