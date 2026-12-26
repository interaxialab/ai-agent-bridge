"""Проверка установки на чистой Windows (GitHub Actions): те же команды, что даёт человеку INSTALL_AGENT.md."""
import asyncio
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(sys.argv[1]).resolve()
HOME = Path.home()


def run(args, want=0, cwd=ROOT):
    r = subprocess.run(args, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
                       stdin=subprocess.DEVNULL)
    print(f"\n$ {' '.join(map(str, args))}\n{r.stdout}{r.stderr}", flush=True)
    assert want is None or r.returncode == want, f"код {r.returncode}, ожидался {want}"
    return r.stdout


def bridge(*args, want=0, cwd=ROOT):
    return run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(Path(cwd, "bridge.ps1")), *args], want, cwd)


def onboard(*args, want=0):
    return run([sys.executable, "bridge_onboard.py", *args], want)


# Чужие настройки, которые установка обязана сохранить
(HOME / ".claude.json").write_text(json.dumps({"numStartups": 3, "mcpServers": {"mine": {"command": "x"}}}), encoding="utf-8")

found = json.loads(onboard("detect"))
assert found["python"]["ok"] and not found["missing_pip"] and not found["other_bridge_copies"], found
assert found["agents"]["claude"] and not found["agents"]["hermes"], found["agents"]
ids = [q["id"] for q in json.loads(onboard("questions"))]
assert {"agents", "rights"} <= set(ids), ids
assert bool(found["agents"]["voice"]) == bool(found["ffmpeg"]), found

answers = ROOT / "answers.json"
answers.write_text(json.dumps({"agents": ["claude", "hermes"]}), encoding="utf-8")
onboard("apply", "answers.json", want=1)  # Hermes на этом ПК нет
answers.write_text(json.dumps({"agents": ["claude", "argon"], "rights": "custom", "custom_rights": {"claude": ["argon"]}}),
                   encoding="utf-8")
onboard("apply", "answers.json", "--dry-run")
assert not (ROOT / "bridge_local.json").exists()
onboard("apply", "answers.json")
answers.unlink()

bridge("install", "-DryRun")
assert "team_bridge" not in (HOME / ".claude.json").read_text(encoding="utf-8")
bridge("install")
conf = json.loads((HOME / ".claude.json").read_text(encoding="utf-8"))
assert conf["numStartups"] == 3 and conf["mcpServers"]["mine"] == {"command": "x"} and "team_bridge" in conf["mcpServers"]
assert not (HOME / ".gemini" / "GEMINI.md").exists(), "настройки невыбранного агента тронуты"
bridge("doctor")
assert "Изменений не нужно" in bridge("install")
if (ROOT / ".git").exists():
    assert not run(["git", "status", "--porcelain"]).strip(), "установка изменила файлы из git: обновление упрётся в конфликт"

try:
    bridge("start")
except AssertionError:
    for f in sorted(Path(ROOT, "agent_hub", "log").glob("*")):
        print(f"--- {f.name}\n{f.read_text(encoding='utf-8', errors='replace')[-4000:]}")
    run(["cscript", "//nologo", str(ROOT / "agent_hub" / "run_pc_bridge.vbs")], want=None)
    run(["powershell", "-NoProfile", "-Command",
         "Get-CimInstance Win32_Process -Filter \"Name like 'py%'\" | Select-Object ProcessId,CommandLine | Format-List"], want=None)
    raise
status = bridge("status", want=None)
assert "[XX]" not in status, status
with urllib.request.urlopen("http://127.0.0.1:8767/api/ping", timeout=10) as r:
    assert json.load(r)["ok"]
try:
    urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:8767/api/ping", headers={"Origin": "https://example.com"}))
    raise SystemExit("служба ответила веб-странице")
except urllib.error.HTTPError as e:
    assert e.code == 403


async def mcp_check():
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    s = conf["mcpServers"]["team_bridge"]
    async with stdio_client(StdioServerParameters(command=s["command"], args=s["args"], env=dict(os.environ))) as (rd, wr):
        async with ClientSession(rd, wr) as session:
            await session.initialize()
            tools = {t.name: t for t in (await session.list_tools()).tools}
            print("инструментов:", len(tools))
            to = json.dumps(tools["ask_agent"].inputSchema, ensure_ascii=False)
            assert '"argon"' in to and '"hermes"' not in to, to
            text = (await session.call_tool("bridge_status", {})).content[0].text
            print(text)
            assert "team_bridge" in text
            denied = (await session.call_tool("ask_antigravity", {"prompt": "x"})).content[0].text
            assert "Отказ моста" in denied, denied
            listed = (await session.call_tool("desktop_list_windows", {})).content[0].text
            print(listed[:300])

asyncio.run(mcp_check())

# Вторая копия моста не должна отобрать подключения и остановить первую
second = ROOT.parent / "second copy"
run(["robocopy", str(ROOT), str(second), "/E", "/NFL", "/NDL", "/NJH", "/XD", "state", "log", ".git", "/XF", "bridge_local.json",
     "rules.local.json"], want=None)
assert "ничего не меняю" in bridge("install", want=2, cwd=second)
bridge("stop", cwd=second)
bridge("status", want=None)
with urllib.request.urlopen("http://127.0.0.1:8767/api/ping", timeout=10) as r:
    assert json.load(r)["ok"], "вторая копия остановила службу первой"

print(run(["powershell", "-NoProfile", "-Command", "Get-Content -Encoding UTF8 'agent_hub\\log\\pc_bridge.log' -Tail 30"]))
bridge("stop")
print("\nSMOKE_INSTALL_OK")
