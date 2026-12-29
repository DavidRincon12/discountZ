# 0024. Traer de la base solo lo que pide trabajo y guardar solo lo que puede salir

- Fecha: 2026-12-29
- Estado: Aceptada (extiende la 0020; ajusta la 0008, la 0013 y la 0023 en lo que se guarda)
- Spec: `docs/superpowers/specs/2026-12-29-rastreo-ligero-design.md`

## Contexto

El rastreo va al 31 % de su ritmo para no pasar de los 5 GB al mes de Supabase (ADR 0022), así que ve
menos bajadas. Medido el 2026-12-29: la base devolvió 753.596 filas en el primer día del ciclo de
facturación y unas 437.000 eran productos del catálogo que el rastreo relee para enterarse de que no
cambiaron. eBay llegó a su tope de 150.000 publicaciones guardadas y pasó una semana sin aceptar una
nueva, aunque casi ninguna de las guardadas puede salir en tarjeta desde que exige un interés (ADR 0023).

## Decisión

- **Leer:** el rastreo manda a la base lo que leyó de la tienda (id y precio) y la base devuelve solo lo que
  pide trabajo: lo nuevo, lo que cambió de precio, lo que está por fijar su «antes», lo que se compara con su
  modelo y, una vez al día, lo que hay que marcar como visto. SQL filtra y la regla sigue en
  `domain/catalog.py::observe`; una prueba cruza las 144 combinaciones y exige que coincidan.
- **Guardar:** solo entra lo que algún día puede ir en tarjeta: coincide con un interés, o su tema va en
  tarjeta y la fuente no exige un interés. En las fuentes con tope, lo guardado que ya no puede salir se
  borra al volver a verlo; en las demás vence con la retención, porque un producto puede estar en dos
  categorías y una estar apagada.
- **Ciclo:** la salud de una fuente sale de una consulta, y el plan no pide lo que va a descartar.

## Alternativas consideradas

- Actualizar en SQL y devolver los cambios: un viaje menos · la regla del «antes» y del mínimo queda escrita
  dos veces · costo de revertir medio.
- Guardar el catálogo en la caché de Actions: cero lecturas · dos copias que se separan si una corrida muere
  · costo de revertir alto.
- Leer menos seguido: es lo de hoy · pierde ofertas · costo de revertir nulo.
- Plan Pro (US$25 al mes): sin límite práctico · rompe «costo $0» · costo de revertir nulo.
- Spike: ¿la consulta nueva cuesta lo mismo que la actual? · criterio ≤ 2 ms con 200 productos · medido 1,5 ms
  contra 1,8 ms, y 84 % menos filas (Postgres 16 local, 300.000 productos, plan propio y genérico) · sí.

## Consecuencias

El catálogo devuelve como mucho una fila por producto al día, sin importar cuántas veces se lea: el rastreo
puede ir al 100 % de su ritmo dentro del presupuesto. Escribe menos, así que los índices se hinchan menos. A
cambio, las lecturas a un mismo precio dejan de contarse después de la segunda, y un interés nuevo de
`/interes` empieza su histórico el día que se agrega (24 h para el «antes», 3 días para alertar).

## Cuándo revisar

- Se sostiene con (hoy): 5 GB al mes, ~720 ciclos al día y unas 270.000 filas al día esperadas en total.
- Revisar si: `egress_mb=` pasa de 100 con el ritmo al 100 %, o el catálogo devuelve más de 300.000 filas al
  día: subir `CATALOG_SEEN_STEP` a 3 días (la retención más corta es de 14).
- Revisar si: la estimación y la página de uso de Supabase difieren más de un 30 %. Con menos filas por
  consulta pesa más el costo fijo de cada una, y los 170 bytes por fila (ADR 0020) pueden quedar cortos.
