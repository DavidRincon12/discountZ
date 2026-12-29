# Menos basura, fuentes revividas y consultas más baratas — diseño

- Fecha: 2026-12-28
- Pedido de David: «revises todo lo realizado y hagas toda mejora posible en cuanto a optimizar y
  reducir las promociones basura».
- Alcance: PR 1 (secciones 3 a 6, sin migración) y PR 2 (sección 7, migración `0022`).

## 1. Qué se midió (producción, 30 días)

| Qué llega al grupo | Cantidad | Problema |
|---|---|---|
| Tarjetas de canales | 5.879 (~176/día en las últimas 2 semanas) | 58 % con señal de basura: genéricas, baratas, repetidas, títulos rotos |
| Tarjetas del rastreo | 1.805 (~59/día) | 1.006 son de eBay y solo 97 tocan un interés; ≥ 30 «errores de precio» falsos |
| Segunda línea de los errores de precio | 164 | repite la tarjeta: los Temas del grupo están apagados desde el 2026-10-19 |
| «Siguiendo p…» | 126 | 125 son de seguimientos automáticos que David no pidió |
| Avisos de salud | 109 | 92 son Amazon y Éxito pasando de degradada a bloqueada y a rota |
| «Falta su tema, usa /temas» | 30 | David decidió no usar Temas |

Y tres fuentes calladas por fallas nuestras, no por bloqueos:

- **DescuentosTech** (desde el 2026-11-13): la página que sigue a su cursor trae precios
  «COP$119.997», el parser solo conoce «USD$», lanza `format` y el cursor no avanza nunca.
- **Éxito** (desde el 2026-12-16): el producto canario se agotó; «sin precio» se lee como «precio
  fuera de rango», la prueba del breaker falla siempre y el rastreo no vuelve.
- **Homecenter** (desde el 2026-12-08): el cursor quedó en la página 207 de una categoría de 37;
  pasada la última, la web redirige a la categoría madre y se lee como página ilegible.

## 2. Metas

- De ~260 a ~105 mensajes con ofertas al día («Equilibrado», lo que eligió David), sin perder
  intereses, marcas conocidas (también en tecnología) ni bajadas de tiendas de Colombia. La repetición
  final da 55 de canales y 27 del rastreo, más lo que sumen las fuentes revividas.
- Que una fuente no pueda quedar muda por un producto agotado, una página ilegible o un cursor viejo.
- Cero avisos que no piden nada de David.
- Bajar ≥ 80 % las filas que devuelve la BD, para que el rastreo vuelva a su ritmo completo
  (hoy va al 31 %).

**No son metas:** fuentes nuevas, sortear CAPTCHA, código de afiliado, apagar Slickdeals o eBay,
volver a los Temas del grupo.

**Sería un fracaso** que se perdiera una oferta de un interés, o que una regla no se pudiera
aflojar sin tocar código: listas y pisos viven en `config/`.

## 3. Enfoques para el filtro

1. **Solo umbrales** (subir precio y tope): una línea de config, pero lo genérico de US$20-60 es la
   mayor parte de la basura y los errores de precio falsos no dependen del precio.
2. **Puntaje** (marca + precio + cupón + votos ≥ N): flexible, pero nadie puede decir por qué salió o
   no una oferta, y los pesos se ajustan a ciegas.
3. **Regla de mérito con motivo** (elegida): una lista corta de preguntas de sí o no, en orden, y cada
   descarte lleva su motivo al log. Se entiende, se prueba con ofertas reales y se ajusta en TOML.
   Se pierde matiz: una marca desconocida buena no pasa si no es un interés.

## 4. Fuentes revividas

- **Canario** (`app/collect.py`): agotado o retirado ⇒ `stale`: la tienda respondió bien, la prueba
  pasa y queda en el log. Solo un precio fuera de rango o una lectura fallida es `out_of_range`. Se
  cambian los canarios de Éxito y Pepe Ganga por productos con existencias.
- **Rastreo** (`app/crawl.py`): tres páginas ilegibles seguidas pasan a la **partición siguiente**, no
  a la página siguiente. Homecenter: una redirección en la página > 1 es el fin de la categoría.
- **Cursor viejo de un canal** (`app/channels.py`): si la última lectura buena tiene más de `MAX_AGE`
  (6 h), se lee la última página sin `after`; lo intermedio ya no se enviaría.
- **DescuentosTech**: `USD$` o `COP$`; `COP$0` (juegos gratis) no es una oferta con precio. DescuentosHome
  también publica en pesos: se lee igual, para que una página solo en pesos no lo deje callado.
- **Condiciones**: «Pagando con Daviplata», «dos unidades», «usado como nuevo» o «requiere suscripción»
  salen en su propia línea («⚠️ …»): sin eso, la tarjeta promete un precio que no es.
- **Títulos** de Clubgratis y DescuentosHome: no son título «Cupón: X», «(Son) dos unidades»,
  «Preventa», «Y seguir a la tienda», «Requiere suscripción…», «Precio aplica…», un precio suelto ni
  «¿Viste una oferta?». En DescuentosHome el título puede ir en el párrafo del precio. El anuncio de
  Prime no es una oferta. `2,422,260` (dos comas de miles) son pesos.

## 5. Filtro

### 5.1 Ofertas de canales: `domain/merit.py` (puro)

En orden; el primero que aplica es el motivo:

| Motivo | Regla | ¿También con interés? |
|---|---|---|
| `unusable` | No se puede comprar desde Colombia: «S&S», «Select Accounts/Locations», tarjeta regalo, planta viva | Sí |
| `topic_off` | El tema no va en tarjeta (perfil, ADR 0013) | No |
| `cheap` | Menos de US$10 o $40.000 en tecnología y libros; US$15 o $60.000 en lo demás | No |
| `excluded` | Niños y bebés, ropa íntima, Navidad y fiestas, licencias de reventa | No |
| `no_brand` | Sin una marca de la lista antes de su uso («Filtro para Dyson» no es Dyson), salvo que la venda una tienda de Colombia en pesos | No |
| `brand_cap` | Ya salieron 3 de esa marca y tema en 24 h | No |

La lista de marcas es una sola para todos los temas: repartida por tema, una consola que cae en «otros»
o unos tenis en «deportes» se perdían por el tema y no por la marca. La tecnología también la exige: de
94 títulos de tecnología sin marca en 14 días, casi todos eran cargadores, cámaras, proyectores y barras de
sonido genéricos.

Lo descartado queda visto (`baseline`) y no va al resumen de la noche. El log
`channel_filtered source= code=<motivo> count=` dice cuánto quita cada regla.

**Repetidas:** además de la ventana de 24 h (± 10 %), una publicación con el mismo título (Jaccard ≥
0,5) en los últimos 7 días es duplicada si cuesta entre 97 % y 110 % de aquella. La consulta trae solo las
filas de esa franja de precio, no la ventana entera (egress).

**9to5Toys:** se saltan los resúmenes («24 Days of Deals – Day 16», «Electrified Weekly – …») y el precio
atado a otra compra («$25 w/ Fold 8 purchase»).

**Los votos de Slickdeals no filtran** (se descartó al implementar): una oferta recién publicada tiene
pocos, y en el feed real las buenas (una impresora 3D con 21, unos adidas con 22) y las malas tienen los
mismos. Un tope de 2 por marca dejaba fuera consolas y fuentes de poder; con 3 salen 5 más al día.

### 5.2 Rastreo: `domain/catalog.py`

- `PRICE_ERROR` exige además precio por debajo del mínimo estable y ≥ 14 días de historia; si no, sale
  como bajada normal cuando es mínimo, y no sale cuando no lo es.
- La misma publicación no se repite en 30 días (antes 72 h) si no baja ≥ 3 % más.
- eBay en tarjeta solo con un interés y desde US$50 (`[ebay] interest_only`, `min_card_usd`).

### 5.3 Intereses y vocabulario

Se agregan exclusiones medidas en las tarjetas reales (soporte de tableta, bicicleta de spinning,
«Mickey Mouse», casco de bicicleta, rompecabezas «jigsaw»…) y palabras de temas que hoy caen en «otros».
Si dos intereses empatan en largo gana el que el título nombra primero: en «Audífonos Bluetooth … soporte
de celular» lo que se vende son los audífonos.

## 6. Avisos

- Un seguimiento automático no responde «Siguiendo p…» ni «No encontré el producto».
- La salud avisa solo al pasar de sana a no sana y al revés; el detalle sigue en el resumen diario.
- `[telegram] forum_topics = false`: sin id de tema, sin aviso de temas que faltan y sin la segunda
  línea del error de precio; `/temas` responde que están apagados, en vez de crear temas que nadie usa.

Con la regla nueva, los 109 avisos de salud de esos 30 días habrían sido 18.

## 7. Rendimiento (PR 2, migración 0022)

- El 95 % de las lecturas del catálogo no cambia nada: una sola sentencia SQL recibe la página, actualiza
  lo que toca y devuelve solo lo nuevo o lo que cambió de precio. Hoy vuelven todas las filas.
- Índice parcial de `run` para `status = 'running'` (hoy, recorrido completo cada 2 min).
- `load_hour_stats` sumado en SQL (hoy 24 filas por fuente en cada ciclo).
- Conteo de publicaciones por fuente sin recorrer la tabla.

## 8. Errores y casos borde

- Título sin letras, precio 0, moneda distinta: el parser devuelve `None`, como hoy.
- Marca con apóstrofo o puntos («Levi's», «U.S. Polo»): se compara con el título normalizado.
- Un interés con el tope del día lleno usa el tope de la fuente solo si pasa la regla de mérito.
- Canario con dos productos: basta uno en rango; todos agotados ⇒ `stale`; uno fuera de rango ⇒ rota.
- Todas las particiones ilegibles: el breaker se abre igual por los errores de lectura seguidos.

## 9. Pruebas

TDD. Unitarias de `merit` por motivo y borde; parsers con publicaciones reales; ≥ 90 % de la basura
fuera y ≥ 95 % de lo bueno dentro sobre un conjunto real etiquetado a mano; integración con Postgres para
cursor viejo, repetidas de 7 días, tope por marca, canario agotado, partición atascada y avisos.

## 10. Despliegue y reversa

PR 1 no trae migración: al fusionar, el ciclo siguiente ya lo usa; se revierte con un revert. Después se
mira en producción: tarjetas por día, `channel_filtered`, y que Éxito, Homecenter y DescuentosTech
publiquen. El PR 2 pide correr `migrate`; su migración solo crea índices y una columna.

## 11. Decisiones tomadas por mí (David puede cambiarlas)

- «Equilibrado» era mi supuesto y David lo eligió el 2026-12-28; «Estricto» y «Suave» son solo valores de
  `config/topics.toml`.
- La lista de marcas sale de las 4.268 tarjetas revisadas; se amplía con un PR de una línea.
- Una marca de tecnología desconocida no sale si no toca un interés: con `/interes` o sumándola a la
  lista vuelve.
- Un solo PR para fuentes y filtro: revivir tres fuentes sin el filtro sumaría basura.
