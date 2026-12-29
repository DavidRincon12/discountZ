"""Regla de mérito de las ofertas de canales (ADR 0023): un motivo por prueba y sus bordes.

Las reglas son de juguete: ninguna prueba depende de las listas de `config/topics.toml`, que
se miden aparte en `test_merit_labels.py`.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import MappingProxyType

import pytest

from discountz.domain.community import ChannelPost
from discountz.domain.merit import (
    MeritRules,
    brand_of,
    compile_brand,
    compile_phrase,
    is_unusable,
    rejection,
)
from discountz.domain.money import Currency, Money
from discountz.domain.topics import TopicMode
from discountz.domain.urls import SafeUrl

_LINK = SafeUrl.parse("https://t.me/canal/1", frozenset({"t.me"}))
_FLOOR = MappingProxyType({Currency.USD: 1500, Currency.COP: 60_000})
RULES = MeritRules(
    min_price=MappingProxyType(
        {
            "moda": _FLOOR,
            "tecnologia": MappingProxyType({Currency.USD: 1000, Currency.COP: 40_000}),
        }
    ),
    brands=(
        compile_brand(["Levi's", "Levis"]),
        compile_brand(["U.S. Polo", "US Polo"]),
        compile_brand(["New Balance"]),
        compile_brand(["Coach"]),
        compile_brand(["Dyson"]),
        compile_brand(["Champion"]),
        compile_brand(["PS5", "para PS5"]),
    ),
    unusable=(compile_phrase("S&S"), compile_phrase("gift card")),
    excluded=(compile_phrase("para niño"), compile_phrase("brasier")),
    min_score=30,
    brand_cards=2,
)


def _post(
    title: str,
    minor: int = 5000,
    currency: Currency = Currency.USD,
    *,
    local: bool = False,
    score: int | None = None,
) -> ChannelPost:
    return ChannelPost(
        channel="tg_clubgratis",
        post_id=1,
        published_at=datetime(2026, 12, 28, tzinfo=UTC),
        title=title,
        price=Money(minor, currency),
        coupon=None,
        store=None,
        hashtags=(),
        image_url=None,
        link=_LINK,
        local=local,
        score=score,
    )


def _reason(post: ChannelPost, topic: str = "moda", mode: TopicMode = "card") -> str | None:
    return rejection(post, topic, mode, RULES)


def test_known_brand_over_the_floor_passes() -> None:
    assert _reason(_post("Levi's 501 Original para hombre")) is None


@pytest.mark.parametrize("mode", ["interest", "off"])
def test_topic_outside_the_cards_is_rejected(mode: TopicMode) -> None:
    assert _reason(_post("Levi's 501 Original"), mode=mode) == "topic_off"


@pytest.mark.parametrize(
    ("minor", "currency", "topic", "expected"),
    [
        (1500, Currency.USD, "moda", None),
        (1499, Currency.USD, "moda", "cheap"),
        (60_000, Currency.COP, "moda", None),
        (59_999, Currency.COP, "moda", "cheap"),
        (1000, Currency.USD, "tecnologia", None),
        (999, Currency.USD, "tecnologia", "cheap"),
    ],
)
def test_price_floor_is_inclusive(
    minor: int, currency: Currency, topic: str, expected: str | None
) -> None:
    assert _reason(_post("Levi's 501", minor, currency), topic) == expected


@pytest.mark.parametrize("title", ["Tenis New Balance para niños 574", "Brasieres Levi's x3"])
def test_excluded_product_is_rejected_even_with_a_brand(title: str) -> None:
    assert _reason(_post(title)) == "excluded"


def test_without_a_known_brand_is_rejected() -> None:
    assert _reason(_post("Chaqueta de franela con capucha")) == "no_brand"


def test_local_store_needs_no_brand_but_keeps_the_floor() -> None:
    title = "Chaqueta de franela con capucha"
    assert _reason(_post(title, 60_000, Currency.COP, local=True)) is None
    assert _reason(_post(title, 59_999, Currency.COP, local=True)) == "cheap"
    assert _reason(_post("Chaqueta para niños", 90_000, Currency.COP, local=True)) == "excluded"


@pytest.mark.parametrize(("score", "expected"), [(None, None), (30, None), (29, "low_score")])
def test_votes_below_the_minimum_are_rejected(score: int | None, expected: str | None) -> None:
    assert _reason(_post("Levi's 501", score=score)) == expected


def test_low_score_is_the_last_reason() -> None:
    # Es el único que no se marca como visto (se mira otra vez): la basura no puede quedar ahí.
    assert _reason(_post("Chaqueta de franela", score=3)) == "no_brand"


@pytest.mark.parametrize(
    ("title", "name"),
    [
        ("Levi's 501 Original", "Levi's"),
        ("LEVIS 501 Original", "Levi's"),
        ("Reloj U.S. Polo Assn. para hombre", "U.S. Polo"),
        ("TENIS NEW_BALANCE MUJER 574", "New Balance"),
        ("Zapatillas New-Balance 408", "New Balance"),
        ("Silent Hill 2 (PS5)", "PS5"),
        # «con» y «with» también van antes de la marca: solo cortan «para», «for» y «compatible».
        ("Sudadera con capucha Champion para hombre", "Champion"),
        ("Tackle wet cleanups with this 2-gallon Dyson vacuum at $89", "Dyson"),
        ("Silent Hill 2, juego de horror para PS5", "PS5"),  # «para PS5» está en la lista
    ],
)
def test_brand_is_found(title: str, name: str) -> None:
    brand = brand_of(title, RULES)
    assert brand is not None
    assert brand[0] == compile_brand([name])[0]


@pytest.mark.parametrize(
    "title",
    [
        "Camiseta Coachella 2026",  # la marca pegada a otra palabra no cuenta
        "Coaches de vida: agenda 2027",  # ni en plural
        "Filtro de repuesto para Dyson V10",  # lo de después de «para» es el uso, no el producto
        "Batería de 4000 mAh compatible con Dyson V8",
        "Replacement filter for Dyson V10",
        "",
    ],
)
def test_brand_is_not_found(title: str) -> None:
    assert brand_of(title, RULES) is None


@pytest.mark.parametrize(
    "title",
    [
        "12-Pk Grape Jelly $12.60 w/ S&S + Free S&H",
        "$50 Starbucks Gift Card (Email Delivery) $42.50",
        "Pack de 2 GIFT CARDS",
    ],
)
def test_unusable_deals(title: str) -> None:
    assert is_unusable(title, RULES)


@pytest.mark.parametrize("title", ["Women's S-XL Fleece $20 + Free S&H", "Gift for him: card case"])
def test_similar_titles_are_not_unusable(title: str) -> None:
    assert not is_unusable(title, RULES)


def test_empty_rules_let_everything_pass() -> None:
    rules = MeritRules()
    post = _post("Set x3 para niños w/ S&S", 1, score=0)
    assert rejection(post, "otros", "card", rules) is None
    assert not is_unusable(post.title, rules)
    assert brand_of(post.title, rules) is None
