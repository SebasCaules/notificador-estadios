# Notificador de eventos en estadios

Prototipo local que reúne en un solo lugar los **partidos y recitales del Estadio Monumental**
(River Plate, Buenos Aires). Consulta fuentes curadas (ticketera, promotoras, club, medios),
consolida los eventos en SQLite sin duplicarlos, registra cada cambio con su historial, vigila
noticias y pronóstico del clima de los eventos próximos, exporta un calendario `.ics` y avisa
de las novedades en la consola y, si se configura, por Telegram.

No necesita servidores ni cuentas: corre en la propia máquina y, además, en GitHub Actions una
vez por semana a la hora programada y cada vez que lo dispara la tarea local; GitHub publica el
calendario en GitHub Pages. Las dos fuentes que rechazan las IP
de GitHub las completa una tarea semanal en una Mac (ver «Modo combinado»; detalle en
[`docs/MIGRATION.md`](docs/MIGRATION.md)).

## Calendario público

La página **<https://sebascaules.github.io/notificador-estadios/>** muestra el calendario de
eventos para consultarlo sin descargar nada. Se actualiza una vez por semana, y el calendario para
suscribirse está en:

**`https://sebascaules.github.io/notificador-estadios/monumental.ics`**

Para suscribirse desde Google Calendar (web): **Otros calendarios → + → Desde URL**, pegar esa
dirección y **Agregar calendario**. En Apple Calendar: **Archivo → Nueva suscripción a
calendario**. Conviene suscribirse con la dirección y no importar el archivo: así los cambios
(reprogramaciones, horas confirmadas, cancelaciones) llegan solos. Google refresca los
calendarios suscritos cada varias horas.

Los datos se recopilan automáticamente de fuentes públicas y pueden tener errores: antes de ir,
conviene verificar en la fuente oficial. Cómo funciona la publicación (corrida semanal, rama
`estado`, fuentes con falla, secretos de Telegram): [`docs/MIGRATION.md`](docs/MIGRATION.md).

## Modo combinado (GitHub + Mac)

Desde las IP de GitHub, AllAccess responde HTTP 403 y ESPN no entrega su calendario; desde una
computadora hogareña ambas funcionan. Por eso el trabajo se reparte, y la base compartida
(rama `estado`) es la única fuente de verdad:

- **La Mac, cada semana (lunes a las 08:30 por defecto):** `scripts/sincronizar_local.sh` trae la base de
  `estado`, corre **todas** las fuentes de eventos, el clima y las noticias de Google News
  (desde la computadora del usuario), audita la base en busca de secretos, la sube a
  `estado` y dispara el workflow para que GitHub publique el calendario. Corre con
  `TELEGRAM_DIFERIR=true`: no envía nada por Telegram; sus notificaciones quedan
  pendientes para la corrida de GitHub.
- **GitHub Actions, los lunes a las 06:23 de Buenos Aires y cada vez que lo dispara la Mac:**
  envía por Telegram lo pendiente y publica el calendario. La vigilancia del clima (sin
  noticias) y las fuentes que le responden (todas menos `allaccess` y `espn`, omitidas con
  `FUENTES_OMITIDAS`) las corre únicamente si nadie las actualizó hace poco (20 h y 68 h).
- **Con la Mac apagada:** GitHub refresca cada semana todas las fuentes que puede leer;
  AllAccess y ESPN figuran como `deshabilitada` y sus eventos conservan lo último conocido
  (fecha, hora y confianza).
- **Sin correos:** ninguna corrida termina en rojo, así que GitHub no envía avisos de falla.
  Los problemas quedan como advertencias en la página de cada corrida (código 5 si alguna
  fuente lleva más de 9 días sin datos, `sources --strict --max-horas 216`), y la muesca de
  la página pasa a ámbar tras 9 días sin actualizarse.

La tarea local **no corre desde el repositorio de trabajo** sino desde una copia propia en
`~/Library/Application Support/notificador-estadios`, porque macOS impide a las tareas
programadas leer Escritorio, Documentos y Descargas. El instalador copia ahí el último commit
del repositorio (los cambios sin confirmar no viajan); para actualizar el código de la tarea
se vuelve a correr el instalador.

```sh
scripts/instalar_tarea_local.sh                   # instala la copia y la tarea semanal (launchd): lunes 08:30
scripts/instalar_tarea_local.sh --dia jueves --hora 07:15   # otro día, a otra hora
scripts/instalar_tarea_local.sh --desinstalar     # quita la tarea; conserva la copia y el registro
scripts/instalar_tarea_local.sh --desinstalar --borrar-copia   # además borra la copia y el registro
scripts/sincronizar_local.sh                      # sincroniza ahora, a mano
```

El registro de la tarea queda en `~/Library/Logs/notificador-estadios/sincronizar.log`. Si la
Mac estaba dormida a la hora programada, la tarea corre al despertar; si estaba apagada, esa
corrida se pierde hasta la semana siguiente. La rama `estado` la escriben GitHub y la Mac, ambos con
`git push --force-with-lease`: si el otro subió mientras tanto, no se pisa. Para actualizar a
mano desde la máquina local conviene usar `scripts/sincronizar_local.sh`: un `update` suelto
queda solo en la base local y no llega a `estado`. La tarea programada trabaja sobre la base
de la copia; la del repositorio de trabajo solo se reemplaza por la compartida al correr
`scripts/sincronizar_local.sh` desde ese repositorio. Requisitos y detalles:
[`docs/MIGRATION.md`](docs/MIGRATION.md#modo-combinado-github--mac).

## Instalación

Requisitos: Python 3.12 y [`uv`](https://docs.astral.sh/uv/) (en macOS: `brew install uv`).

```sh
uv sync                      # crea .venv e instala las dependencias de uv.lock
cp .env.example .env         # opcional: solo para Telegram o para cambiar valores por defecto
```

Ninguna variable de `.env` es obligatoria; todas están explicadas en
[`.env.example`](.env.example). Para Telegram, ver [`docs/ACCOUNTS.md`](docs/ACCOUNTS.md).

Los comandos se corren desde la raíz del repositorio (ahí están `venues.yaml` y `data/`).

## Comandos

| Comando | Qué hace |
|---|---|
| `uv run notificador update` | Corre lo que toque según los intervalos y muestra el resumen |
| `uv run notificador list` | Próximos eventos (por defecto, 90 días) |
| `uv run notificador show <event_id>` | Detalle de un evento: fuentes, historial y noticias |
| `uv run notificador changes` | Historial de cambios (por defecto, últimos 7 días) |
| `uv run notificador sources` | Último resultado ejecutado de cada fuente (con `--strict`, código de salida) |
| `uv run notificador duplicates` | Partidos que saldrían dos veces (código 6) y pares dudosos |
| `uv run notificador export-ics` | Escribe el calendario `.ics` |
| `uv run notificador export-json` | Escribe `public/eventos.json`, los datos que muestra la página |
| `uv run notificador notify-test` | Prueba la configuración de Telegram |

### `update`

```sh
uv run notificador update                    # lo que toque según la última corrida
uv run notificador update --force            # todo ahora, sin mirar los intervalos
uv run notificador update --only full        # solo fuentes de eventos
uv run notificador update --only watch       # solo noticias y clima
uv run notificador update --dry-run          # corre todo y no guarda nada ni envía Telegram
uv run notificador update --strict           # código 3 si una fuente quedó vacía o con error; 4 si falló Telegram
uv run notificador update --no-cache         # ignora la caché HTTP al leer
uv run notificador update --news-days 60     # amplía la ventana de noticias (por defecto, 14 días)
```

Hay dos tipos de corrida, y `update` decide cuál toca según la tabla `runs` de la base:

- **`full`** (cada 72 h por defecto; `FULL_INTERVAL_HOURS`, acotado a 24..72): consulta todas
  las fuentes de eventos habilitadas en `venues.yaml`, consolida, registra altas y cambios, y
  marca como `finalizado` lo que ya pasó. Una corrida `full` siempre ejecuta `watch` a
  continuación.
- **`watch`** (cada 24 h; `WATCH_INTERVAL_HOURS`): para los eventos próximos busca noticias en
  Google News (los de los próximos 14 días) y el pronóstico en Open-Meteo (los de los
  próximos 7 días). La búsqueda de noticias se apaga con `NEWS_ENABLED=false` (activa por
  defecto; en GitHub Actions va apagada): entonces `google_news` figura como `deshabilitada`
  y el clima se sigue consultando.

`FUENTES_OMITIDAS` (ids separados por comas o por punto y coma, sin distinguir mayúsculas;
vacía por defecto) hace que `update` no consulte esas fuentes: figuran como `deshabilitada`
(«omitida por configuración (FUENTES_OMITIDAS)») y lo último que informaron sigue vigente.
Si un id no existe en `venues.yaml`, el resumen muestra un aviso que lo nombra.
`TELEGRAM_DIFERIR=true` deja las notificaciones pendientes en lugar de enviarlas. Las usan el
workflow y `scripts/sincronizar_local.sh` (ver «Modo combinado»).

Si no toca nada, `update` lo dice e indica cuándo toca la próxima corrida. `--dry-run` hace
todo dentro de una transacción que se revierte: no queda nada escrito (tampoco el registro de
la corrida) y no se envía Telegram.

### Consultas

```sh
uv run notificador list                      # próximos 90 días
uv run notificador list --days 30 --tipo recital
uv run notificador list --tipo partido
uv run notificador show 3
uv run notificador changes --since 7d        # también 36h, 2w
uv run notificador sources
uv run notificador sources --strict --max-horas 216  # código 3 o 5 si hay fuentes con problemas
uv run notificador duplicates                # código 6 si hay partidos repetidos
```

- `list` muestra id, fecha (día de la semana y dd/mm/aaaa), hora o «a confirmar», tipo,
  título, estado, confianza y riesgo climático.
- `show` muestra el detalle del evento, cada fuente con la fecha que reportó, el historial de
  cambios y las noticias asociadas.
- `sources` muestra, por fuente, su último resultado ejecutado (el de la corrida `full` más
  reciente en que no figuró como `deshabilitada`; `watch` para `google_news` y `open_meteo`)
  con el momento de esa corrida. Así una fuente omitida hoy muestra lo que dio en la última
  sincronización local, con el detalle «se lee desde otra máquina (FUENTES_OMITIDAS)». Una
  fuente habilitada que nunca se ejecutó figura «sin corridas».
- `duplicates` mira los partidos que se exportan. Los repetidos cortan la publicación (en el
  workflow y en `scripts/sincronizar_local.sh`); los dudosos (nombres que no alcanzan para
  decidir, o el mismo local con un día de diferencia o menos) solo se listan.

Todas las fechas se muestran en hora de Buenos Aires.

### Salidas

```sh
uv run notificador export-ics                              # escribe public/monumental.ics
uv run notificador export-ics --out ~/Desktop/monumental.ics
uv run notificador export-json                             # escribe public/eventos.json
uv run notificador notify-test
```

- El `.ics` incluye los eventos desde 30 días atrás. Cada evento tiene un `UID` estable, así
  que al volver a importarlo o suscribirlo se actualiza en lugar de duplicarse. Los eventos
  sin hora confirmada van como eventos de día completo; los cancelados o suspendidos, con
  estado `CANCELLED`, y los que tienen un posible cambio, como `TENTATIVE`.
- `eventos.json` tiene los mismos eventos que el `.ics` (desde 30 días atrás) y es lo que lee
  la página publicada para mostrar el calendario. Solo lleva datos públicos de los eventos
  (sin noticias, notificaciones ni datos de la corrida).
- `notify-test` sin credenciales explica cómo configurarlas; con credenciales envía un mensaje
  de prueba.

## Cómo leer el resumen de `update`

Al terminar, `update` muestra (si es un `--dry-run`, lo indica arriba):

1. **Tabla de fuentes**, una fila por fuente con su estado (y el error, si lo hubo):
   - `ok`: la fuente respondió y listó eventos del estadio.
   - `sin_eventos_venue`: respondió y se leyeron ítems, pero ninguno del estadio. Es normal en
     TheSportsDB (devuelve un solo partido por equipo) y en River oficial entre temporadas.
   - `vacia` (en rojo): no se leyó ningún ítem. Casi siempre significa que el sitio cambió y
     el parser dejó de funcionar. **Hay que revisarla.**
   - `error` (en rojo, con el mensaje): falló la red, el sitio respondió con error o su
     `robots.txt` no permite la página. **Hay que revisarla.**
   - `deshabilitada`: está apagada en `venues.yaml` (hoy, Dale Play y API-Football), está en
     `FUENTES_OMITIDAS` (detalle «omitida por configuración (FUENTES_OMITIDAS)»; lo que
     aportó sigue vigente) o, en el caso de `google_news`, por `NEWS_ENABLED=false`. No
     cuenta como falla.
   - En la vigilancia aparecen además `google_news` y `open_meteo`.
   - Si `FUENTES_OMITIDAS` nombra un id que no existe en `venues.yaml`, arriba aparece un
     aviso con ese id.
2. **Eventos nuevos** detectados en esta corrida.
3. **Cambios**: reprogramaciones (cambio de día o de hora confirmada; el evento pasa a
   `reprogramado`), horas que pasaron de «a confirmar» a confirmadas, cancelaciones o
   suspensiones informadas por una fuente oficial y eventos que ascendieron de confianza
   `secundaria` a `oficial`.
4. **Posibles cambios por noticias**, con el enlace a cada nota. Una noticia nunca cambia la
   fecha: solo pasa el evento de `confirmado` a `posible_cambio` para que se verifique a mano.
5. **Riesgos climáticos**: probabilidad de lluvia, milímetros, ráfagas y tormenta en la
   ventana del evento (de 12 a 24 h si la hora no está confirmada). Es informativo.
6. **Eventos que ninguna fuente volvió a listar**: eventos futuros oficiales que ya no aparecen
   en ninguna fuente oficial. No se borran: conviene verificar si se cancelaron.
7. **Posibles duplicados**: dos ítems del mismo día y tipo cuyos títulos no se parecen lo
   suficiente para unirlos automáticamente. Los partidos guardados que resultaron ser el mismo
   se unen solos y aparecen arriba, en «Partidos repetidos que se unieron».
8. **Vigilancia y notificaciones**: cuántos eventos se vigilaron (noticias y clima), cuántas
   notificaciones se crearon y qué pasó con Telegram:
   - `enviado: N notificaciones en M mensajes`.
   - `no configurado`: faltan las credenciales; las notificaciones pendientes pasan a
     `omitido` (quedan registradas y **no se envían después**, aunque luego se configure
     Telegram).
   - `error: …`: falló un envío. Esas notificaciones quedan `error` y se reintentan en las
     corridas siguientes durante 15 días (solo si Telegram está configurado).
   - `diferido: lo envía la corrida de GitHub`: corrida con `TELEGRAM_DIFERIR=true` (la tarea
     local); todo queda pendiente.
   - `sin notificaciones pendientes`: no tocaba ninguna corrida y no había nada que enviar.
     Aunque no toque ninguna corrida, `update` envía lo que otra corrida dejó pendiente.
   - `no enviado (dry-run)`.

### Códigos de salida

Sin `--strict`, `update` y `sources` terminan siempre con 0 (salvo un error inesperado).

| Comando | Código | Cuándo |
|---|---|---|
| `update --strict` | 3 | alguna fuente quedó en `vacia` o `error` en esta corrida |
| `update --strict` | 4 | falló el envío a Telegram y ninguna fuente falló (si aplican los dos, sale 3) |
| `sources --strict` | 3 | el último resultado ejecutado de alguna fuente es `vacia` o `error` |
| `sources --strict --max-horas N` | 5 | alguna fuente de eventos habilitada no tiene un resultado ejecutado en las últimas N horas (si aplican 3 y 5, sale 3) |
| `duplicates` | 6 | hay partidos que saldrían dos veces (no necesita `--strict`) |

Con `--strict`, `sources` imprime al final una línea por cada motivo (fuente, estado y hace
cuántas horas). La antigüedad se mide con el reloj real contra el fin de esa corrida. El
workflow usa `sources --strict --max-horas 216` para detectar que la tarea local dejó de
sincronizar.

Cada hecho se notifica una sola vez (alta, cambio, noticia, riesgo climático por fecha), aunque
`update` se corra muchas veces.

### Ejemplo real (corrida del 12/12/2026 contra la red)

`uv run notificador update --force --no-cache`:

```text
╭──────────────────────────────────────────────── Resumen de la actualización ─────────────────────────────────────────────────╮
│ Corridas: full + watch   Inicio: 12/12/2026 01:55   Duración: 40.3 s                                                         │
╰──────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────╯

Fuentes (11) ───────────────────────────────────────────────────────────────────────────────────────────────────────────────────
┏━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━┳━━━━━━┳━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ fuente           ┃ estado              ┃ ítems ┃ req. ┃   dur. ┃ detalle                                        ┃
┡━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━╇━━━━━━╇━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┩
│ allaccess        │  ok                 │   4/6 │    5 │  7.9 s │ trajo eventos del estadio                      │
│ livenation       │  ok                 │  5/13 │    1 │  3.7 s │ trajo eventos del estadio                      │
│ df_entertainment │  ok                 │  5/16 │    4 │  6.2 s │ trajo eventos del estadio                      │
│ daleplay         │  deshabilitada      │     — │    — │      — │ deshabilitada en venues.yaml                   │
│ indiehoy         │  ok                 │ 49/49 │    1 │  2.2 s │ trajo eventos del estadio                      │
│ river_oficial    │  ok                 │   1/2 │    6 │ 13.0 s │ trajo eventos del estadio                      │
│ espn             │  ok                 │   1/3 │    2 │  3.7 s │ trajo eventos del estadio                      │
│ thesportsdb      │  sin_eventos_venue  │   0/1 │    2 │  3.6 s │ se leyó bien, pero sin eventos de este estadio │
│ api_football     │  deshabilitada      │     — │    — │      — │ deshabilitada en venues.yaml                   │
│ google_news      │  ok                 │   0/0 │    0 │  0.0 s │ sin eventos en ventana: no se consultó         │
│ open_meteo       │  ok                 │   0/0 │    0 │  0.0 s │ sin eventos en ventana: no se consultó         │
└──────────────────┴─────────────────────┴───────┴──────┴────────┴────────────────────────────────────────────────┘
ítems = del estadio / leídos en total · req. = páginas pedidas (la caché evita repetir descargas) · dur. = segundos

Eventos nuevos (8) ─────────────────────────────────────────────────────────────────────────────────────────────────────────────
┏━━━━┳━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━┳━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━┳━━━━━━━━━━━┳━━━━━━━━┓
┃ id ┃ fecha          ┃ hora        ┃ tipo    ┃ título                                    ┃ estado     ┃ confianza ┃ riesgo ┃
┡━━━━╇━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━╇━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━╇━━━━━━━━━━━╇━━━━━━━━┩
│  1 │ vie 05/02/2027 │ 21:00       │ recital │ Karol G - Viajando Por El Mundo Tropitour │ confirmado │ oficial   │ —      │
│  2 │ jue 25/02/2027 │ 20:00       │ recital │ Foo Fighters                              │ confirmado │ oficial   │ —      │
│  3 │ lun 29/03/2027 │ 19:30       │ recital │ U2: The Greatest Show On Earth World Tour │ confirmado │ oficial   │ —      │
│  4 │ sáb 05/06/2027 │ a confirmar │ recital │ Milo J                                    │ confirmado │ oficial   │ —      │
│  5 │ mar 19/01/2027 │ a confirmar │ partido │ River Plate vs Inter Miami CF             │ confirmado │ oficial   │ —      │
│  6 │ mar 23/03/2027 │ a confirmar │ recital │ U2: The Greatest Show On Earth World Tour │ confirmado │ oficial   │ —      │
│  7 │ jue 25/03/2027 │ a confirmar │ recital │ U2: The Greatest Show On Earth World Tour │ confirmado │ oficial   │ —      │
│  8 │ sáb 27/03/2027 │ a confirmar │ recital │ U2: The Greatest Show On Earth World Tour │ confirmado │ oficial   │ —      │
└────┴────────────────┴─────────────┴─────────┴───────────────────────────────────────────┴────────────┴───────────┴────────┘
```

`uv run notificador list --days 200`:

```text
Estadio Monumental (River Plate) — del 12/12/2026 al 30/06/2027
Eventos (8)                                                                                                                  
┏━━━━┳━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━┳━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━┳━━━━━━━━━━━┳━━━━━━━━┓
┃ id ┃ fecha          ┃ hora        ┃ tipo    ┃ título                                    ┃ estado     ┃ confianza ┃ riesgo ┃
┡━━━━╇━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━╇━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━╇━━━━━━━━━━━╇━━━━━━━━┩
│  5 │ mar 19/01/2027 │ a confirmar │ partido │ River Plate vs Inter Miami CF             │ confirmado │ oficial   │ —      │
│  1 │ vie 05/02/2027 │ 21:00       │ recital │ Karol G - Viajando Por El Mundo Tropitour │ confirmado │ oficial   │ —      │
│  2 │ jue 25/02/2027 │ 20:00       │ recital │ Foo Fighters                              │ confirmado │ oficial   │ —      │
│  6 │ mar 23/03/2027 │ a confirmar │ recital │ U2: The Greatest Show On Earth World Tour │ confirmado │ oficial   │ —      │
│  7 │ jue 25/03/2027 │ a confirmar │ recital │ U2: The Greatest Show On Earth World Tour │ confirmado │ oficial   │ —      │
│  8 │ sáb 27/03/2027 │ a confirmar │ recital │ U2: The Greatest Show On Earth World Tour │ confirmado │ oficial   │ —      │
│  3 │ lun 29/03/2027 │ 19:30       │ recital │ U2: The Greatest Show On Earth World Tour │ confirmado │ oficial   │ —      │
│  4 │ sáb 05/06/2027 │ a confirmar │ recital │ Milo J                                    │ confirmado │ oficial   │ —      │
└────┴────────────────┴─────────────┴─────────┴───────────────────────────────────────────┴────────────┴───────────┴────────┘
```

Una segunda corrida inmediata no agregó nada: `events=8 event_sources=22 event_changes=8 news_items=0 notifications=8` antes y después.

## Cómo decide la fecha de un evento

- Cada fuente tiene una confianza (`oficial` o `secundaria`) y una prioridad (número menor =
  manda más) en `venues.yaml`.
- El día y la hora del evento salen de la fuente oficial de mayor prioridad que lo lista; la
  hora, de la de mayor prioridad que la informa como confirmada ese día. Sin hora conocida, el
  evento queda «a confirmar».
- Las fuentes secundarias (Indie Hoy, TheSportsDB) solo crean eventos de confianza
  `secundaria`; el evento asciende a `oficial` cuando lo lista una fuente oficial.
- Los repetidos entre fuentes se unen por día local y similitud del título («U2: The Greatest
  Show On Earth World Tour» = «U2 en Argentina»). Noches consecutivas del mismo artista son
  eventos distintos.
- Los partidos se unen además entre días distintos, porque sin hora confirmada cada fuente pone
  un día tentativo: mismos equipos a 3 días o menos (`tolerancia_dias_partido`) o, si los
  nombres dejan dudas, mismo local a 1 día o menos. No se unen así los cancelados, suspendidos
  o ya jugados, ni dos que una misma fuente lista a la vez. La hora confirmada trae su día.

El detalle de cada fuente (URL, método, clave del estadio, `robots.txt`, límites) está en
[`docs/SOURCES.md`](docs/SOURCES.md).

## Estructura

```
venues.yaml                  estadio, alias, fuentes (confianza, prioridad, parámetros), umbrales
.env.example                 variables de configuración (todas opcionales)
src/notificador/
  cli.py                     comandos (typer)
  config.py                  Settings (.env) y carga de venues.yaml
  models.py                  modelos de datos compartidos (pydantic)
  http.py                    cliente HTTP: User-Agent, pausas, robots.txt, reintentos, caché
  venue_match.py             reconocimiento del estadio por nombre (alias y exclusiones)
  fechas.py                  zona horaria de Buenos Aires y fechas en español
  db.py                      SQLite: esquema y consultas
  dedup.py                   unión de ítems repetidos en eventos
  changes.py                 fecha y estado canónicos, registro de cambios
  notificaciones.py          bandeja de notificaciones (una por hecho)
  scheduler.py               qué corrida toca (full / watch)
  pipeline.py                una corrida completa de punta a punta
  sources/                   un adaptador por fuente (base.py define la interfaz)
  watch/news.py              noticias (Google News RSS) y clasificador por palabras clave
  watch/weather.py           pronóstico (Open-Meteo) y evaluación de riesgo
  outputs/console.py         resumen y tablas en la terminal (rich)
  outputs/ics.py             exportación iCalendar
  outputs/web.py             exportación de eventos.json para la página
  outputs/telegram.py        envío por Telegram
tests/
  fixtures/                  respuestas reales de cada fuente (solo en local, no se publican)
  conftest.py                FakeHttp (responde con los fixtures) y fixtures de pytest
  test_contrato.py           firmas públicas de cada módulo
  test_e2e_control.py        corrida completa contra la lista de control de eventos
  test_*.py                  tests por módulo y por fuente
docs/
  SOURCES.md                 fuentes usadas, descartadas y respaldos
  ACCOUNTS.md                Telegram y API-Football
  MIGRATION.md               despliegue en GitHub Actions y GitHub Pages
scripts/
  capturar_fixtures.sh       vuelve a descargar los fixtures de tests/fixtures/
  sincronizar_local.sh       corrida local completa: trae la base de estado, la actualiza y la sube
  instalar_tarea_local.sh    instala o quita la copia de la tarea y la tarea semanal de launchd
  auditar_secretos.sh        busca secretos y datos del equipo local en archivos, commits o una base
  instalar_ganchos.sh        instala el gancho pre-push que corre la auditoría antes de cada push
.github/workflows/
  actualizar.yml             corrida semanal, rama estado y publicación en Pages
  tests.yml                  tests en cada push a main y en cada pull request
data/                        base SQLite y caché HTTP (no se suben a git)
public/                      página de Pages, calendario exportado y eventos.json
```

## Tests

```sh
uv run pytest
```

Los tests **no salen a la red**: cada pedido se resuelve contra una respuesta real guardada en
`tests/fixtures/` (capturadas el 2026-12-12), y una URL no prevista hace fallar el test. Todos
corren «a la hora» de la captura (2026-12-12 02:00 en Buenos Aires).

**Los fixtures no están en el repositorio**: son copias de páginas de terceros y quedan solo en
el disco local. Sin ellos, los tests de parsers y el de la lista de control **se saltan**
(`fixtures no disponibles`) en lugar de fallar, y el resto de la suite corre igual; así corre
en GitHub Actions. Para tenerlos en local:

```sh
scripts/capturar_fixtures.sh    # vuelve a descargar las páginas de cada fuente
```

El script hace unos 30 pedidos con pausas entre cada uno. Las páginas nuevas reflejan los
eventos del día en que se descargan, así que las aserciones que fijan la lista de control del
2026-12-12 pueden dejar de coincidir. La variable `NOTIFICADOR_FIXTURES_DIR` permite apuntar a
otra carpeta de fixtures.

- `tests/test_contrato.py` comprueba los nombres y parámetros públicos de cada módulo.
- `tests/test_e2e_control.py` corre el pipeline completo dos veces sobre los fixtures y exige
  la lista de control: los 8 eventos futuros anunciados a esa fecha (River vs Inter Miami
  19/01/2027 sin hora; Karol G 05/02 21:00; Foo Fighters 25/02 20:00; U2 23, 25, 27 y 29/03,
  solo el 29 con hora, 19:30; Milo J 05/06 sin hora), sin duplicados en la segunda corrida.
  También prueba la reprogramación, una fuente rota y la vigilancia de noticias y clima.

## Limitaciones conocidas

- **Un solo estadio.** El código está preparado para varios (`venues.yaml` admite una lista),
  pero solo se verificaron las fuentes del Monumental.
- **Scraping frágil.** Varias fuentes son HTML o JSON interno sin documentación (AllAccess,
  DF, Dale Play, ESPN, Live Nation). Si un sitio cambia, la fuente queda `vacia` y se ve en
  rojo en el resumen; hay que ajustar su adaptador.
- **Dale Play Live deshabilitada.** `daleplay.la` responde con un desafío anti-bot de Cloudflare al
  cliente Python y no se elude. Sus shows en el estadio llegan por AllAccess e Indie Hoy. Detalle
  en `docs/SOURCES.md`.
- **Horas incompletas.** Live Nation, DF, Dale Play e Indie Hoy no publican la hora. AllAccess
  solo publica las funciones ya a la venta (de U2, 1 de 4) y los eventos «próximamente» sin
  hora. Muchos eventos quedan «a confirmar» hasta que una fuente oficial informe la hora.
- **Fechas en texto libre.** DF y los «próximamente» de AllAccess dan fechas sin año; el año
  se infiere como la próxima ocurrencia.
- **Fútbol.** River oficial solo trae partidos oficiales ya cargados (sin amistosos ni la
  Selección); ESPN cubre esos casos con una estructura interna. TheSportsDB, con la key
  gratuita, devuelve un solo partido por equipo: es solo verificación cruzada. API-Football no
  está verificada y queda deshabilitada. El fixture de liga 2027 se sortea el 22/12/2026:
  antes de esa fecha no hay partidos de liga futuros.
- **Noticias por palabras clave.** El clasificador busca palabras como «suspendido» o
  «reprogramado» junto con el nombre del artista o rival, y da falsos positivos (por ejemplo,
  una nota sobre un jugador suspendido del equipo rival). Por eso una noticia solo marca
  `posible_cambio` y nunca toca la fecha. El clasificador es un punto de extensión
  (`NewsClassifier`) pensado para reemplazarse por un modelo de lenguaje.
- **Google News y `robots.txt`.** Su `robots.txt` no permite `/rss`; se consulta igual, con
  una consulta por evento próximo, pausas y caché, solo desde la computadora del usuario (la
  tarea local semanal); GitHub Actions no lo consulta (`NEWS_ENABLED=false`). Los resultados
  sí se publican: el título, el medio y el enlace de cada nota quedan en la base de la rama
  pública `estado`, y el estado `posible_cambio` en el calendario. Para apagarlo en la tarea,
  `NEWS_ENABLED=false` en un `.env` dentro de la copia de la tarea
  (`~/Library/Application Support/notificador-estadios/.env`). La justificación está en
  `docs/SOURCES.md`.
- **Clima.** Open-Meteo pronostica hasta 16 días y la vigilancia mira 7; es informativo.
- **Ventanas de vigilancia.** Al 2026-12-12 el próximo evento está a más de 14 días: una
  corrida `watch` no consulta noticias ni clima hasta que un evento entre en la ventana (se
  puede ampliar con `--news-days`).
- **Eventos que desaparecen.** No se borran: se avisan en el resumen para revisarlos a mano.
- **Sin servidor.** En local corre cuando se ejecuta `update` o la tarea semanal
  (`scripts/sincronizar_local.sh`); en GitHub Actions corre una vez por semana a la hora
  programada y cada vez que la dispara la tarea local, sujeta a las demoras de su cron ([`docs/MIGRATION.md`](docs/MIGRATION.md)).
- **AllAccess y ESPN dependen de la Mac.** GitHub no puede leerlas; si la tarea local deja de
  correr, sus eventos quedan con el último dato conocido y, pasados 9 días, la corrida de
  GitHub lo deja como advertencia (código 5), sin enviar correos.
- **Novedades con hasta una semana de demora.** Un cambio de fecha, una cancelación o un riesgo
  climático se ve recién en la corrida semanal siguiente; para adelantarla,
  `scripts/sincronizar_local.sh`.
- **Datos públicos.** La base de la rama `estado` es pública: además de los eventos, guarda
  las notas de noticias y los tiempos de cada corrida, que dejan ver a qué hora sincronizó la
  computadora.

Los datos meteorológicos son de [Open-Meteo.com](https://open-meteo.com/) (CC BY 4.0).

## Seguridad antes de publicar

`scripts/auditar_secretos.sh` busca tokens, valores del `.env`, la carpeta personal y el nombre
del equipo en una carpeta (`--dir`, también dentro de bases SQLite), en el árbol de un commit
(`--arbol`) o en el historial (`--historial`); la tarea local lo corre sobre la base antes de
subirla. `scripts/instalar_ganchos.sh` instala un gancho `pre-push` que corre esa auditoría
antes de cada `git push`.

## Licencia

MIT. Ver [`LICENSE`](LICENSE).
