# Медиа для агентов: `flow`, `vids`, `music`, `voice`

Все четыре — исполнители: любой агент, которому вы разрешили, даёт им задачу через `ask_agent` и получает путь к файлу. Подключайте
только нужные, это вопрос `agents` при [установке](../INSTALL_AGENT.md).

| Агент | Что делает | Что нужно | Что тратит |
|---|---|---|---|
| `flow` | видео по описанию, `.mp4` | Chrome и вход Google | кредиты Google Flow |
| `vids` | монтаж: клипы, картинки, надписи, звук → один `.mp4` | Chrome, вход Google, ffmpeg | ничего; ИИ-клипы внутри — месячный запас секунд Vids |
| `music` | фоновая музыка без слов ровно под длину, `.wav` | Chrome, вход Google, ffmpeg | кредиты Flow Music |
| `voice` | озвучка текста, `.mp3` | ключ API, ffmpeg | лимит или деньги ключа |

**Звук не играет.** Окна открываются без звука, инструменты ничего не проигрывают. В самих файлах звук остаётся.

Готовые файлы ложатся в `Desktop\agent_media\videos`; другое место — `"MEDIA_ROOT"` в `bridge_local.json`. Существующий файл мост не
перезаписывает, а добавляет `_v02`.

## Общая настройка
```powershell
winget install --id Gyan.FFmpeg -e
```
Затем откройте новый терминал и повторите шаги 2–5 установки. `flow`, `vids` и `music` работают в одном отдельном окне Chrome и идут
по очереди. Войти в Google в нём может только человек: `bridge.ps1 show`.

**Не повторяйте задачу вслепую.** Если агент сообщил об ошибке после отправки, сначала посмотрите ответ: результат мог быть уже
сделан и оплачен.

## Видео: `flow`
```text
ask_agent(
  to="flow",
  prompt="Крупный план: капля падает в стакан воды, замедленная съёмка, мягкий боковой свет, камера неподвижна",
  aspect_ratio="9:16",
  save_as="C:\\Users\\name\\project\\drop.mp4"
)
```
В командной строке:
```powershell
python agent_hub\hub_cli.py send --from owner --to flow --prompt "Крупный план: капля падает в стакан" --aspect-ratio 9:16 --save-as drop.mp4
```

## Монтаж: `vids`
Задача — план в JSON (или путь к файлу `.json`):

```json
{
  "title": "Капля",
  "aspect": "9:16",
  "scenes": [
    {"media": "C:/media/drop.mp4", "title": "Почему капля круглая?", "title_y": 0.2, "audio": "C:/media/voice.mp3"},
    {"media": "C:/media/scheme.png", "seconds": 4},
    {"gen": {"prompt": "water drop on a leaf, macro, morning light", "seconds": 5}}
  ]
}
```
- `media` — клип или картинка, `audio` начинается вместе со сценой, `seconds` — длина сцены.
- `gen` — ИИ-клип на 3–15 секунд. Он тратит запас секунд; за один запуск не больше трёх.
- План проверяется до открытия браузера, ошибка ничего не стоит. Проект остаётся на вашем Диске, его можно поправить руками.

```powershell
python gemini_bridge\vids_bridge.py check
python gemini_bridge\vids_bridge.py make plan.json --out C:\media\drop_final.mp4
python gemini_bridge\vids_bridge.py export "https://docs.google.com/videos/d/…" --out C:\media\drop_v2.mp4
```
`export` выгружает проект после ваших правок и лимитов не тратит. Мост сделан под русский интерфейс Google Vids.

## Музыка: `music`
Первый раз человек входит и принимает условия сайта сам:
```powershell
python gemini_bridge\flow_music.py login
python gemini_bridge\flow_music.py check
```
`check` ничего не генерирует. Затем:

```text
ask_agent(to="music", prompt='{"prompt": "rainy evening, light curiosity", "duration": 38, "style": "calm"}', save_as="rain.wav")
```
`style`: `calm`, `playful` или `none` (только ваше описание). Короткий трек мост повторяет в ритме с плавным стыком. Свои стили —
словарь `STYLES` в `gemini_bridge/flow_music.py`. Рядом с треком ложатся карточка с описанием и список того, что проверить на слух.

Без новых трат:
```powershell
python gemini_bridge\flow_music.py fit track.wav --duration 45
python gemini_bridge\flow_music.py list
```
`list` показывает задачи; если скачать трек не вышло, `run` заберёт уже оплаченный. `retry` генерирует заново и **снова тратит кредиты**.

## Озвучка: `voice`
1. Возьмите ключ: [Google AI Studio](https://aistudio.google.com/apikey) или [ElevenLabs](https://elevenlabs.io).
2. «Хаб агентов» → «Ключи»: для кого — `tts`, провайдер — Google или ElevenLabs. Ключ хранится в зашифрованном виде, в чат его
   не отправляйте. Можно и через переменную `GEMINI_API_KEY` или `ELEVENLABS_API_KEY`.

```text
ask_agent(to="voice", prompt="Капля круглая, потому что вода стягивает свою поверхность.", save_as="voice.mp3")
```
Читается весь `prompt`, поэтому без пояснений; до 3000 знаков. Выбрать сервис для одной задачи:
`{"text": "…", "preset": "elevenlabs"}`.

Голос и манера — в `bridge_local.json` (все строки необязательны):
```json
{
  "VOICE_ENGINE": "gemini",
  "VOICE_GEMINI": "Kore",
  "VOICE_STYLE": "calm, friendly narration, clear diction",
  "VOICE_ELEVENLABS": "JBFqnCBsd6RMkjVDRZzb",
  "VOICE_LANGUAGE": "ru"
}
```
`VOICE_ELEVENLABS` — номер голоса из вашего кабинета ElevenLabs, `VOICE_LANGUAGE` нужен только ему.

## Свой инструмент вместо встроенного
Есть своя программа озвучки или музыки? Укажите путь, мост будет запускать её:
```json
{ "VOICE_TOOL": "C:\\tools\\my_voice.py", "FLOW_MUSIC_TOOL": "C:\\tools\\my_music.py" }
```
- Озвучка запускается как `my_voice.py --file текст.txt --out файл.mp3 [--preset имя]` и должна создать файл.
- Музыка — `my_music.py make --slug имя --duration 38 [--style имя] -- "описание"`; последней строкой вывести `готово: C:\…\track.wav`.

## Всё вместе
Поручение для Claude Code, Codex или Antigravity обычными словами:

> Сделай вертикальный ролик на 20 секунд «Почему капля круглая». Озвучь через voice, один клип сними через flow, музыку возьми из music,
> собери в vids. Перед каждой тратой кредитов назови её мне и дождись согласия.

## Условия сервисов
Мост управляет сайтами вместо человека и зависит от их вёрстки. Проверьте условия Flow, Vids и Flow Music сами. Права на коммерческое
использование зависят от вашего тарифа.
