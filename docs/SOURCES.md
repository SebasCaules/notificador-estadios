# Fuentes de datos

Todas las fuentes se verificaron el **2026-12-12**: cada fuente marcada «usar» respondió 200
al User-Agent del proyecto y sus respuestas reales quedaron guardadas en `tests/fixtures/`
(los tests corren contra esos archivos y no salen a la red). La configuración de cada fuente
(confianza, prioridad y parámetros) vive en `venues.yaml`; el adaptador, en
`src/notificador/sources/`.

## Fixtures de los tests: no se distribuyen

Los archivos de `tests/fixtures/` son **copias de páginas y respuestas de terceros** (HTML,
JSON, iCalendar, RSS y `robots.txt` de cada fuente). Por eso **no están en el repositorio
público**: quedan solo en el disco de quien los descarga. Sin ellos, los tests que los
necesitan se saltan (`fixtures no disponibles: ver scripts/capturar_fixtures.sh`) y el resto
de la suite corre igual; así corre el workflow de tests en GitHub Actions.

Para regenerarlos en local, desde la raíz del repositorio:

```sh
scripts/capturar_fixtures.sh
```

El script vuelve a descargar cada fixture de su URL original con `curl`, el mismo User-Agent
del proyecto y pausas entre pedidos al mismo host (10 s antes de la agenda de Dale Play, por
su `Crawl-delay`), e informa el código HTTP de cada uno. Conviene correrlo solo cuando haga
falta: son unos 30 pedidos a sitios de terceros. Las páginas nuevas muestran los eventos del
día de la descarga, de modo que los tests que fijan la lista de control del 2026-12-12 pueden
dejar de coincidir y habrá que actualizarlos. Con `NOTIFICADOR_FIXTURES_DIR=<carpeta>` los
tests leen los fixtures de otra carpeta.

## Cómo se usan

- **Confianza.** `oficial` (ticketera, promotora, club o medio deportivo con calendario) o
  `secundaria` (medio o base de datos comunitaria). Un evento que solo listan fuentes
  secundarias queda con confianza `secundaria` y asciende a `oficial` cuando lo lista una
  oficial.
- **Prioridad.** Número menor = manda más cuando dos fuentes oficiales difieren en el día o la
  hora. Recitales: AllAccess 10, Live Nation 20, DF 30, Dale Play 40, Indie Hoy 90. Fútbol:
  River oficial 10, ESPN 20, API-Football 50 (deshabilitada), TheSportsDB 80.
- **Clave del estadio.** Primero se empareja por el id o slug de venue propio de cada fuente;
  solo cuando la fuente no tiene uno se usan los alias de `venues.yaml` (`venue_match.py`):
  igualdad exacta para campos estructurados y búsqueda por palabra con términos de exclusión
  para texto libre. Motivo: el estadio dejó de llamarse «Más Monumental» (contrato rescindido
  el 1/09/2026) y hay otros «Monumental» en la región (Victoria, Córdoba, Lima…).
- **Estado por corrida.** `ok` (hay eventos del estadio), `sin_eventos_venue` (se leyeron
  ítems, ninguno del estadio), `vacia` (0 ítems leídos: el parser probablemente se rompió),
  `error` (excepción, incluido un `robots.txt` que no permite la URL) o `deshabilitada`
  (apagada en `venues.yaml` u omitida con `FUENTES_OMITIDAS`). Una fuente que falla no corta a
  las demás; `update --strict` sale con código 3 si alguna quedó en `vacia` o `error`, y
  `sources --strict --max-horas N` sale con 3 por lo mismo en el último resultado ejecutado de
  cada fuente o con 5 si alguna fuente de eventos no tiene datos en las últimas N horas.
- **Cortesía.** Un solo cliente HTTP (`http.py`) con User-Agent identificable, pausa mínima de
  1,5 s por host (o el `Crawl-delay` del sitio si es mayor), reintentos con espera exponencial
  y caché en disco de 180 minutos. Todas las fuentes de eventos **obedecen `robots.txt`**: el
  archivo se descarga una vez por host y se evalúa con el agente `notificador-estadios`. Las
  únicas excepciones son Google News y Open-Meteo (ver más abajo).

## Fuentes de recitales

### AllAccess — `allaccess` (ticketera · oficial · prioridad 10)

- **URL y método:** `GET https://www.allaccess.com.ar/venue/estadio-river` (HTML). Del script
  embebido se extrae el JSON de `App.bootstrapData({...}); App.start` →
  `model.data.events.eventList[]`. Por cada evento, `GET
  https://www.allaccess.com.ar/event/{link}` → `model.data.shows[]` (una entrada por función,
  `startDate` en UTC).
- **Estado:** verificado el 2026-12-12. Lista de hoy: Karol G 05/02/2027 21:00, Foo Fighters
  25/02/2027 20:00, U2 29/03/2027 19:30 y Milo J 05/06/2027 (próximamente, sin hora).
- **robots.txt:** solo define reglas para bots de Google (sin restricciones) y bloquea a
  algunos agentes de IA (`anthropic-ai`, `ClaudeBot`, `Claude-Web`). No hay grupo `*`, así que
  el agente `notificador-estadios` queda permitido.
- **Clave del estadio:** slug `estadio-river` (venue id 303).
- **Límites y riesgos:** publica solo las funciones habilitadas a la venta (de U2 lista 1 de
  4). Los eventos «próximamente» (`COMING_SOON`) no traen funciones: la fecha sale del texto
  («5 de Junio») sin año ni hora, y se marca sin hora confirmada. La lista incluye ítems que no
  son shows (estacionamiento, paquetes VIP), que se descartan con `excluir_links` y
  `excluir_nombres`. El JSON embebido es estructura interna del sitio: si cambia, la fuente
  queda `vacia`. Respaldo posible, sin parser hoy: el JSON-LD `Event` de la misma página.
- **Desde GitHub Actions (verificado el 2026-12-12):** AllAccess responde HTTP 403 y ESPN no
  entrega el JSON del calendario; se leen desde la computadora local. El workflow la omite
  (`FUENTES_OMITIDAS`) y la lee la tarea local `scripts/sincronizar_local.sh` (ver
  `docs/MIGRATION.md`). Si la tarea local deja de sincronizar, sus eventos conservan el
  último dato y, pasados 9 días, la corrida de GitHub lo deja como advertencia (código 5).

### Live Nation — `livenation` (promotora · oficial · prioridad 20)

- **URL y método:** `GET https://www.livenation.lat/__api/search/events?location=Buenos%20Aires`
  (JSON, páginas de 20; las siguientes con `&page=2`, `&page=3`… mientras falten documentos
  según `total`).
- **Estado:** verificado el 2026-12-12. Lista Foo Fighters 25/02/2027 y U2 23, 25, 27 y
  29/03/2027, todos sin hora.
- **robots.txt:** no se capturó en los fixtures; el cliente lo descarga y lo respeta en cada
  corrida.
- **Clave del estadio:** `venue.id == 1357897`.
- **Límites y riesgos:** `showTime` llega vacío (sin hora). `eventDate` es la fecha local
  aunque termine en `Z`: se toma solo `YYYY-MM-DD`. Es una API interna no documentada.

### DF Entertainment — `df_entertainment` (promotora · oficial · prioridad 30)

- **URL y método:** `GET https://www.dfentertainment.com/shows` (shows próximos, en
  `div.upcomingshows-collection` y `div.featuredshow-collection`) intersectado con `GET
  https://www.dfentertainment.com/venues/estadio-river-plate`; luego `GET
  https://www.dfentertainment.com/shows/{slug}` por cada show (HTML de Webflow).
- **Estado:** verificado el 2026-12-12. Lista U2 (4 fechas) y Foo Fighters.
- **robots.txt:** no se capturó en los fixtures; el cliente lo descarga y lo respeta.
- **Clave del estadio:** enlace `href="/venues/estadio-river-plate"` en la página del show.
- **Límites y riesgos:** la fecha está en texto libre, sin año ni hora («23, 25, 27 y 29 de
  Marzo»); el año se infiere (próxima ocurrencia). El bloque principal está duplicado (móvil y
  escritorio) y depende de clases CSS de Webflow, que pueden cambiar.

### Dale Play Live — `daleplay` (promotora · oficial · prioridad 40)

- **URL y método:** `GET https://daleplay.la/live-shows/live/` (HTML, 38 filas de fecha el día
  de la verificación). Una tarjeta por artista y una fila por fecha con fecha `DD/MM/YYYY`,
  lugar en texto libre y enlace de entradas.
- **Estado: deshabilitada en `venues.yaml`.** La página se verificó el 2026-12-12 con `curl`
  (HTTP 200; del estadio: Karol G 05/02/2027) y el parser está probado contra esa respuesta
  real. Pero en la primera corrida del programa, Cloudflare respondió **403 con un desafío
  anti-bot** (`cf-mitigated: challenge`) al cliente Python, con el mismo User-Agent con el que
  `curl` recibe 200: el bloqueo es por la huella del cliente, no por la frecuencia. **No se
  elude** (hacerlo sería disfrazar el cliente). Cobertura: los shows de Dale Play Live en el
  estadio se venden por AllAccess, que sí se lee (con fecha y hora), y los lista Indie Hoy.
  Para volver a probarla: `habilitada: true` en `venues.yaml` y `uv run notificador update
  --force --only full`; si sigue bloqueada, `sources` lo muestra como `error` con ese motivo.
- **robots.txt:** solo prohíbe `/wp-admin/` y declara **`Crawl-delay: 10`**, que el cliente
  respeta (10 s entre pedidos a ese host).
- **Clave del estadio:** el texto del lugar, hoy `Estadio River Plate - CABA` (búsqueda por
  alias en texto libre con términos de exclusión).
- **Límites y riesgos:** sin hora. Es la agenda de toda la región: se filtra por texto, lo que
  depende de que los alias de `venues.yaml` estén al día. No confundir con `daleplaylive.com`
  (homónimo de Chicago, descartado).

### Indie Hoy — `indiehoy` (medio · secundaria · prioridad 90)

- **URL y método:** `GET https://indiehoy.com/lugares/estadio-river-plate/ical/` (iCalendar,
  49 `VEVENT` el día de la verificación, la mayoría pasados; `UID` estable).
- **Estado:** verificado el 2026-12-12. Futuros: Karol G 05/02, Foo Fighters 25/02, U2 ×4 y
  Milo J 05/06.
- **robots.txt:** no se capturó en los fixtures; el cliente lo descarga y lo respeta.
- **Clave del estadio:** el slug del lugar en la URL (`estadio-river-plate`): todo el feed es
  del estadio.
- **Límites y riesgos:** eventos de día completo (nunca aporta hora). Publica duplicados
  propios (dos `UID` para el mismo show el mismo día), que la consolidación une. Es
  secundaria: nunca define la fecha de un evento que lista una fuente oficial.

## Fuentes de fútbol

### River Plate oficial — `river_oficial` (club · oficial · prioridad 10)

- **URL y método:** `GET
  https://www.riverplate.com/api/v1/sports/opta/matches?sport_id=1&month={m}&year={y}&limit=31`
  (JSON) para el mes actual y los 5 siguientes (`meses_adelante`).
- **Estado:** verificado el 2026-12-12. Hoy no hay partidos futuros en el estadio: el fixture
  de liga 2027 se sortea el 22/12/2026.
- **robots.txt:** no se capturó en los fixtures; el cliente lo descarga y lo respeta.
- **Clave del estadio:** `venue_name` igual (no «contiene») a un alias, con `venue_city` en
  las ciudades válidas. En noviembre de 2026 aparece «Estadio Monumental Presidente Perón»
  (Córdoba), que no debe entrar.
- **Límites y riesgos:** solo partidos oficiales del club ya cargados; no trae amistosos ni la
  Selección. `date_unassigned` / `schedule_unassigned` indican fecha u hora a confirmar.

### ESPN — `espn` (medio deportivo · oficial · prioridad 20)

- **URL y método:** `GET https://www.espn.com.ar/futbol/equipo/calendario/_/id/16/river-plate`
  y `.../id/202/argentina` (HTML). Del script `window['__espnfitt__'] = {...};` se extrae
  `page.content.fixtures.events[]`.
- **Estado:** verificado el 2026-12-12. Del estadio: River Plate vs Inter Miami CF,
  19/01/2027, hora a confirmar (amistoso que solo lista ESPN).
- **robots.txt:** no se capturó en los fixtures; el cliente lo descarga y lo respeta.
- **Clave del estadio:** `venue.fullName` (igualdad con un alias) y `venue.address.city`.
  Nunca por localía.
- **Límites y riesgos:** estructura interna de la página, sin documentación. Fechas en UTC;
  con `tbd: true` la hora es ficticia y se descarta. La Selección fuera de temporada no tiene
  partidos: eso no se reporta como fuente vacía.
- **Desde GitHub Actions (verificado el 2026-12-12):** AllAccess responde HTTP 403 y ESPN no
  entrega el JSON del calendario; se leen desde la computadora local. El workflow la omite
  (`FUENTES_OMITIDAS`) y la lee la tarea local `scripts/sincronizar_local.sh` (ver
  `docs/MIGRATION.md`). Si la tarea local deja de sincronizar, sus eventos conservan el
  último dato y, pasados 9 días, la corrida de GitHub lo deja como advertencia (código 5).

### TheSportsDB — `thesportsdb` (base comunitaria · secundaria · prioridad 80)

- **URL y método:** `GET https://www.thesportsdb.com/api/v1/json/123/eventsnext.php?id={idTeam}`
  (JSON) para River (`135171`) y Argentina (`134509`). La key pública `123` es la vigente; la
  antigua `3` está deshabilitada.
- **Estado:** verificado el 2026-12-12. Hoy queda en `sin_eventos_venue`.
- **robots.txt:** no se capturó en los fixtures; el cliente lo descarga y lo respeta.
- **Clave del estadio:** `idVenue == "28463"`.
- **Límites y riesgos:** con la key gratuita devuelve **un solo evento** por consulta: sirve
  solo como verificación cruzada. `events` viene `null` cuando el equipo no tiene próximos
  partidos (pasa entre temporadas): si todas las respuestas son así, la fuente queda en
  `sin_eventos_venue`, no en `vacia`. `strTimestamp` está en UTC sin zona.

### API-Football — `api_football` (deshabilitada)

No se pudo verificar sin cuenta (la documentación está detrás de Cloudflare). Hay un
adaptador stub que lanza `NotImplementedError` y la fuente figura con `habilitada: false` en
`venues.yaml`; `update` la informa como `deshabilitada`. Cómo habilitarla: `docs/ACCOUNTS.md`.

## Vigilancia (no crean eventos)

### Google News RSS — `google_news` (noticias)

- **URL y método:** `GET
  https://news.google.com/rss/search?q=<consulta>&hl=es-419&gl=AR&ceid=AR:es-419` (RSS). Una
  consulta por evento próximo (por defecto, los de los próximos 14 días) y por corrida de
  vigilancia. Recital: `"<artista>" (River OR Monumental) when:<días>d`; partido: `"<rival>"
  River when:<días>d`.
- **Estado:** verificado el 2026-12-12.
- **robots.txt:** `Disallow: /` para `*`, sin permitir `/rss`. **Se usa con excepción
  explícita** (ver la sección siguiente).
- **Clave única:** el `guid` de cada ítem (el `link` es una redirección).
- **Límites y riesgos:** la clasificación es por palabras clave (suspendido, reprogramado,
  lluvia, tormenta…) y exige que el título mencione al artista o al rival; produce falsos
  positivos conocidos (por ejemplo, «Gonzalo Montiel seguirá suspendido…» cuando el rival es
  Lanús). Una noticia **nunca cambia la fecha**: solo marca el evento como `posible_cambio`.
  Google puede cambiar o cortar el feed sin aviso.
- **Dónde corre.** La corrida de GitHub Actions usa `NEWS_ENABLED=false`: no hace ningún
  pedido a `news.google.com` y la fuente figura como `deshabilitada`. Se consulta en las
  corridas locales (`NEWS_ENABLED=true`, el valor por defecto), y en particular en la tarea
  local semanal del modo combinado, desde la computadora del usuario. Sus resultados (título,
  medio y enlace de cada nota, y el estado `posible_cambio` del evento) quedan en la base de
  la rama pública `estado` y en el calendario publicado.

### Open-Meteo — `open_meteo` (clima)

- **URL y método:** `GET
  https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}&hourly=precipitation_probability,precipitation,wind_gusts_10m,weather_code&timezone=America%2FArgentina%2FBuenos_Aires&start_date={día}&end_date={día+1}`
  (JSON), solo para eventos de los próximos 7 días.
- **Estado:** verificado el 2026-12-12.
- **robots.txt:** **excepción explícita** (API pública documentada; ver la sección siguiente).
- **Límites y riesgos:** horizonte de 16 días. Riesgo si en la ventana del evento la
  probabilidad de lluvia llega a 60 %, la precipitación suma 10 mm, las ráfagas llegan a
  60 km/h o aparece un código de tormenta (95, 96, 97, 99); umbrales en `venues.yaml`. Es
  informativo: nunca cambia el estado del evento.
- **Atribución:** los datos meteorológicos son de [Open-Meteo.com](https://open-meteo.com/),
  publicados bajo licencia **CC BY 4.0**. Toda salida que muestre el pronóstico fuera de este
  uso personal (por ejemplo, un `.ics` publicado) debe mantener esa atribución.

## Excepción de robots.txt: Google News y Open-Meteo

Todo el scraping de HTML y las API internas de las fuentes de eventos obedecen `robots.txt` y
`Crawl-delay`. Las dos fuentes de vigilancia figuran con `robots: exento` en `venues.yaml`
(`noticias.robots` y `clima.robots`) por estas razones:

- **Google News RSS.** El feed RSS está pensado para lectores de noticias, y este programa es
  un lector personal: hace como máximo una consulta por evento próximo y por corrida (hoy,
  ninguna: el próximo evento está a más de 14 días), con pausa entre pedidos y caché de 180
  minutos, sin recorrer el sitio ni guardar contenido más allá del título, el medio y el
  enlace. El `robots.txt` de `news.google.com` está escrito para rastreadores y no distingue
  ese uso. La excepción fue una decisión explícita aprobada en el plan del proyecto. Las
  consultas salen solo desde la computadora del usuario: la tarea local semanal las hace, y la
  corrida de GitHub Actions no consulta Google News (`NEWS_ENABLED=false`). Los resultados, en
  cambio, sí se publican: el título, el medio y el enlace de cada nota quedan en la base de la
  rama pública `estado`, y el estado `posible_cambio` que marcan, en el calendario publicado.
  Para apagarla en la tarea local, `NEWS_ENABLED=false` en un `.env` dentro de la copia de la
  tarea (`~/Library/Application Support/notificador-estadios/.env`; en el repositorio de
  trabajo, en su `.env`); para obedecer el `robots.txt` sin apagarla, `robots: respetar` en
  `noticias`, y la vigilancia de noticias quedará en `error` (sin afectar a las demás
  fuentes).
- **Open-Meteo.** Es una API pública documentada para este uso, no un sitio que se rastrea.

## Descartadas

| Fuente | Motivo |
|---|---|
| `livenation.com.ar` | No existe; Live Nation Argentina opera en `livenation.lat`. |
| Ticketmaster AR | No resolvía el 2026-12-12. |
| Fanki | No resolvía el 2026-12-12. |
| Livepass | Funciona, pero su búsqueda no devuelve ningún evento para River ni Monumental. |
| Entrada Uno | Aplicación de una sola página: al cliente propio solo le sirve el HTML vacío. |
| Passline | HTTP 403 de Cloudflare. |
| TuEntrada | Sin eventos en el estadio. |
| Liga Profesional | El fixture se carga con un widget en JavaScript (no se lee con httpx). |
| AFA | Publica el calendario en prosa, sin estructura. |
| BeSoccer | Desafío anti-bot. |
| Billboard Argentina | Solo notas en prosa, sin agenda estructurada. |
| Rolling Stone Argentina | Redirige a una sección de La Nación, sin agenda. |
| Silencio | Contenido genérico y desactualizado, sin agenda de Buenos Aires. |
| Bandsintown | HTTP 403 de Cloudflare: no verificable. |
| football-data.org, Sofascore, FotMob | Sin cobertura útil sin cuenta, o bloqueo al cliente propio. |
| `daleplaylive.com` | Homónimo de Chicago, sin relación con Dale Play. |
| API-Football | No verificable sin cuenta: queda como stub deshabilitado. |

## Respaldos documentados, sin parser

Si una fuente activa se rompe y su dato no lo cubre otra, estos sitios se pueden consultar a
mano o convertir en adaptador (hoy no tienen código): **Songkick**, **Wikipedia**,
**Promiedos**, **365Scores**, **Ticketek** y **Deportick**. Para AllAccess, el JSON-LD `Event`
de la misma página es el respaldo natural de su JSON embebido.
