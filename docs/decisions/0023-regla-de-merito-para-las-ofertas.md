# 0023. Pasar las ofertas de canales por una regla de mérito con motivo

- Fecha: 2026-12-28
- Estado: Aceptada

## Contexto

David recibía ~260 ofertas al día y más de la mitad era basura: genéricas, muy baratas, repetidas o
que no se pueden comprar desde Colombia. Los filtros que había (perfil de temas, ADR 0013, y tope de
50 por fuente, ADR 0012) deciden por tema y por cantidad, no por calidad. Se revisaron 4.268 tarjetas
reales (1.807 del rastreo en 30 días y 2.461 de canales en 14).

## Decisión

Cada oferta de canal pasa por una lista corta de preguntas de sí o no (`domain/merit.py`), en orden y con
motivo: se puede comprar desde Colombia, su tema va en tarjeta, cuesta lo mínimo, no es de un grupo
excluido, es de una marca conocida (salvo que la venda una tienda de Colombia en pesos) y su marca no
llenó ya sus 3 tarjetas del día en ese tema. Un interés de David salta todo menos la primera. La lista de
marcas es una para todos los temas, tecnología incluida. Pisos, exclusiones y marcas están en `[merit]` de
`config/topics.toml`. Lo descartado queda visto y no va al resumen de la noche; el log `channel_filtered`
cuenta cada motivo.

En el rastreo: un «error de precio» exige estar por debajo del mínimo ya visto y 14 días de historia, la
misma rebaja no vuelve en 30 días, y eBay sale solo con un interés y desde US$50.

La regla solo sirve si una fuente no se calla sola, así que un canario agotado o retirado ya no la marca
rota: la tienda respondió bien. Solo la rompe un precio fuera de rango o una lectura fallida.

## Alternativas consideradas

- Pedir votos en Slickdeals (≥ 30): su feed los trae · no separan lo bueno de lo malo, y lo recién publicado
  tiene pocos (10 de 24 ofertas del feed real no llegaban, entre ellas una impresora 3D) · costo de revertir
  nulo.
- Solo subir precio y bajar el tope: una línea · no quita lo genérico de US$20 a 60, que es la mayoría ·
  costo de revertir nulo.
- Puntaje por marca, precio, cupón y votos: más matiz · nadie puede decir por qué salió o no una oferta y
  los pesos se ajustan a ciegas · costo de revertir medio.
- Un modelo de lenguaje que clasifique cada título: entiende mejor · cuesta dinero o una clave más y rompe
  «costo $0» · costo de revertir medio.

## Consecuencias

Se gana un grupo que se puede leer y un filtro que se ajusta sin tocar código. Al repetir 9 días de
publicaciones reales salen 55 tarjetas al día de los canales (antes ~176), y las reglas del rastreo dejan
27 de 59: unas 82, más lo que sumen Éxito y Homecenter, que llevaban semanas callados. Se sacrifica la
marca desconocida buena que no toca un interés, y la lista de marcas hay que ampliarla a mano.

## Cuándo revisar

- Se sostiene con (hoy): ~240 publicaciones de canales al día, 306 marcas en la lista y 349 ofertas
  etiquetadas a mano (`tests/unit/test_merit_labels.py`: 99 % de la basura fuera y 98 % de lo bueno dentro,
  medido sobre las mismas ofertas con que se ajustaron las listas).
- Revisar si: salen menos de 60 o más de 150 al día durante una semana, o David pide de vuelta ofertas que
  `no_brand` está quitando.
