# -*- coding: utf-8 -*-
"""
render.py - рендер фирменных сторис студии красоты «Лупалова».

Три шаблона:
    1. вертикальное фото  - кадр на весь экран
    2. горизонтальное/квадратное - галерейная карточка на размытом фоне
    3. до/после - два кадра стопкой

Весь макет рисуется в 3240x5760 (супер-сэмплинг 3x) и в конце
уменьшается до 1080x1920 через LANCZOS.

Модуль не зависит от телеграма, его можно запускать отдельно:

    python render.py photo.jpg --master Ирина --title "Серебристая кошка" \
        --category "МАНИКЮР · ГЕЛЬ-ЛАК" -o out.jpg
"""

from __future__ import annotations

import argparse
import io
import logging
import math
import os
import random
import sys
import urllib.request
from pathlib import Path
from typing import Iterable, Sequence

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

# HEIC/HEIF с айфона. Регистрируем опенер до любых Image.open.
try:
    import pillow_heif

    pillow_heif.register_heif_opener()
    HEIF_OK = True
except Exception:  # pragma: no cover
    HEIF_OK = False

log = logging.getLogger("render")

# --------------------------------------------------------------------------
# Константы фирменного стиля
# --------------------------------------------------------------------------

W, H = 1080, 1920          # итоговый размер сторис
SS = 3                     # супер-сэмплинг
CW, CH = W * SS, H * SS    # размер рабочего холста

CREAM = (244, 239, 229)
GOLD = (196, 160, 96)
BRIGHTGOLD = (231, 199, 126)
DARK = (42, 34, 24)
SHADE = (30, 24, 17)        # подложки и градиенты
CONTACT = (214, 203, 184)   # строка контактов
MASTERTEXT = (226, 214, 193)  # строка «Мастер ...»
GOLD_SOFT = (150, 122, 74)  # вторая обводка карточки
WARM = (58, 44, 30)         # тёплая подмешка в фон

STUDIO_NAME = "Лупалова"
CONTACT_LINE = "@lupalova.studio · +7 (905) 523-77-29"
TOP_LINE = "НАШИ РАБОТЫ"
CTA_LINE = "ЗАПИСЬ ОТКРЫТА"

# --------------------------------------------------------------------------
# Мастера и категории (импортируются ботом)
# --------------------------------------------------------------------------

MASTERS: dict[str, list[str]] = {
    "Маникюр и педикюр": ["Ольга", "Ирина", "Яна", "София"],
    "Стрижки и окрашивание": ["Галина", "Ксения", "Тахмина"],
    "Брови и ресницы": ["Вера"],
    "Стилист, визажист": ["Анна"],
}

ALL_MASTERS: list[str] = [n for group in MASTERS.values() for n in group]

CATEGORIES: list[str] = [
    "МАНИКЮР · ГЕЛЬ-ЛАК",
    "МАНИКЮР · ЦВЕТНОЙ ТОП",
    "ПЕДИКЮР · ГЕЛЬ-ЛАК",
    "БРОВИ · ЛАМИНИРОВАНИЕ",
    "БРОВИ · КОРРЕКЦИЯ · ОКРАШИВАНИЕ",
    "РЕСНИЦЫ · ЛАМИНИРОВАНИЕ",
    "СТРИЖКА · УКЛАДКА",
    "ОКРАШИВАНИЕ · ТОНИРОВАНИЕ",
]

# --------------------------------------------------------------------------
# Автоматический подбор названия работы
# --------------------------------------------------------------------------

TITLE_BANK: dict[str, list[str]] = {
    "маникюр": [
        "Молочный нюд",
        "Чёрный глянец",
        "Нежно-розовый глянец",
        "Классический красный",
        "Жемчужная втирка",
        "Серебристая кошка",
        "Светоотражающий гель-лак",
        "Френч на миндале",
    ],
    "педикюр": [
        "Аккуратные стопы",
        "Нюдовый педикюр",
        "Красный акцент",
    ],
    "брови": [
        "Ламинирование бровей",
        "Оформление и окрашивание",
        "Архитектура бровей",
    ],
    "ресницы": [
        "Ламинирование ресниц",
        "Эффект объёма",
    ],
    "волосы": [
        "Стрижка средней длины",
        "Окрашивание Airtouch",
        "Тотал блонд",
        "Мягкое тонирование",
    ],
    "общее": [
        "Работа мастера",
        "Аккуратный результат",
        "Мягкий образ",
    ],
}

# что было выдано в прошлый раз по каждой группе - чтобы не повторяться подряд
_last_title: dict[str, str] = {}


def category_group(category: str) -> str:
    """Определяет группу словаря названий по тексту категории."""
    c = (category or "").upper()
    if "ПЕДИКЮР" in c:
        return "педикюр"
    if "МАНИКЮР" in c or "НОГТ" in c:
        return "маникюр"
    if "БРОВ" in c:
        return "брови"
    if "РЕСНИЦ" in c:
        return "ресницы"
    if any(k in c for k in ("СТРИЖК", "ОКРАШИВАНИЕ", "ТОНИРОВАНИЕ", "УКЛАДК", "ВОЛОС", "БЛОНД")):
        return "волосы"
    return "общее"


def suggest_title(category: str) -> str:
    """Подбирает название работы по категории, не повторяя предыдущее подряд."""
    group = category_group(category)
    bank = TITLE_BANK.get(group) or TITLE_BANK["общее"]
    options = [t for t in bank if t != _last_title.get(group)] or list(bank)
    choice = random.choice(options)
    _last_title[group] = choice
    return choice


# --------------------------------------------------------------------------
# Шрифты
# --------------------------------------------------------------------------

FONT_DIR = Path(os.environ.get("FONT_DIR", Path(__file__).resolve().parent / "fonts"))

PRATA_FILE = "Prata-Regular.ttf"
LORA_FILE = "Lora-Italic[wght].ttf"

FONT_SOURCES = {
    PRATA_FILE: [
        "https://raw.githubusercontent.com/google/fonts/main/ofl/prata/Prata-Regular.ttf",
    ],
    LORA_FILE: [
        "https://raw.githubusercontent.com/google/fonts/main/ofl/lora/Lora-Italic%5Bwght%5D.ttf",
        "https://raw.githubusercontent.com/google/fonts/main/ofl/lora/Lora-Italic[wght].ttf",
    ],
}

# системные пути на случай, если сети нет, а пакет fonts-google-fonts стоит
SYSTEM_HINTS = {
    PRATA_FILE: [
        "/usr/share/fonts/truetype/google-fonts/Prata-Regular.ttf",
        "/usr/share/fonts/truetype/prata/Prata-Regular.ttf",
    ],
    LORA_FILE: [
        "/usr/share/fonts/truetype/google-fonts/Lora-Italic[wght].ttf",
        "/usr/share/fonts/truetype/lora/Lora-Italic[wght].ttf",
        "/usr/share/fonts/truetype/google-fonts/Lora-Italic.ttf",
    ],
}


def ensure_fonts(font_dir: Path | None = None) -> None:
    """Скачивает шрифты в font_dir, если их там ещё нет. Вызывать при старте."""
    d = Path(font_dir or FONT_DIR)
    d.mkdir(parents=True, exist_ok=True)
    for name, urls in FONT_SOURCES.items():
        target = d / name
        if target.exists() and target.stat().st_size > 10_000:
            continue
        for hint in SYSTEM_HINTS.get(name, []):
            p = Path(hint)
            if p.exists():
                target.write_bytes(p.read_bytes())
                log.info("Шрифт %s взят из системы: %s", name, hint)
                break
        if target.exists():
            continue
        last_err: Exception | None = None
        for url in urls:
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "lupalova-bot"})
                with urllib.request.urlopen(req, timeout=30) as r:
                    data = r.read()
                if len(data) < 10_000:
                    raise OSError(f"подозрительно маленький файл: {len(data)} байт")
                target.write_bytes(data)
                log.info("Шрифт %s скачан: %s", name, url)
                break
            except Exception as e:  # пробуем следующее зеркало
                last_err = e
                log.warning("Не удалось скачать %s с %s: %s", name, url, e)
        else:
            raise RuntimeError(f"Не удалось получить шрифт {name}: {last_err}")


_font_cache: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}


def _load(path: Path, px: int, italic_axis: int | None = None) -> ImageFont.FreeTypeFont:
    key = (str(path), px)
    f = _font_cache.get(key)
    if f is None:
        f = ImageFont.truetype(str(path), px)
        if italic_axis is not None:
            try:
                f.set_variation_by_axes([italic_axis])
            except Exception:
                try:
                    f.set_variation_by_name("Italic")
                except Exception:
                    pass
        _font_cache[key] = f
    return f


def prata(size_units: float, scale: int = SS) -> ImageFont.FreeTypeFont:
    """Prata, размер задаётся в дизайн-единицах (при ширине 1080)."""
    return _load(FONT_DIR / PRATA_FILE, max(1, round(size_units * scale)))


def lora_italic(size_units: float, scale: int = SS) -> ImageFont.FreeTypeFont:
    """Lora Italic (вес 400), размер в дизайн-единицах."""
    return _load(FONT_DIR / LORA_FILE, max(1, round(size_units * scale)), italic_axis=400)


# --------------------------------------------------------------------------
# Холст и низкоуровневые примитивы
# --------------------------------------------------------------------------


class Sheet:
    """Холст 3240x5760 с пересчётом дизайн-единиц в пиксели."""

    def __init__(self, base: Image.Image | None = None, scale: int = SS):
        self.s = scale
        self.img = base if base is not None else Image.new("RGB", (W * scale, H * scale), DARK)
        self.d = ImageDraw.Draw(self.img)

    def u(self, v: float) -> float:
        """Дизайн-единицы -> пиксели холста."""
        return v * self.s

    def line_w(self, v: float) -> int:
        return max(1, round(v * self.s))

    @property
    def cx(self) -> float:
        return self.img.width / 2

    def refresh(self) -> None:
        self.d = ImageDraw.Draw(self.img)

    # -- слой текста с мягким ореолом ------------------------------------
    #
    # Фото у мастеров бывают почти белые (свет, молочный нюд, светлый фон),
    # и одних градиентов не хватает: кремовый текст по светлому пропадает.
    # Поэтому весь текст и рамка рисуются в отдельный слой, под ним
    # выкладывается размытая тёмная копия его же альфы - получается
    # незаметная тень, которая держит контраст на любом кадре.

    def begin_text(self) -> None:
        self._text = Image.new("RGBA", self.img.size, (0, 0, 0, 0))
        self.d = ImageDraw.Draw(self._text)

    def end_text(self, strength: float = 0.62, radius: float = 9) -> None:
        alpha = self._text.getchannel("A")
        small = alpha.resize((W, H), Image.BILINEAR)
        small = small.filter(ImageFilter.GaussianBlur(radius=radius))
        k = 2.1 * max(0.0, min(1.0, strength))
        halo = small.point(lambda v: min(255, int(v * k)))
        halo = halo.resize(self.img.size, Image.BILINEAR)
        self.img.paste(Image.new("RGB", self.img.size, SHADE), (0, 0), halo)
        self.img.paste(self._text, (0, 0), self._text)
        self._text = None
        self.refresh()

    def finish(self) -> Image.Image:
        return self.img.resize((W, H), Image.LANCZOS)


def tracked_width(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    tracking_em: float = 0.0,
) -> float:
    """Ширина строки с ручным межбуквенным интервалом."""
    if not text:
        return 0.0
    sp = tracking_em * font.size
    total = sum(draw.textlength(ch, font=font) for ch in text)
    return total + sp * (len(text) - 1)


def draw_tracked(
    sh: Sheet,
    cx: float,
    cy: float,
    text: str,
    font: ImageFont.FreeTypeFont,
    fill: tuple[int, int, int],
    tracking_em: float = 0.0,
    align: str = "center",
) -> float:
    """
    Рисует строку посимвольно с трекингом.
    cy - вертикальный центр строки, cx - центр (align='center') или левый край ('left').
    Возвращает ширину строки в пикселях.
    """
    if not text:
        return 0.0
    sp = tracking_em * font.size
    widths = [sh.d.textlength(ch, font=font) for ch in text]
    total = sum(widths) + sp * (len(text) - 1)
    x = cx - total / 2 if align == "center" else cx
    for ch, w in zip(text, widths):
        sh.d.text((x, cy), ch, font=font, fill=fill, anchor="lm")
        x += w + sp
    return total


def draw_frame(sh: Sheet) -> None:
    """Тонкая золотая рамка с Г-образными уголками - обязательный элемент стиля."""
    m = sh.u(44)
    lw = sh.line_w(1.8)
    x0, y0 = m, m
    x1, y1 = sh.img.width - m, sh.img.height - m
    sh.d.rectangle([x0, y0, x1, y1], outline=GOLD, width=lw)

    leg = sh.u(32)
    th = sh.line_w(3)
    off = sh.u(10)
    for cx, cy, sx, sy in (
        (x0 + off, y0 + off, 1, 1),
        (x1 - off, y0 + off, -1, 1),
        (x0 + off, y1 - off, 1, -1),
        (x1 - off, y1 - off, -1, -1),
    ):
        sh.d.line([(cx, cy), (cx + sx * leg, cy)], fill=GOLD, width=th)
        sh.d.line([(cx, cy), (cx, cy + sy * leg)], fill=GOLD, width=th)


def draw_divider(
    sh: Sheet,
    cx: float,
    cy: float,
    line: float = 80,
    gap: float = 26,
    radius: float = 6,
    thickness: float = 1.2,
    fill: tuple[int, int, int] = GOLD,
) -> None:
    """Разделитель-ромб: две линии и повёрнутый на 45° квадрат между ними."""
    lw = sh.line_w(thickness)
    L, G, R = sh.u(line), sh.u(gap), sh.u(radius)
    sh.d.line([(cx - R - G - L, cy), (cx - R - G, cy)], fill=fill, width=lw)
    sh.d.line([(cx + R + G, cy), (cx + R + G + L, cy)], fill=fill, width=lw)
    sh.d.polygon(
        [(cx, cy - R), (cx + R, cy), (cx, cy + R), (cx - R, cy)],
        fill=fill,
    )


def draw_capsule(
    sh: Sheet,
    x_left: float,
    cy: float,
    text: str,
    size_units: float = 24,
    tracking_em: float = 0.26,
) -> float:
    """Скруглённая капсула с капс-текстом (метки ДО / ПОСЛЕ). Возвращает ширину."""
    font = prata(size_units)
    h = sh.u(56)
    pad = sh.u(30)
    tw = tracked_width(sh.d, text, font, tracking_em)
    w = tw + pad * 2
    box = [x_left, cy - h / 2, x_left + w, cy + h / 2]
    sh.d.rounded_rectangle(
        box, radius=h / 2, fill=SHADE, outline=GOLD, width=sh.line_w(1.5)
    )
    draw_tracked(sh, x_left + w / 2, cy, text, font, BRIGHTGOLD, tracking_em)
    return w


def gradient_overlay(
    img: Image.Image,
    edge: str,
    frac: float,
    a_start: int,
    a_end: int,
    gamma: float = 1.15,
    color: tuple[int, int, int] = SHADE,
) -> None:
    """
    Композитит тёмный слой через маску вертикального градиента.
    edge: 'top' или 'bottom'; frac - доля высоты кадра; альфа идёт a_start -> a_end.
    """
    w, h = img.size
    gh = max(2, int(round(h * frac)))
    strip = Image.new("L", (1, gh))
    px = strip.load()
    for i in range(gh):
        p = i / (gh - 1)
        a = a_start + (a_end - a_start) * (p ** gamma)
        px[0, i] = max(0, min(255, int(round(a))))
    mask = strip.resize((w, gh), Image.BILINEAR)
    layer = Image.new("RGB", (w, gh), color)
    y = 0 if edge == "top" else h - gh
    img.paste(layer, (0, y), mask)


def cover_crop(
    img: Image.Image,
    tw: int,
    th: int,
    fx: float = 0.5,
    fy: float = 0.45,
) -> Image.Image:
    """Масштабирует и кадрирует под tw x th по фокусной точке (fx, fy)."""
    scale = max(tw / img.width, th / img.height)
    nw = max(tw, int(math.ceil(img.width * scale)))
    nh = max(th, int(math.ceil(img.height * scale)))
    resized = img.resize((nw, nh), Image.LANCZOS)
    left = int(round(nw * fx - tw / 2))
    top = int(round(nh * fy - th / 2))
    left = max(0, min(left, nw - tw))
    top = max(0, min(top, nh - th))
    return resized.crop((left, top, left + tw, top + th))


def load_photo(src: str | bytes | os.PathLike | io.BytesIO) -> Image.Image:
    """
    Открывает фото. Формат определяется по содержимому, а не по имени файла
    (.jpg с айфона часто на самом деле HEIC). Учитывает EXIF-поворот.
    """
    if isinstance(src, (bytes, bytearray)):
        src = io.BytesIO(src)
    img = Image.open(src)
    img = ImageOps.exif_transpose(img)
    if img.mode != "RGB":
        img = img.convert("RGB")
    return img


# --------------------------------------------------------------------------
# Шапка и нижний блок (общие для всех шаблонов)
# --------------------------------------------------------------------------


def draw_header(sh: Sheet) -> None:
    cx = sh.cx
    draw_tracked(sh, cx, sh.u(128), TOP_LINE, prata(25), BRIGHTGOLD, 0.34)
    draw_tracked(sh, cx, sh.u(194), STUDIO_NAME, prata(72), CREAM, 0.0)
    draw_divider(sh, cx, sh.u(194 + 126), line=62, gap=22, radius=5)


def _fit_title(sh: Sheet, title: str, max_w: float) -> tuple[list[str], float]:
    """
    Подбирает кегль названия: с 64px вниз по 2px, пока строка не влезет
    в max_w. Если и на минимуме не влезло - переносим на две строки.
    """
    size = 64.0
    while size >= 36:
        if tracked_width(sh.d, title, prata(size)) <= max_w:
            return [title], size
        size -= 2

    size = 44.0
    words = title.split()
    if len(words) < 2:
        return [title], size
    best: tuple[list[str], float] | None = None
    for i in range(1, len(words)):
        a, b = " ".join(words[:i]), " ".join(words[i:])
        wa = tracked_width(sh.d, a, prata(size))
        wb = tracked_width(sh.d, b, prata(size))
        score = abs(wa - wb) + max(0.0, max(wa, wb) - max_w) * 10
        if best is None or score < best[1]:
            best = ([a, b], score)
    return (best[0] if best else [title]), size


def draw_footer(sh: Sheet, master: str, category: str, title: str) -> None:
    """Нижний блок строится снизу вверх от y = H - 232."""
    cx = sh.cx
    y = 1920 - 232  # 1688

    draw_tracked(sh, cx, sh.u(y), CONTACT_LINE, prata(26), CONTACT, 0.0)

    y -= 72
    draw_tracked(sh, cx, sh.u(y), CTA_LINE, prata(24), BRIGHTGOLD, 0.34)

    y -= 56
    draw_divider(sh, cx, sh.u(y))

    y -= 64
    draw_tracked(sh, cx, sh.u(y), f"Мастер {master}", lora_italic(34), MASTERTEXT, 0.0)

    y -= 52
    draw_tracked(sh, cx, sh.u(y), category.upper(), prata(23), BRIGHTGOLD, 0.30)

    lines, size = _fit_title(sh, title, sh.u(W - 230))
    for line in reversed(lines):
        y -= size * 1.55
        draw_tracked(sh, cx, sh.u(y), line, prata(size), CREAM, 0.0)


# --------------------------------------------------------------------------
# Шаблон 1 - вертикальное фото
# --------------------------------------------------------------------------


def template_vertical(
    photo: Image.Image,
    master: str,
    title: str,
    category: str,
    fx: float = 0.5,
    fy: float = 0.45,
) -> Image.Image:
    base = cover_crop(photo, CW, CH, fx, fy)
    sh = Sheet(base)
    gradient_overlay(sh.img, "top", 0.25, 205, 0)
    gradient_overlay(sh.img, "bottom", 0.42, 0, 238)
    sh.refresh()

    sh.begin_text()
    draw_header(sh)
    draw_footer(sh, master, category, title)
    draw_frame(sh)
    sh.end_text()
    return sh.finish()


# --------------------------------------------------------------------------
# Шаблон 2 - горизонтальное или квадратное фото
# --------------------------------------------------------------------------


def _blurred_background(photo: Image.Image) -> Image.Image:
    """
    Размытый фон. Считается в 1080x1920 (радиус 40 задан для этого масштаба)
    и потом увеличивается - размытая картинка от этого не страдает,
    зато рендер не упирается в blur по холсту 3240x5760.
    """
    bg = cover_crop(photo, W, H, 0.5, 0.5)
    bg = bg.filter(ImageFilter.GaussianBlur(radius=40))
    bg = ImageEnhance.Brightness(bg).enhance(0.34)
    bg = Image.blend(bg, Image.new("RGB", bg.size, WARM), 0.22)

    # радиальный виньет: края темнее в 2 раза
    mask = ImageOps.invert(Image.radial_gradient("L")).resize((W, H), Image.BILINEAR)
    dark = ImageEnhance.Brightness(bg).enhance(0.5)
    bg = Image.composite(bg, dark, mask)

    return bg.resize((CW, CH), Image.LANCZOS)


def template_card(
    photo: Image.Image,
    master: str,
    title: str,
    category: str,
    fx: float = 0.5,
    fy: float = 0.45,
) -> Image.Image:
    sh = Sheet(_blurred_background(photo))

    card_w = sh.u(W - 2 * 118)                       # 844 единицы
    card_h = card_w * photo.height / photo.width     # пропорции сохраняем, кроп не делаем
    card_w, card_h = int(round(card_w)), int(round(card_h))

    # свободная полоса между разделителем шапки и названием работы
    band_top = sh.u(360)
    band_bottom = sh.u(1262)

    cx = sh.cx
    cy = sh.u(H / 2 - 40)                            # по умолчанию - центр минус 40
    lo = band_top + card_h / 2
    hi = band_bottom - card_h / 2
    if lo <= hi:
        cy = max(lo, min(cy, hi))                    # квадрат опускаем/поднимаем, чтобы не наехать

    x0 = int(round(cx - card_w / 2))
    y0 = int(round(cy - card_h / 2))

    # мягкая тень (считаем в 1/SS масштабе, потом увеличиваем)
    sw, shh = W, H
    shadow = Image.new("L", (sw, shh), 0)
    sd = ImageDraw.Draw(shadow)
    sd.rectangle(
        [x0 / SS, y0 / SS + 8, (x0 + card_w) / SS, (y0 + card_h) / SS + 14],
        fill=150,
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=22)).resize((CW, CH), Image.BILINEAR)
    sh.img.paste(Image.new("RGB", (CW, CH), (0, 0, 0)), (0, 0), shadow)
    sh.refresh()

    # фото вписывается целиком, без обрезки
    card = photo.resize((card_w, card_h), Image.LANCZOS)
    sh.img.paste(card, (x0, y0))
    sh.refresh()

    # двойная золотая обводка
    sh.d.rectangle(
        [x0, y0, x0 + card_w, y0 + card_h], outline=GOLD, width=sh.line_w(2)
    )
    o = sh.u(9)
    sh.d.rectangle(
        [x0 - o, y0 - o, x0 + card_w + o, y0 + card_h + o],
        outline=GOLD_SOFT,
        width=sh.line_w(1),
    )

    sh.begin_text()
    draw_header(sh)
    draw_footer(sh, master, category, title)
    draw_frame(sh)
    sh.end_text()
    return sh.finish()


# --------------------------------------------------------------------------
# Шаблон 3 - до/после
# --------------------------------------------------------------------------


def template_before_after(
    before: Image.Image,
    after: Image.Image,
    master: str,
    title: str,
    category: str,
    fx: float = 0.5,
    fy: float = 0.45,
) -> Image.Image:
    half = CH // 2
    top = cover_crop(before, CW, half, fx, fy)
    bot = cover_crop(after, CW, CH - half, fx, fy)

    sh = Sheet(Image.new("RGB", (CW, CH), DARK))
    sh.img.paste(top, (0, 0))
    sh.img.paste(bot, (0, half))

    gradient_overlay(sh.img, "top", 0.17, 210, 0)
    # мягкая широкая подложка под нижний блок: сам по себе градиент на 25%
    # начинается ниже названия работы, и на светлом фото текст пропадает
    gradient_overlay(sh.img, "bottom", 0.44, 0, 165, gamma=1.35)
    gradient_overlay(sh.img, "bottom", 0.25, 0, 235)
    sh.refresh()

    # разделительная полоса ровно по центру
    lw = sh.line_w(3)
    sh.d.rectangle([0, half - lw / 2, CW, half + lw / 2], fill=GOLD)

    sh.begin_text()
    x_left = sh.u(108)
    draw_capsule(sh, x_left, half - sh.u(62), "ДО")
    draw_capsule(sh, x_left, half + sh.u(62), "ПОСЛЕ")

    draw_header(sh)
    draw_footer(sh, master, category, title)
    draw_frame(sh)
    sh.end_text()
    return sh.finish()


# --------------------------------------------------------------------------
# Публичный API
# --------------------------------------------------------------------------


def render_story(
    photo_src,
    master: str,
    title: str,
    category: str,
    fx: float = 0.5,
    fy: float = 0.45,
) -> Image.Image:
    """Одно фото. Шаблон выбирается по ориентации автоматически."""
    photo = load_photo(photo_src)
    if photo.height > photo.width:
        return template_vertical(photo, master, title, category, fx, fy)
    return template_card(photo, master, title, category, fx, fy)


def render_before_after(
    before_src,
    after_src,
    master: str,
    title: str,
    category: str,
    fx: float = 0.5,
    fy: float = 0.45,
) -> Image.Image:
    """Двухпанельная сторис до/после."""
    return template_before_after(
        load_photo(before_src), load_photo(after_src), master, title, category, fx, fy
    )


def to_jpeg_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=95, subsampling=0, optimize=True)
    return buf.getvalue()


def save_jpeg(img: Image.Image, path: str | os.PathLike) -> None:
    img.save(path, format="JPEG", quality=95, subsampling=0, optimize=True)


# --------------------------------------------------------------------------
# CLI для локальной проверки без телеграма
# --------------------------------------------------------------------------


def _cli(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    p = argparse.ArgumentParser(description="Рендер сторис «Лупалова»")
    p.add_argument("photo", help="путь к фото (или к фото ДО в режиме --after)")
    p.add_argument("--after", help="второе фото для режима до/после")
    p.add_argument("--master", default="Ирина")
    p.add_argument("--title", default=None, help="название работы; по умолчанию подбирается")
    p.add_argument("--category", default="МАНИКЮР · ГЕЛЬ-ЛАК")
    p.add_argument("--fx", type=float, default=0.5)
    p.add_argument("--fy", type=float, default=0.45)
    p.add_argument("-o", "--out", default="story.jpg")
    a = p.parse_args(argv)

    ensure_fonts()
    title = a.title or suggest_title(a.category)

    if a.after:
        img = render_before_after(a.photo, a.after, a.master, title, a.category, a.fx, a.fy)
    else:
        img = render_story(a.photo, a.master, title, a.category, a.fx, a.fy)

    save_jpeg(img, a.out)
    print(f"Готово: {a.out} ({img.width}x{img.height}), название: {title}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
