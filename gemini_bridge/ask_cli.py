import asyncio
import sys
import os

# Ensure local imports work regardless of current working directory
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from gemini_bridge import GeminiDesktopBridge

async def main():
    if len(sys.argv) < 2:
        print("Использование: python ask_cli.py \"Ваш промпт для Gemini 4 Argon\" [account_index]")
        print("Пример: python ask_cli.py \"Напиши алгоритм сортировки\" 1")
        sys.exit(1)

    prompt = sys.argv[1]
    account_index = int(sys.argv[2]) if len(sys.argv) > 2 else None

    bridge = GeminiDesktopBridge()
    try:
        result = await bridge.execute_task(
            prompt=prompt,
            account_index=account_index,
            new_task_session=True
        )
        print("\n=== ОТВЕТ GEMINI 4 ARGON ===\n")
        print(result)
    except Exception as e:
        print(f"Ошибка вызова Gemini Desktop: {e}", file=sys.stderr)
        sys.exit(1)

if __name__ == "__main__":
    asyncio.run(main())
