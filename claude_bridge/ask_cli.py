import argparse
import asyncio
import os
import sys

# Ensure local imports
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import antigravity_client
import gemini_client

def main():
    parser = argparse.ArgumentParser(description="Инструмент вызова Antigravity и Gemini 4 Argon для Claude Code.")
    parser.add_argument("prompt", help="Текст задачи/промпта")
    parser.add_argument("--target", choices=["antigravity", "argon", "chat", "auto"], default="auto",
                        help="Целевой исполнитель (antigravity, argon, chat или auto)")
    parser.add_argument("--model", choices=list(antigravity_client.JIO_MODEL_ORDER), default=antigravity_client.JIO_MODEL,
                        help="Модель Antigravity Jio: gemini-4-neon-high (по умолчанию) или gemini-4-hydrogen-xhigh; вторая — запасная")
    parser.add_argument("--account", type=int, default=None,
                        help="Индекс аккаунта для Gemini Argon (по умолчанию активный с подпиской из rules.json)")

    args = parser.parse_args()

    target = args.target
    if target == "auto":
        argon_keywords = [
            "архитектур", "спроектируй с нуля", "математик", "физик", "стереометр",
            "алгоритм", "симуляци", "сложн", "новый модуль", "генераци", "3d"
        ]
        if any(kw in args.prompt.lower() for kw in argon_keywords):
            target = "argon"
        else:
            target = "antigravity"

    print(f"=== ВЫЗОВ {target.upper()} ===")
    if target == "chat":
        res = antigravity_client.send_chat_message(args.prompt, title="Claude Code")
        print(res)
    elif target == "antigravity":
        res = antigravity_client.run_subagent(args.prompt, model=args.model)
        print("\n=== ОТВЕТ ANTIGRAVITY ===\n")
        print(res)
    elif target == "argon":
        res = asyncio.run(gemini_client.ask_argon(args.prompt, account_index=args.account))
        print("\n=== ОТВЕТ GEMINI 4 ARGON ===\n")
        print(res)

if __name__ == "__main__":
    main()
