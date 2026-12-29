"""Las listas y los pisos de `[merit]` contra ofertas reales etiquetadas a mano (ADR 0023).

`ofertas-merito.jsonl`: 342 ofertas al azar entre las que llegaban al grupo en diciembre de 2026
(los cinco canales de Telegram, Slickdeals y 9to5Toys) y, al final, 7 buenas que una primera lista
bloqueaba. `sirve`: un interés de David, tecnología o una marca conocida a un precio que justifica
traerlo (el envío cuesta US$5 a 15), o algo de valor en una tienda de Colombia. No sirve: genérico,
barato, de niños, ropa íntima, fiestas, belleza o lo que no se puede comprar desde aquí. Las dudosas
quedaron fuera.

Quien cambie una lista ve aquí qué se pierde: el mensaje de la falla trae los títulos.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from discountz.config import load_interests, load_topics
from discountz.domain.community import assign_channel_topic
from discountz.domain.interests import match_interest
from discountz.domain.merit import is_unusable, rejection
from discountz.domain.money import Currency, Money
from tests.unit.test_topic_precision import _post

LABELED = Path(__file__).parents[1] / "fixtures" / "topics" / "ofertas-merito.jsonl"
MIN_JUNK_OUT = 0.90
MIN_GOOD_IN = 0.95


def test_merit_keeps_good_and_drops_junk() -> None:
    topics, seeds = load_topics(), load_interests().seeds
    good_out: list[str] = []
    junk_in: list[str] = []
    rows = [json.loads(line) for line in LABELED.read_text(encoding="utf-8").splitlines()]
    for row in rows:
        price = Money(row["precio"], Currency(row["moneda"]))
        post = replace(_post(row), price=price, local=row["local"])
        topic = assign_channel_topic(post, topics.channel_rules)
        kept = not is_unusable(post.title, topics.merit) and (
            match_interest(post.title, seeds) is not None
            or rejection(post, topic, topics.params[topic].mode, topics.merit) is None
        )
        if kept and not row["sirve"]:
            junk_in.append(post.title)
        elif row["sirve"] and not kept:
            good_out.append(post.title)
    good = sum(row["sirve"] for row in rows)
    junk = len(rows) - good
    assert len(good_out) <= (1 - MIN_GOOD_IN) * good, f"{len(good_out)}/{good}: {good_out}"
    assert len(junk_in) <= (1 - MIN_JUNK_OUT) * junk, f"{len(junk_in)}/{junk}: {junk_in}"


def test_a_phone_locked_to_a_carrier_is_unusable() -> None:
    """Un celular atado a un operador de EE. UU. no sirve en Colombia, ni como interés."""
    rules = load_topics().merit
    locked = "(Renewed) 256GB Apple iPhone Air Locked Smartphone (for AT&T, Light Gold) $535.25"
    assert is_unusable(locked, rules)
    assert not is_unusable("128GB Google Pixel 10 Unlocked Smartphone (Indigo) $549", rules)
