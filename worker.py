# -*- coding: utf-8 -*-
"""
worker.py - «одноразовый» бот для GitHub Actions.

Запускается, разбирает накопившиеся сообщения, отвечает готовыми сторис
и завершается. Памяти между запусками нет и не нужно: очередь непрочитанных
сообщений хранит сам телеграм, а всё, что нужно для сторис, приходит
в подписи к фотографии.

Формат подписи (разделитель - косая черта, пробелы не важны):

    Ирина
    Ирина / Серебристая кошка
    Ирина / МАНИКЮР · ЦВЕТНОЙ ТОП
    Ирина / Серебристая кошка / МАНИКЮР · ЦВЕТНОЙ ТОП

Чего не хватило - подставится само: категория по специальности мастера,
название по категории.

Две фотографии, отправленные одним альбомом, превращаются в сторис
«до и после»: первая ДО, вторая ПОСЛЕ.

Переменные окружения:
    BOT_TOKEN        - токен от @BotFather
    ALLOWED_USER_ID  - ваш telegram id, можно несколько через запятую
"""

from __future__ import annotations

import io
import json
import logging
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime

import render
from render import ALL_MASTERS, CATEGORIES, MASTERS

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s | %(message)s",
    stream=sys.stdout,
)
log = logging.getLogger("worker")

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
ALLOWED_IDS = {
    int(x) for x in os.environ.get("ALLOWED_USER_ID", "").replace(" ", "").split(",") if x
}
API = f"https://api.telegram.org/bot{BOT_TOKEN}"

DENY_TEXT = (
    "Здравствуйте. Этот бот работает только для администратора студии «Лупалова». "
    "Записаться можно в профиле @lupalova.studio или по телефону +7 (905) 523-77-29."
)

# Категория по умолчанию - по специальности мастера
DEFAULT_CATEGORY: dict[str, str] = {}
for _spec, _names in MASTERS.items():
    if "Маникюр" in _spec:
        _cat = "МАНИКЮР · ГЕЛЬ-ЛАК"
    elif "Стрижки" in _spec:
        _cat = "СТРИЖКА · УКЛАДКА"
    elif "Брови" in _spec:
        _cat = "БРОВИ · ЛАМИНИРОВАНИЕ"
    else:
        _cat = "ОБРАЗ · МАКИЯЖ"
    for _n in _names:
        DEFAULT_CATEGORY[_n] = _cat


# --------------------------------------------------------------------------
# Тонкий слой над Bot API, без внешних зависимостей
# --------------------------------------------------------------------------


def api(method: str, params: dict | None = None, retries: int = 3) -> dict:
    url = f"{API}/{method}"
    data = urllib.parse.urlencode(params or {}).encode()
    last: Exception | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, data=data)
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read().decode())
        except Exception as e:
            last = e
            log.warning("%s: попытка %d не удалась: %s", method, attempt + 1, e)
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"{method} не отработал: {last}")


def send_message(chat_id: int, text: str) -> None:
    api("sendMessage", {"chat_id": chat_id, "text": text})


def send_document(chat_id: int, blob: bytes, filename: str, caption: str) -> None:
    """multipart/form-data вручную, чтобы не тянуть requests."""
    boundary = "----lupalova" + os.urandom(8).hex()
    parts: list[bytes] = []

    def field(name: str, value: str) -> None:
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
        )

    field("chat_id", str(chat_id))
    field("caption", caption)
    parts.append(
        f'--{boundary}\r\nContent-Disposition: form-data; name="document"; '
        f'filename="{filename}"\r\nContent-Type: image/jpeg\r\n\r\n'.encode()
    )
    parts.append(blob)
    parts.append(f"\r\n--{boundary}--\r\n".encode())
    body = b"".join(parts)

    req = urllib.request.Request(
        f"{API}/sendDocument",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    with urllib.request.urlopen(req, timeout=120) as r:
        resp = json.loads(r.read().decode())
    if not resp.get("ok"):
        raise RuntimeError(f"sendDocument вернул: {resp}")


def download(file_id: str) -> bytes:
    info = api("getFile", {"file_id": file_id})
    if not info.get("ok"):
        raise RuntimeError(f"getFile вернул: {info}")
    path = info["result"]["file_path"]
    url = f"https://api.telegram.org/file/bot{BOT_TOKEN}/{path}"
    with urllib.request.urlopen(url, timeout=120) as r:
        return r.read()


# --------------------------------------------------------------------------
# Разбор подписи
# --------------------------------------------------------------------------


def find_master(chunk: str) -> str | None:
    c = chunk.strip().lower()
    for name in ALL_MASTERS:
        if c == name.lower():
            return name
    # «мастер Ирина», «ирина  » и прочие вольности
    for name in ALL_MASTERS:
        if name.lower() in c.split():
            return name
    return None


def looks_like_category(chunk: str) -> bool:
    c = chunk.strip()
    if not c:
        return False
    if c.upper() in (x.upper() for x in CATEGORIES):
        return True
    letters = [ch for ch in c if ch.isalpha()]
    # категория пишется капсом и обычно с разделителем
    return bool(letters) and all(ch.isupper() for ch in letters) and len(c) > 4


def parse_caption(caption: str) -> tuple[str | None, str | None, str | None]:
    """Возвращает (мастер, название, категория). Любое поле может быть None."""
    text = (caption or "").replace("|", "/").replace("\n", "/")
    chunks = [c.strip() for c in text.split("/") if c.strip()]

    master = title = category = None
    rest: list[str] = []

    for c in chunks:
        if master is None and find_master(c):
            master = find_master(c)
            continue
        rest.append(c)

    for c in rest:
        if category is None and looks_like_category(c):
            category = c
        elif title is None:
            title = c

    return master, title, category


def masters_hint() -> str:
    lines = ["Не понял, кто мастер. Напишите имя в подписи к фото.", ""]
    for spec, names in MASTERS.items():
        lines.append(f"{spec}: {', '.join(names)}")
    lines += [
        "",
        "Примеры подписи:",
        "  Ирина",
        "  Ирина / Серебристая кошка",
        "  Ирина / Серебристая кошка / МАНИКЮР · ЦВЕТНОЙ ТОП",
    ]
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Обработка
# --------------------------------------------------------------------------


def photo_file_id(msg: dict) -> str | None:
    if "photo" in msg:
        return msg["photo"][-1]["file_id"]
    doc = msg.get("document")
    if doc:
        mt = (doc.get("mime_type") or "").lower()
        name = (doc.get("file_name") or "").lower()
        if mt.startswith("image/") or name.endswith(
            (".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".tif", ".tiff", ".bmp")
        ):
            return doc["file_id"]
    return None


def handle(job: dict) -> None:
    """job: {'chat_id':…, 'caption':…, 'file_ids':[…]}"""
    chat_id = job["chat_id"]
    master, title, category = parse_caption(job["caption"])

    if not master:
        send_message(chat_id, masters_hint())
        return

    category = category or DEFAULT_CATEGORY.get(master, "")
    title = title or render.suggest_title(category)

    blobs = [download(fid) for fid in job["file_ids"][:2]]

    if len(blobs) >= 2:
        img = render.render_before_after(blobs[0], blobs[1], master, title, category)
        kind = "до и после"
    else:
        img = render.render_story(blobs[0], master, title, category)
        kind = "сторис"

    jpeg = render.to_jpeg_bytes(img)
    fname = f"story_{translit(master)}_{datetime.now():%Y-%m-%d_%H%M}.jpg"
    caption = f"{title}\n{category}\nМастер {master}"

    send_document(chat_id, jpeg, fname, caption)
    log.info("Отправлено (%s): %s, %d КБ", kind, fname, len(jpeg) // 1024)


def translit(name: str) -> str:
    table = {
        "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
        "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
        "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
        "ф": "f", "х": "h", "ц": "c", "ч": "ch", "ш": "sh", "щ": "sch",
        "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
    }
    out = "".join(table.get(ch, table.get(ch.lower(), ch)) for ch in name.lower())
    return "".join(ch for ch in out if ch.isalnum()) or "master"


def collect(updates: list[dict]) -> list[dict]:
    """Складывает альбомы (media_group_id) в одну задачу."""
    jobs: list[dict] = []
    groups: dict[str, dict] = {}

    for u in updates:
        msg = u.get("message") or u.get("channel_post")
        if not msg:
            continue

        uid = (msg.get("from") or {}).get("id")
        chat_id = msg["chat"]["id"]

        if not ALLOWED_IDS:
            # Секрет ALLOWED_USER_ID ещё не заполнен. Ничего не рендерим,
            # только подсказываем, какой id вписать - иначе бот отвечал бы всем.
            log.warning("Режим настройки: ALLOWED_USER_ID пуст, пришло от id=%s", uid)
            send_message(
                chat_id,
                "Бот запущен, но ещё не настроен.\n\n"
                f"Ваш telegram id: {uid}\n\n"
                "Добавьте его в секрет ALLOWED_USER_ID в настройках репозитория "
                "(Settings - Secrets and variables - Actions), и бот заработает.",
            )
            continue

        if uid not in ALLOWED_IDS:
            log.warning("Отказ: id=%s", uid)
            send_message(chat_id, DENY_TEXT)
            continue

        text = msg.get("text") or ""
        if text.startswith("/start") or text.startswith("/help"):
            send_message(chat_id, HELP)
            continue
        if text.startswith("/id"):
            send_message(chat_id, f"Ваш id: {uid}")
            continue

        fid = photo_file_id(msg)
        if not fid:
            if text:
                send_message(chat_id, HELP)
            continue

        caption = msg.get("caption") or ""
        gid = msg.get("media_group_id")

        if gid:
            g = groups.get(gid)
            if g is None:
                g = {"chat_id": chat_id, "caption": caption, "file_ids": []}
                groups[gid] = g
                jobs.append(g)
            g["file_ids"].append(fid)
            if caption and not g["caption"]:
                g["caption"] = caption
        else:
            jobs.append({"chat_id": chat_id, "caption": caption, "file_ids": [fid]})

    return jobs


HELP = (
    "Пришлите фото работы и напишите в подписи к нему имя мастера.\n\n"
    "Примеры подписи:\n"
    "  Ирина\n"
    "  Ирина / Серебристая кошка\n"
    "  Ирина / Серебристая кошка / МАНИКЮР · ЦВЕТНОЙ ТОП\n\n"
    "Название и категорию можно не писать, подставлю сам.\n"
    "Две фотографии одним альбомом - сделаю сторис до и после.\n\n"
    "Лучше отправлять файлом, так не теряется качество."
)


def main() -> int:
    if not BOT_TOKEN:
        log.error("Не задан BOT_TOKEN")
        return 1

    render.ensure_fonts()

    resp = api("getUpdates", {"timeout": 0, "limit": 20, "allowed_updates": '["message"]'})
    updates = resp.get("result", [])
    if not updates:
        log.info("Новых сообщений нет")
        return 0

    log.info("Получено обновлений: %d", len(updates))
    jobs = collect(updates)
    log.info("Задач на рендер: %d", len(jobs))

    for job in jobs:
        try:
            handle(job)
        except Exception as e:
            log.exception("Задача упала")
            try:
                send_message(job["chat_id"], f"Не смог собрать сторис: {e}")
            except Exception:
                pass

    # Подтверждаем обработку: телеграм больше не отдаст эти сообщения.
    # Делаем это в самом конце, чтобы падение не съело фотографию.
    last = updates[-1]["update_id"]
    api("getUpdates", {"offset": last + 1, "timeout": 0, "limit": 1})
    log.info("Подтверждено до update_id=%d", last)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
