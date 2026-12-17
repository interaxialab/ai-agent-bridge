"""secret_store — ключи API моста в зашифрованном виде.

Ключи хранятся в одном файле bridge_config.SECRET_STORE_PATH, зашифрованном Windows DPAPI в области
компьютера (CRYPTPROTECT_LOCAL_MACHINE): расшифровать его может только процесс на этом ПК — и под
владельцем, и под Jio, — а копия файла на другом компьютере (облако, флешка, бэкап) бесполезна.
Права на файл — только владелец, Jio, SYSTEM и администраторы. Открытым текстом ключи на диске не лежат;
резервная копия — в зашифрованном паролем архиве backup_ai_setup.py.

Формат внутри — тот же, что был у Desktop\\api_keys.json: {"keys": [{"provider", "purpose", "key", ...}]}.

    python secret_store.py status     — есть ли хранилище и сколько в нём ключей (без самих ключей)
    python secret_store.py migrate    — перенести ключи из api_keys.json (файл не удаляется)
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bridge_config as cfg  # noqa: E402

CRYPTPROTECT_UI_FORBIDDEN = 0x1
CRYPTPROTECT_LOCAL_MACHINE = 0x4
_ENTROPY = b"ai-agent-bridge/secret_store/v1"
MAGIC = b"IXBRIDGE-DPAPI1\n"


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes) -> _Blob:
    buf = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))


def _take(b: _Blob) -> bytes:
    try:
        return ctypes.string_at(b.pbData, b.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(b.pbData)


def protect(data: bytes) -> bytes:
    src, ent, out = _blob(data), _blob(_ENTROPY), _Blob()
    if not ctypes.windll.crypt32.CryptProtectData(ctypes.byref(src), "project bridge keys", ctypes.byref(ent),
                                                  None, None, CRYPTPROTECT_UI_FORBIDDEN | CRYPTPROTECT_LOCAL_MACHINE,
                                                  ctypes.byref(out)):
        raise OSError(f"CryptProtectData: ошибка {ctypes.GetLastError()}")
    return MAGIC + _take(out)


def unprotect(data: bytes) -> bytes:
    if not data.startswith(MAGIC):
        raise ValueError("не файл хранилища ключей моста")
    src, ent, out = _blob(data[len(MAGIC):]), _blob(_ENTROPY), _Blob()
    if not ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(src), None, ctypes.byref(ent), None, None,
                                                    CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out)):
        raise OSError(f"CryptUnprotectData: ошибка {ctypes.GetLastError()} (файл с другого компьютера?)")
    return _take(out)


def store_path() -> Path:
    return Path(os.environ.get("BRIDGE_SECRET_STORE_PATH") or cfg.SECRET_STORE_PATH)


def exists(path: Optional[Path] = None) -> bool:
    return (path or store_path()).is_file()


def load(path: Optional[Path] = None) -> list:
    p = path or store_path()
    data = json.loads(unprotect(p.read_bytes()).decode("utf-8"))
    return [k for k in data.get("keys", []) if isinstance(k, dict)]


def save(rows: list, path: Optional[Path] = None) -> None:
    p = path or store_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    blob = protect(json.dumps({"keys": rows}, ensure_ascii=False, indent=1).encode("utf-8"))
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_bytes(blob)
    os.replace(tmp, p)
    if load(p) != rows:
        raise OSError("хранилище ключей: записанное не совпало с прочитанным")
    _restrict_acl(p)
    load(p)  # права сужены, но файл по-прежнему читается текущим пользователем


_ACL_PS = r"""
$ErrorActionPreference = 'Stop'
$p = $env:SS_PATH
$sid = [System.Security.Principal.SecurityIdentifier]
$keep = @('S-1-5-18', 'S-1-5-32-544', [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value)
# Пользователи владелец и Jio — по списку профилей Windows (имя учётной записи может не совпадать с папкой)
$homes = @($env:SS_HOME1, $env:SS_HOME2) | Where-Object { $_ }
Get-ChildItem 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList' | ForEach-Object {
    $img = (Get-ItemProperty -LiteralPath $_.PSPath).ProfileImagePath
    if ($homes -contains $img) { $keep += $_.PSChildName }
}
$fi0 = Get-Item -LiteralPath $p
$need = @($keep | Select-Object -Unique)
$acl0 = $fi0.GetAccessControl('Access')
foreach ($s in $need) {   # явно выдать нужным: после отключения наследования они не должны пропасть
    $acl0.AddAccessRule((New-Object System.Security.AccessControl.FileSystemAccessRule((New-Object System.Security.Principal.SecurityIdentifier($s)), 'FullControl', 'Allow')))
}
$fi0.SetAccessControl($acl0)
$fi = Get-Item -LiteralPath $p                # только DACL: Set-Acl трогал бы и аудит (нужны права администратора)
$acl = $fi.GetAccessControl('Access')
$acl.SetAccessRuleProtection($true, $true)   # отключить наследование, сохранив текущие права
$fi.SetAccessControl($acl)
$acl = $fi.GetAccessControl('Access')
foreach ($r in @($acl.GetAccessRules($true, $false, $sid))) {
    if ($keep -notcontains $r.IdentityReference.Value) { [void]$acl.RemoveAccessRuleSpecific($r) }
}
$fi.SetAccessControl($acl)
($acl.GetAccessRules($true, $false, $sid) | ForEach-Object { $_.IdentityReference.Value }) -join ','
"""


def _restrict_acl(p: Path) -> str:
    """Права только у владельцев домашних папок владельца и Jio, SYSTEM и администраторов (без наследования)."""
    env = dict(os.environ, SS_PATH=str(p), SS_HOME1=str(cfg.OWNER_HOME), SS_HOME2=str(cfg.JIO_HOME))
    res = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _ACL_PS], env=env,
                         capture_output=True, text=True, encoding="utf-8", errors="replace",
                         stdin=subprocess.DEVNULL, timeout=60)
    return (res.stdout or res.stderr).strip()


def migrate(src: Optional[Path] = None) -> str:
    src = src or Path(cfg.API_KEYS_PATH)
    if not src.is_file():
        return f"нет {src} — переносить нечего"
    rows = [k for k in json.loads(src.read_text(encoding="utf-8-sig")).get("keys", []) if isinstance(k, dict)]
    have = load() if exists() else []
    seen = {(k.get("provider"), k.get("purpose"), k.get("key")) for k in have}
    added = [r for r in rows if (r.get("provider"), r.get("purpose"), r.get("key")) not in seen]
    save(have + added)
    return f"в хранилище {len(have) + len(added)} ключей (добавлено {len(added)}); файл {src} не удалён"


def main(argv: list) -> int:
    cmd = argv[0] if argv else "status"
    if cmd == "migrate":
        print(migrate())
        return 0
    if cmd == "status":
        if not exists():
            print(f"Хранилища нет ({store_path()}). Перенести ключи: python secret_store.py migrate")
            return 1
        rows = load()
        by = {}
        for r in rows:
            by[r.get("provider")] = by.get(r.get("provider"), 0) + 1
        print(f"{store_path()}: {len(rows)} ключей ({', '.join(f'{k}: {v}' for k, v in sorted(by.items()))})")
        legacy = [str(x) for x in (Path(cfg.API_KEYS_PATH), Path(cfg.API_KEYS_TXT)) if x.is_file()]
        if legacy:
            print("Ключи открытым текстом ещё лежат: " + "; ".join(legacy))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
