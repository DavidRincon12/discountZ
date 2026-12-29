# Rastreo ligero: traer de la base solo lo que pide trabajo

- Fecha: 2026-12-29
- Origen: David pidió «toda mejora posible en cuanto a optimizar y reducir las promociones basura». Es el PR 2 del spec [Menos basura](2026-12-28-menos-basura-design.md) (§7), con lo que se midió después.
- Estado: aprobado con ese pedido. No cambia qué ofertas quiere David; solo cuánto cuesta encontrarlas.

## 1. Para qué

El rastreo va al 31 % de su ritmo porque la base solo puede enviar 5 GB al mes (ADR 0020 a 0022). Ir más despacio es ver menos bajadas de precio. Medido en producción el 2026-12-29:

| Qué | Cuánto |
|---|---|
| Filas que devolvió la base el primer día del ciclo de facturación | 753.596 |
| De ellas, productos del catálogo releídos | ~437.000 al día, con el ritmo al 30 % |
| Filas del ciclo de 2 minutos | ~285.000 al día, en ~75.000 consultas (~104 por ciclo) |
| Consultas por ciclo para cerrar fuentes | 41 (5,1 fuentes; 3 de ellas sin nada que hacer) |
| Publicaciones de eBay guardadas | ~148.000, con tope de 150.000; la semana del 14-dic no entró ninguna nueva |

Y dos fallas que salieron al medir:

- **Slickdeals solo se lee de 3 a 7 a. m.** Sus 40 búsquedas salen del mismo RSS, pero cada una se reprograma con su propia hora: casi siempre hay una vencida, el RSS se baja en cada ciclo y las 60 peticiones del día se van en 4 horas.
- **Canario fantasma.** Alkosto, eBay, Newegg, Homecenter y Mercado Libre no tienen canario configurado. Como nunca queda anotado que se revisó, el ciclo les abre y les cierra una corrida vacía cada 2 minutos. Esa corrida, además, guarda el breaker que leyó al empezar y puede borrar un bloqueo que el rastreo acaba de anotar.

## 2. Metas y lo que no

- El catálogo que devuelve la base deja de depender de cuántas veces se lee: un producto sin cambios vuelve como mucho una vez al día. Con eso el rastreo puede ir al 100 % de su ritmo dentro del presupuesto.
- eBay vuelve a aceptar publicaciones nuevas.
- Slickdeals se lee parejo todo el día.
- Mismas alertas: la regla del «antes», del mínimo y de la mediana no cambia.
- Sin migración.
- Fuera: subir las 75 publicaciones por categoría de eBay a 200 (misma cuota). Con el tope de 3 por interés al día, eBay le quitaría cupo a las tiendas de Colombia.

## 3. Enfoques

1. **Filtrar en SQL y decidir en el dominio (elegido).** La consulta recibe la página (id y precio) y devuelve solo las filas en las que `observe` puede hacer algo. La regla sigue en `domain/catalog.py`.
2. Actualizar en SQL y devolver los cambios (lo que decía el spec anterior). Un viaje menos, pero la regla del «antes» y del mínimo quedaría escrita dos veces.
3. Guardar el catálogo en la caché de Actions entre corridas. Cero lecturas, pero dos copias que se separan si una corrida muere.
4. Leer menos seguido: es lo de hoy, y pierde ofertas.

Prueba del enfoque 1 en Postgres local con 300.000 productos: 84 % menos filas; 200 productos en 1,5 ms contra 1,8 ms de la consulta actual, por el índice único y con los dos tipos de plan.

## 4. Diseño

### 4.1 Página del catálogo
`db.load_catalog_page(conn, source, seen, now)` recibe `(id, precio)` y devuelve un diccionario: estado guardado de lo que pide trabajo, `None` para lo nuevo, y nada para lo guardado y quieto. Una fila guardada pide trabajo si:

- cambió de precio;
- lleva menos de `MIN_READS` lecturas a ese precio;
- ya cumplió `STABLE_FOR` y su «antes» todavía no es ese precio;
- tiene modelo (`model_key`): su mediana cambia aunque su precio no;
- no se ha marcado como vista en `CATALOG_SEEN_STEP` (un día): renueva `last_seen_at`, el tema y la fecha del mínimo.

Lo quieto ni se trae ni se escribe. Las lecturas al mismo precio dejan de contarse después de la segunda; nada más las usa.

### 4.2 Guardar solo lo que puede salir
Una publicación se guarda si algún día puede ir en tarjeta: coincide con un interés, o su tema está en `card` y la fuente no exige interés (`[ebay] interest_only`). Es la regla de `carded` sin el precio mínimo de eBay, que sí se guarda: hace falta para la mediana. Las que no pueden salir siguen contando como pares del mismo modelo si vienen en la página.

En las fuentes con tope (eBay, Mercado Libre) lo ya guardado que no puede salir se borra al volver a verlo. En las demás vence con la retención: un producto que Homecenter muestra en dos categorías, una apagada, conserva su histórico.

Costo: un interés nuevo de `/interes` empieza su histórico el día que se agrega (24 h para el «antes» y 3 días para alertar; en eBay la mediana sale desde la primera página).

### 4.3 Salud en una consulta
`db.source_health` trae en una fila lo que decide la salud: salud actual, último aviso, canario, búsquedas vacías y las sumas de 24 y 6 horas (`HealthWindow`). `classify_health` recibe esas sumas en lugar de 24 filas. Los umbrales no cambian.

### 4.4 Plan del ciclo
`load_plan_input` recibe qué tiendas tienen canario. Una sin canario solo entra al plan mientras se recupera (`trips` > 0, o su salud no es `healthy`), que es cuando esa corrida sirve: cierra el breaker, lo limpia a las 24 h y actualiza la salud. Los seguimientos, búsquedas, confirmaciones y productos calientes de una fuente con el breaker abierto no se piden a la base: el plan ya los descartaba.

La corrida vacía tenía un efecto que alguien podía necesitar: ponía en cero, cada 2 minutos, las fallas que el rastreo iba anotando. Sin ella, tres páginas ilegibles sueltas en una hora abrirían el breaker de Alkosto o eBay. Por eso una página que se lee bien corta toda racha que el breaker traiga anotada, sea de páginas ilegibles o de cortes de red, de esta corrida o de la anterior.

### 4.5 Slickdeals
La tarea `feed` lee de una vez todas las búsquedas activas de la fuente, vencidas o no, y las reprograma juntas a la misma hora. Quedan ~48 lecturas al día.

Los feeds tienen una sola petición por corrida, y un 5xx salía como «sin presupuesto» en lugar de falla: no contaba para el breaker ni se reprogramaba, así que el feed caído se pedía en cada ciclo sin que nadie lo supiera. En `infra/http` la falla que ya no alcanza a reintentarse pasa a ser de la fuente; vale también para los canales que leen un feed (Slickdeals Amazon, 9to5Toys, DealNews).

### 4.6 Cursores de canales
`due_channels` lee la hora de la última lectura de todos los canales en una consulta, no una por canal.

## 5. Bordes

- Producto repetido en la página con dos precios: vuelve si cualquiera de los dos pide trabajo, y manda el último, como hoy.
- Página donde nada pide trabajo: cuenta como leída, sin escribir.
- Confirmación fallida: el estado guardado no se mueve, así que el precio sigue distinto y la próxima lectura lo vuelve a traer.
- Tope lleno: solo se actualiza lo guardado, como hoy.
- Título vacío en eBay: no coincide con ningún interés; no se guarda.
- Fuente con una sola búsqueda de feed, o ninguna activa: igual que hoy.

## 6. Pruebas

TDD con Postgres real. La principal cruza las 144 combinaciones de precio, «antes», lecturas, antigüedad, última vista y modelo, y exige que la consulta omita una fila si y solo si `observe` no cambiaría nada que se use. El resto: página quieta no se escribe; eBay no guarda lo que no toca un interés y libera el tope; salud idéntica con las sumas; Alkosto no abre corrida con el breaker limpio y sí mientras se recupera; Slickdeals deja las 40 búsquedas a la misma hora.

## 7. Despliegue

Al fusionar no hay que correr nada. El mantenimiento de cada noche recalcula el ritmo: con el tráfico nuevo debe llegar al 100 % en uno o dos días. A la semana se compara `egress_mb=` con la página de uso de Supabase: al haber menos filas por consulta, los 170 bytes por fila del estimador pueden quedar cortos (ADR 0020). Se revierte con un revert; el catálogo de eBay que se haya borrado se vuelve a llenar en una vuelta.
