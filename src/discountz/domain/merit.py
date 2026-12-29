"""Regla de mérito de las ofertas de canales (ADR 0023): cuál vale una tarjeta y, si no, por qué.

Pura: los pisos y las listas llegan de `[merit]` en `config/topics.toml`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType

from discountz.domain.community import ChannelPost
from discountz.domain.interests import Words, contains_phrase, phrase_words
from discountz.domain.model import normalize_title
from discountz.domain.money import Currency
from discountz.domain.topics import TopicMode

Brand = tuple[Words, ...]  # los nombres de una marca, normalizados: (("levi", "s"), ("levis",))

# Lo que sigue a estas palabras es para qué sirve el producto, no su marca. «Con» y «with», que
# en los intereses también cortan, aquí no: «Sudadera con capucha Champion» es Champion.
_USE = frozenset({"para", "for", "compatible"})


@dataclass(frozen=True, slots=True)
class MeritRules:
    """Lo que falta no filtra: sin nada, pasa todo."""

    min_price: Mapping[str, Mapping[Currency, int]] = MappingProxyType({})  # por tema
    brands: tuple[Brand, ...] = ()
    unusable: tuple[Words, ...] = ()  # no se puede comprar desde Colombia: ni con un interés
    excluded: tuple[Words, ...] = ()  # niños, ropa íntima, fiestas y belleza
    min_score: int = 0  # votos de la comunidad, si la fuente los da
    brand_cards: int = 0  # tarjetas por marca y tema en 24 h


def compile_brand(names: Sequence[str]) -> Brand:
    return tuple(tuple(normalize_title(n).split()) for n in names)


def compile_phrase(text: str) -> Words:
    """`&` cuenta como palabra: sin eso, «S&S» coincidiría con «Women's S-XL»."""
    return phrase_words(text.replace("&", " and "))


def _has_any(title: str, phrases: Sequence[Words]) -> bool:
    words = compile_phrase(title)
    return any(contains_phrase(words, p) for p in phrases)


def is_unusable(title: str, rules: MeritRules) -> bool:
    """¿Exige una cuenta, un país o una suscripción que David no tiene?"""
    return _has_any(title, rules.unusable)


def brand_of(title: str, rules: MeritRules) -> Brand | None:
    """La primera marca de la lista que nombra el título antes de su uso: «Filtro para Dyson» no
    es Dyson, pero un nombre de la lista puede empezar en el uso («para PlayStation»: un juego).
    Se compara la palabra exacta, sin singular: «Vans» no es «van»."""
    words = tuple(normalize_title(title).split())
    use = next((i for i, w in enumerate(words) if i > 0 and w in _USE), len(words))
    return next(
        (b for b in rules.brands if any(contains_phrase(words, n, use + 1) for n in b)), None
    )


def rejection(post: ChannelPost, topic: str, mode: TopicMode, rules: MeritRules) -> str | None:
    """Por qué la oferta no vale una tarjeta si no coincide con un interés, o `None`.

    `low_score` va de último: es el único motivo que puede cambiar en la lectura siguiente.
    """
    if mode != "card":
        return "topic_off"
    if post.price.minor < rules.min_price.get(topic, {}).get(post.price.currency, 0):
        return "cheap"
    if _has_any(post.title, rules.excluded):
        return "excluded"
    if rules.brands and not post.local and brand_of(post.title, rules) is None:
        return "no_brand"
    if post.score is not None and post.score < rules.min_score:
        return "low_score"
    return None
