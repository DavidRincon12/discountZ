"""Tarjeta PNG de las alertas del catálogo (spec del rastreo §5.2)."""

from __future__ import annotations

import io
from dataclasses import replace
from pathlib import Path

from PIL import Image, ImageDraw

from discountz.app.render import SOURCE_NAMES
from discountz.domain.model import AlertKind
from discountz.domain.money import Currency, Money
from discountz.infra.card import (
    DEFAULT_COLOR,
    MAX_PHOTO_BYTES,
    STORE_COLORS,
    CardData,
    render_card,
    validate_photo,
)
from discountz.sources.registry import load_all

GOLDEN = Path(__file__).parent.parent / "golden"
C01 = CardData(
    store_name="Panamericana",
    store_color=STORE_COLORS["panamericana"],
    topic_title="Tecnología",
    price=Money(19_900, Currency.COP),
    usual=Money(99_900, Currency.COP),
    drop_bp=8008,
    min_days=90,
    kind=AlertKind.CATALOG_DROP,
)


def photo(size: tuple[int, int] = (400, 600), fmt: str = "JPEG") -> bytes:
    img = Image.new("RGB", size, (30, 120, 220))
    ImageDraw.Draw(img).ellipse((40, 40, size[0] - 40, size[1] - 40), fill=(250, 200, 30))
    buf = io.BytesIO()
    img.save(buf, fmt)
    return buf.getvalue()


def png(data: bytes) -> Image.Image:
    img = Image.open(io.BytesIO(data))
    img.load()
    return img


def average_hash(img: Image.Image) -> int:
    small = img.convert("L").resize((8, 8), Image.Resampling.LANCZOS)
    pixels: list[int] = list(small.getdata())
    mean = sum(pixels) / len(pixels)
    return sum(1 << i for i, p in enumerate(pixels) if p >= mean)


def distance(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def region_has_color(
    img: Image.Image, box: tuple[int, int, int, int], rgb: tuple[int, int, int]
) -> bool:
    crop = img.convert("RGB").crop(box)
    pixels: list[tuple[int, int, int]] = list(crop.getdata())
    return any(all(abs(c - t) <= 30 for c, t in zip(px, rgb, strict=True)) for px in pixels)


def test_card_is_1080_png() -> None:
    data = render_card(C01, validate_photo(photo()))
    assert data.startswith(b"\x89PNG")
    assert png(data).size == (1080, 1080)


def test_card_without_photo_draws_store_box() -> None:
    with_photo = png(render_card(C01, validate_photo(photo())))
    without = png(render_card(C01, None))
    box = (300, 200, 700, 660)
    assert region_has_color(with_photo, box, (30, 120, 220))
    assert not region_has_color(without, box, (30, 120, 220))
    assert region_has_color(without, box, (226, 232, 240))  # recuadro gris con el nombre


def test_card_small_photo_fills_the_box() -> None:
    # Las miniaturas de Slickdeals (300 px), DealNews (250 px) y algunos canales (500 px)
    # quedaban diminutas en el centro: se amplían hasta llenar el recuadro de 920 × 560.
    img = png(render_card(C01, validate_photo(photo((250, 250)))))
    assert region_has_color(img, (265, 420, 275, 440), (30, 120, 220))
    assert region_has_color(img, (805, 420, 815, 440), (30, 120, 220))


def test_card_without_photo_on_corrupt_bytes() -> None:
    assert validate_photo(b"\xff\xd8\xff\xe0 no es una imagen") is None
    assert validate_photo(b"GIF89a" + photo()[6:]) is None


def test_card_without_photo_on_huge_file() -> None:
    assert validate_photo(photo() + b"\0" * MAX_PHOTO_BYTES) is None


def test_validate_photo_accepts_png_and_webp() -> None:
    assert validate_photo(photo(fmt="PNG")) is not None
    assert validate_photo(photo(fmt="WEBP")) is not None


def test_card_shows_casillero_line_only_when_marked() -> None:
    usd = replace(C01, price=Money(1_999, Currency.USD), usual=Money(9_999, Currency.USD))
    line = (60, 1000, 700, 1050)  # bajo «Mínimo en N días»
    cop_img = png(render_card(C01, None)).crop(line)
    plain = png(render_card(usd, None)).crop(line)
    marked = png(render_card(replace(usd, casillero=True), None)).crop(line)
    assert distance(average_hash(cop_img), average_hash(plain)) == 0
    assert distance(average_hash(plain), average_hash(marked)) > 0


def test_card_data_casillero_comes_from_the_card() -> None:
    from discountz.app.deliver import card_data

    usd = {
        "store": "ebay_us",
        "topic": "tecnologia",
        "price_minor": 1_999,
        "currency": "USD",
        "kind": "catalog_drop",
    }
    assert card_data(usd).casillero is True  # sin la clave (tarjetas del rastreo): USD = casillero
    assert card_data(usd | {"casillero": False}).casillero is False
    assert card_data(usd | {"currency": "COP"}).casillero is False


def test_card_price_error_banner() -> None:
    err = replace(C01, kind=AlertKind.PRICE_ERROR)
    img = png(render_card(err, None))
    assert region_has_color(img, (60, 940, 1020, 1000), (239, 68, 68))
    assert not region_has_color(png(render_card(C01, None)), (60, 940, 1020, 1000), (239, 68, 68))


def test_card_matches_golden() -> None:
    golden = Image.open(GOLDEN / "card-c01.png")
    img = png(render_card(C01, None))
    assert distance(average_hash(img), average_hash(golden)) <= 5


# ───────────── Variante `community` de los canales de Telegram (spec de canales §5)

COMMUNITY = replace(
    C01,
    store_name="Clubgratis",
    store_color=STORE_COLORS["tg_clubgratis"],
    price=Money(499, Currency.USD),
    usual=None,
    drop_bp=None,
    min_days=None,
    kind=AlertKind.COMMUNITY_DEAL,
    badge="Clubgratis · sin verificar",
    coupon="T6YLVQZS",
)


def test_community_card_has_no_discount_badge() -> None:
    img = png(render_card(COMMUNITY, None))
    assert img.size == (1080, 1080)
    assert not region_has_color(img, (830, 150, 1020, 340), (250, 204, 21))  # sin «-N %»
    assert region_has_color(img, (40, 940, 1040, 1010), _hex(STORE_COLORS["tg_clubgratis"]))


def test_unverified_feeds_have_their_own_color() -> None:
    codes = {"dealnews", "slickdeals_amazon", "ninetofivetoys", "woot"}
    feeds = [STORE_COLORS[code] for code in codes]
    others = [c for code, c in STORE_COLORS.items() if code not in codes]
    assert len(set(feeds)) == 4
    assert not set(feeds) & {*others, DEFAULT_COLOR}


def _hex(color: str) -> tuple[int, int, int]:
    raw = color.lstrip("#")
    return (int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16))


def test_community_card_renders_without_usual() -> None:
    from datetime import UTC, datetime

    from discountz.app.deliver import card_png
    from discountz.app.render import channel_card
    from discountz.domain.community import ChannelPost
    from discountz.domain.urls import SafeUrl

    post = ChannelPost(
        channel="tg_cajitatech",
        post_id=88168,
        published_at=datetime(2026, 10, 17, tzinfo=UTC),
        title="TV OLED",
        price=Money(4_499_910, Currency.COP),
        coupon=None,
        store=None,
        hashtags=(),
        image_url=None,
        link=SafeUrl.parse("https://t.me/cajitatech/88168", frozenset({"t.me"})),
    )
    card = channel_card(post, "tecnologia")
    assert png(card_png(card, None)).size == (1080, 1080)
    assert png(card_png(card, validate_photo(photo()))).size == (1080, 1080)


MODEL_LOW = replace(
    C01,
    store_name="eBay",
    store_color=STORE_COLORS["ebay_us"],
    price=Money(8_000, Currency.USD),
    usual=Money(10_000, Currency.USD),
    drop_bp=2000,
    min_days=0,
    kind=AlertKind.MODEL_LOW,
    reference_label="Mediana de 5 publicaciones del mismo modelo",
    note="vendedor 99,6 % (12.345) · incluye envío a Miami US$7,58",
)


def test_model_low_card_draws_label_and_note() -> None:
    img = png(render_card(MODEL_LOW, photo()))
    assert img.size == (1080, 1080)
    plain = replace(MODEL_LOW, reference_label="Antes", note=None)
    lines = (60, 880, 1020, 1000)  # referencia y línea de nota
    a, b = png(render_card(plain, None)), png(render_card(MODEL_LOW, None))
    assert distance(average_hash(a.crop(lines)), average_hash(b.crop(lines))) > 0


def test_ebay_has_its_own_color() -> None:
    assert STORE_COLORS["ebay_us"] == "#0064D2"


def test_every_source_with_cards_has_a_name_and_a_color() -> None:
    """Alkosto, Homecenter, Falabella y Mercado Libre salían en minúsculas y en gris."""
    codes = set(load_all())
    assert codes - set(SOURCE_NAMES) == set()
    assert codes - set(STORE_COLORS) == {"slickdeals"}  # sus leads salen con la tienda


def test_new_vtex_stores_have_their_own_colors() -> None:
    assert STORE_COLORS["jumbo"] == "#00A650"
    assert STORE_COLORS["pepeganga"] == "#F97316"


def test_png_with_a_broken_checksum_is_not_a_photo() -> None:
    """Pillow lanza `SyntaxError`, no `OSError`: antes tumbaba el ciclo entero."""
    buf = io.BytesIO()
    Image.new("RGB", (30, 30)).save(buf, "PNG")
    raw = bytearray(buf.getvalue())
    raw[raw.index(b"IDAT") + 6] ^= 0xFF
    assert validate_photo(bytes(raw)) is None
