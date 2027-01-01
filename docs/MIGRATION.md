# Despliegue en GitHub Actions y GitHub Pages

El notificador corre en GitHub Actions una vez por semana a la hora programada y cada vez que lo
dispara la tarea local, sin servidores propios, y publica el calendario en GitHub Pages:

**`https://sebascaules.github.io/notificador-estadios/monumental.ics`**

Repositorio: <https://github.com/SebasCaules/notificador-estadios>. Todo lo que se describe
aquí está en `.github/workflows/actualizar.yml` (corrida semanal y publicación) y
`.github/workflows/tests.yml` (tests en cada cambio). La página de inicio del sitio es
`public/index.html`, que muestra el calendario a partir de `public/eventos.json`.

Funciona en **modo combinado**: GitHub corre cada semana y publica, y una tarea semanal en una Mac
completa las dos fuentes que rechazan las IP de GitHub (AllAccess y ESPN) y las noticias.
Ambas comparten la misma base, guardada en la rama `estado`. El detalle está en
«Modo combinado: GitHub + Mac».

## Cómo funciona la corrida semanal

El workflow **«Actualizar calendario»** (`actualizar.yml`) se dispara con el cron
`23 9 * * 1`, es decir, los lunes a las 09:23 UTC (06:23 en Buenos Aires), a mano (ver «Correrlo a
mano») y cada vez que lo dispara la tarea local. Nunca hay dos corridas a la vez
(`concurrency: actualizar`, sin cancelar la que está en curso). Tiene tres jobs:

1. **`actualizar`** (hasta 20 minutos):
   1. Descarga el código (`actions/checkout` con `persist-credentials: false`: el token no
      queda guardado en el checkout), instala `uv` y las dependencias de `uv.lock`
      (`uv sync --frozen --no-dev`).
   2. Recupera la base de la rama `estado` y anota su commit (`ESTADO_SHA`). Si el fetch
      falla, distingue: si la rama no existe (`git ls-remote --exit-code --heads` sale con 2),
      la base empieza vacía, como en la primera corrida; ante cualquier otra falla (red,
      permisos) la corrida **se corta con error** sin correr ni subir nada, para no reemplazar
      la base compartida por una vacía.
   3. Corre `notificador update --strict` (con `--force` si se pidió) con
      `NEWS_ENABLED=false`, `FUENTES_OMITIDAS=allaccess,espn` y los secretos de Telegram, si
      están cargados. Si `update` sale con un código distinto de 0, el job **no se corta**:
      guarda el código y sigue.
   4. Guarda la base en la rama `estado` (si existe y `update` terminó con 0, 3 o 4), con
      `--force-with-lease` (ver «La rama `estado`»). Se guarda antes de exportar para que una
      falla posterior no pierda una corrida que ya envió notificaciones.
   5. Comprueba las fuentes con
      `notificador sources --strict --max-horas "$MAX_HORAS_SIN_DATOS"`
      (`MAX_HORAS_SIN_DATOS: "216"`, 9 días); su código cuenta solo si `update` terminó con 0.
      Después corre `notificador duplicates`: con partidos repetidos (código 6) el job se corta
      ahí, sin exportar ni publicar; los pares dudosos quedan como advertencia.
   6. Exporta `public/monumental.ics` y `public/eventos.json` (los datos que muestra la
      página) y agrega al resumen de la corrida (la página de la
      corrida en la pestaña **Actions**) la salida de `notificador list --days 365` y de
      `notificador sources`. Este paso tolera que `list` y `sources` fallen; si falla una
      exportación, no se publica.
   7. Prepara la carpeta `public/` (página de inicio, `eventos.json` y calendario) como
      artefacto de Pages.

   El job expone un **código final**: el de `update` si no es 0; si es 0, el de
   `sources --strict --max-horas 216`. El job `actualizar` no falla por ese código.
2. **`publicar`**: despliega ese artefacto en GitHub Pages (si el job anterior lo preparó).
3. **`avisar`**: solo si el código final no es 0 o si no se publicó la página. Deja el motivo
   como advertencia y termina en verde (ver «Cuando una fuente falla»).

**Sin correos.** GitHub envía un correo por cada corrida que termina en rojo. Para que no lo
haga, `actualizar` y `publicar` llevan `continue-on-error: true` y `avisar` solo escribe
advertencias: la corrida siempre queda en verde, aunque un job haya fallado.

`update` sin `--force` decide qué toca según la tabla `runs` de la base, con los intervalos por
defecto: la corrida `full` (todas las fuentes de eventos) cada 72 h y la `watch` (clima de los
eventos de los próximos 7 días) cada 24 h. Por eso la base tiene que persistir entre corridas.
El workflow los baja a `WATCH_INTERVAL_HOURS=20` y `FULL_INTERVAL_HOURS=68`. Como el cron es
semanal, a la corrida programada le toca todo, salvo que la Mac haya actualizado la base poco
antes: el cron de GitHub suele demorarse, a veces más de 12 horas, y entonces corre después que
la Mac. Con `force` se corre todo en el momento.

Ningún paso imprime secretos ni usa `set -x`. El token de cada corrida (`github.token`) llega a
los pasos que lo usan por variable de entorno, nunca interpolado en el script. Las acciones de
terceros están fijadas por SHA (con la versión en un comentario), no por etiqueta.

## La rama `estado` (la base de datos)

La base `data/notificador.db` guarda el historial de cambios y las notificaciones ya enviadas:
sin ella, cada corrida volvería a avisar de todos los eventos como nuevos.

- Vive en la rama **`estado`**, separada de `main`, con **un solo commit** que se reemplaza
  en cada guardado. Contiene `notificador.db` y un `README.md` de una línea. El historial de
  `main` no recibe commits de datos y el repositorio no crece día a día.
- La escriben dos actores, que parten de la versión vigente de la rama y la reemplazan con la
  suya (la rama es la única fuente de verdad compartida):
  - cada corrida de GitHub: el commit lo firma `github-actions[bot]` y se envía con el token
    temporal que GitHub da a cada corrida (`github.token`), sin credenciales propias;
  - la tarea local (`scripts/sincronizar_local.sh`, ver «Modo combinado: GitHub + Mac»): el
    commit lo firma «notificador-estadios (tarea local)», lleva solo la fecha en el mensaje y
    se envía con las credenciales de la CLI de GitHub (`gh`).
- **Ninguno pisa a ciegas.** Ambos suben con
  `git push --force-with-lease=refs/heads/estado:<commit que leyeron>`: si el otro subió
  mientras tanto, el push se rechaza y ninguna base pisa a la otra. La tarea local repite
  entonces su ciclo completo una vez (traer, actualizar, auditar, subir); GitHub escribe un
  aviso (`::warning::`), descarta su base y sigue en verde, porque la corrida que dispara la
  Mac publicará lo suyo. Lo que GitHub ya envió por Telegram en esa corrida puede volver a
  enviarse en la siguiente (ver «Riesgos → Avisos duplicados»).
- **La base es pública**, como todo el repositorio. Contiene los eventos, sus fuentes, los
  cambios, las notas de noticias (título, medio y enlace), el texto de las notificaciones y el
  estado y los tiempos de cada corrida: esos tiempos dejan ver a qué hora sincronizó la
  computadora. No guarda el token ni el `chat_id` de Telegram: si un envío falla, el error que
  queda registrado los muestra ocultos.
- `scripts/sincronizar_local.sh` ya trae la base antes de cada corrida. Para copiarla a mano al
  repositorio de trabajo, sin correr nada (reemplaza la base local):

  ```sh
  git fetch origin estado
  git show FETCH_HEAD:notificador.db > data/notificador.db
  ```

- Si se borra la rama `estado`, la siguiente corrida empieza con la base vacía y vuelve a
  notificar todos los eventos vigentes como altas.

## Modo combinado: GitHub + Mac

Desde las IP de GitHub Actions, **AllAccess responde HTTP 403 y ESPN no entrega el JSON del
calendario** (verificado el 2026-12-12; ver `docs/SOURCES.md`). Desde una computadora hogareña
ambas funcionan. Por eso el trabajo se reparte:

| Quién | Cuándo | Qué hace |
|---|---|---|
| Tarea local (Mac) | los lunes, 08:30 por defecto | `scripts/sincronizar_local.sh` desde la copia de la tarea: trae la base de `estado`, corre **todas** las fuentes, el clima y las noticias, audita la base, la sube a `estado` y dispara el workflow para que GitHub publique el calendario. No envía Telegram. |
| GitHub Actions | los lunes, 06:23 de Buenos Aires, y cada vez que lo dispara la Mac | Trae la base de `estado`; si nadie la actualizó hace poco, corre las fuentes que le responden y la vigilancia del clima (sin noticias); envía por Telegram lo pendiente y **publica** el calendario; guarda la base en `estado`. |

### Lo que hace GitHub

La tarea local corre todo con `--force` cada semana. GitHub corre las fuentes que le responden
solo si nadie hizo una corrida completa en las últimas 68 h (`FULL_INTERVAL_HOURS=68`), y la
vigilancia del clima solo si pasaron 20 h: le toca cuando su corrida programada llega antes que
la de la Mac o cuando la Mac no sincronizó. Siempre envía lo pendiente por Telegram y
publica. La corrida que dispara la Mac llega con la base recién actualizada: normalmente no
le toca ninguna etapa, así que solo envía las notificaciones pendientes, exporta el `.ics`, lo
publica y vuelve a guardar la base.

Cuando corre la `full`, lo hace con `FUENTES_OMITIDAS=allaccess,espn`. Una fuente omitida no se
consulta y figura como `deshabilitada` con el detalle «omitida por configuración
(FUENTES_OMITIDAS)»; no cuenta como falla para `--strict`. Lo que esas fuentes informaron en su
última corrida local **sigue vigente**: los eventos conservan su fecha, su hora y su
confianza, y no aparecen como «eventos que ninguna fuente volvió a listar». Si en esa última
corrida una fuente respondió pero ya no listaba un evento, ese evento no vuelve a tomar los
datos viejos de esa fuente.

### Lo que hace la Mac: `scripts/sincronizar_local.sh`

La tarea programada lo corre desde la copia de la tarea (ver más abajo). También se puede
correr a mano, desde el repositorio de trabajo o desde la copia:

```sh
scripts/sincronizar_local.sh                 # sincronización completa
scripts/sincronizar_local.sh --sin-publicar  # igual, pero sin disparar el workflow
scripts/sincronizar_local.sh --sembrar       # no trae la base de estado: sube la base local
```

Cada paso deja en la salida una línea con fecha y hora; los numerados aparecen en el registro
como «Paso 1» a «Paso 5». Antes de ellos hay dos preparativos sin número:

- **Cerrojo:** crea `data/.sincronizar.lock` con su PID, para que no corran dos
  sincronizaciones a la vez **en la misma carpeta**. El cerrojo es por carpeta: el
  repositorio de trabajo y la copia de la tarea tienen cada uno el suyo, así que una corrida
  a mano en el repositorio de trabajo y la tarea programada en la copia pueden coincidir;
  entre ellas protege el `--force-with-lease` del paso 4. Si quedó un cerrojo huérfano (el
  proceso ya no existe o tiene más de 6 horas), lo borra y sigue. Si otra sincronización
  está en curso en esa carpeta, falla con un mensaje que indica cómo borrarlo a mano
  (`rm -r data/.sincronizar.lock`).
- **Espera la red:** hasta 6 intentos, separados por 30 s, de `git ls-remote` contra
  `origin` (útil al despertar la Mac). Si sigue sin respuesta, falla sin subir nada.

1. **Trae la base compartida** en un repositorio git temporal (sin tocar el repositorio
   principal) y anota el commit de `estado` que leyó. Reemplaza `data/notificador.db`; la
   anterior queda como `data/notificador.db.anterior`, y también aparta los archivos
   `-journal`, `-wal` y `-shm` que hubiera. Si la rama `estado` todavía no existe, sigue con
   la base local. Con `--sembrar` se salta este paso (sirve para crear la rama la primera vez
   o para imponer la base local sobre la compartida).
2. **Actualiza:** corre `notificador update --force` con **todas** las fuentes, el clima y la
   vigilancia de noticias, y con `TELEGRAM_DIFERIR=true`. Si `update` termina con error, se
   detiene **sin subir nada**. Lo mismo si después `notificador duplicates` encuentra partidos
   repetidos.
3. **Audita lo que va a subir:** hace una sola copia compactada de la base (`VACUUM INTO`) en
   un directorio temporal, saca su volcado de texto (`sqlite3 .dump`) y corre
   `scripts/auditar_secretos.sh --dir` sobre ese directorio. Si encuentra algo, se detiene
   **sin subir nada** y lo informa. Esa misma copia auditada es la que se sube.
4. **Sube** la copia a la rama `estado` como un único commit que reemplaza al anterior, con
   `git push --force-with-lease` contra el commit que leyó en el paso 1 y las credenciales de
   la CLI de GitHub (`gh auth git-credential`). Si el push se rechaza porque otro escritor
   subió mientras tanto, repite una vez los pasos 1 a 4; si vuelve a rechazarse, falla con un
   mensaje claro.
5. **Publica:** salvo `--sin-publicar`, dispara `gh workflow run actualizar.yml` para que
   GitHub publique el calendario con la base recién subida.

Sale con 0 si todo terminó y con otro código, y un mensaje claro, si algo falló. Nunca imprime
tokens ni la URL del remoto. Requisitos en la Mac: `uv`, `git` y `sqlite3` (los dos últimos
vienen con macOS o con sus herramientas de línea de comandos) y la CLI `gh` con la sesión iniciada (`gh auth login`) y permiso para escribir en
el repositorio y disparar workflows.

### La copia de la tarea

macOS impide a las tareas programadas leer Escritorio, Documentos y Descargas, y el repositorio
de trabajo suele estar en una de esas carpetas. Por eso la tarea **no corre desde el
repositorio de trabajo** sino desde una copia propia en:

```text
~/Library/Application Support/notificador-estadios
```

- El instalador crea o actualiza esa copia a partir del **último commit** del repositorio de
  trabajo: los cambios sin confirmar no viajan (lo avisa). La copia queda en ese commit y su
  `origin` es el mismo que el del repositorio de trabajo.
- Las carpetas `data/` y `.venv/` y el archivo `.env` de la copia se conservan al actualizarla.
  Ahí vive la base local de la tarea.
- **Para actualizar el código de la tarea** (por ejemplo, después de un `git pull` o de un
  arreglo), se confirman los cambios y se vuelve a correr el instalador.
- Con `--destino <carpeta>` se usa otra ubicación; el instalador rechaza destinos dentro de
  Escritorio, Documentos, Descargas o iCloud Drive.

### Instalar y desinstalar la tarea semanal

`scripts/instalar_tarea_local.sh` (desde el repositorio de trabajo) prepara la copia, corre
`uv sync --frozen` en ella y crea un agente de launchd
(`~/Library/LaunchAgents/com.notificador-estadios.sincronizar.plist`) que corre
`scripts/sincronizar_local.sh` de la copia una vez por semana. El plist se genera en el momento a
partir de la carpeta personal; nada de la máquina queda escrito en el repositorio.

```sh
scripts/instalar_tarea_local.sh                         # los lunes a las 08:30 (hora de la Mac)
scripts/instalar_tarea_local.sh --dia jueves            # otro día (lunes, martes... domingo)
scripts/instalar_tarea_local.sh --hora 07:15            # a otra hora
scripts/instalar_tarea_local.sh --destino <carpeta>     # la copia en otra carpeta
scripts/instalar_tarea_local.sh --desinstalar           # descarga la tarea y borra el plist
scripts/instalar_tarea_local.sh --desinstalar --borrar-copia   # además borra la copia y el registro
scripts/instalar_tarea_local.sh --simular <carpeta>     # todo dentro de esa carpeta, sin uv ni launchd
```

Volver a correr el instalador reemplaza la tarea anterior y actualiza la copia (por ejemplo,
para cambiar el día, la hora o el código). La tarea no corre al instalarla: el instalador indica cómo
probarla en el momento (`launchctl kickstart -p gui/$(id -u)/com.notificador-estadios.sincronizar`)
y conviene revisar el registro después. `--desinstalar` sin `--borrar-copia` informa dónde
quedan la copia y el registro.

**Registro:** la salida y los errores de cada corrida programada se agregan a
`~/Library/Logs/notificador-estadios/sincronizar.log`. Cuando supera 1 MB, la propia
sincronización lo recorta a sus últimas 2000 líneas.

### Si la Mac está dormida o apagada

- **Dormida a la hora programada:** launchd corre la tarea al despertarla (una sola vez,
  aunque se hayan acumulado varias semanas).
- **Apagada:** esa corrida se pierde y la tarea vuelve a correr la semana siguiente;
  para no esperar, se puede correr `scripts/sincronizar_local.sh` a mano al encenderla.

Mientras la Mac no sincroniza, GitHub corre y publica igual cada semana, y refresca todas las
fuentes que puede leer. AllAccess y ESPN quedan con lo último que leyó la
Mac: el calendario sigue mostrando sus eventos con la fecha y la hora conocidas, sin sus
novedades. **Pasados 9 días sin datos de alguna fuente**, `sources --strict --max-horas 216`
sale con código 5 y la corrida lo deja como advertencia (ver «Cuando una fuente falla»).

### Actualizar a mano

Para actualizar desde la máquina local conviene usar **`scripts/sincronizar_local.sh`**, no un
`uv run notificador update` suelto. Un `update` suelto escribe solo en la base local: no llega
a la rama `estado` ni al calendario publicado. La tarea programada trabaja sobre la base de la
copia de la tarea y nunca toca la del repositorio de trabajo: esta solo se reemplaza por la
compartida al correr `scripts/sincronizar_local.sh` desde el repositorio de trabajo (la local
queda como `data/notificador.db.anterior`). Además, si ese `.env`
local tiene credenciales de Telegram, envía avisos que la corrida de GitHub puede volver a
enviar (ver `docs/ACCOUNTS.md`). Desde GitHub, sin la Mac: `gh workflow run actualizar.yml`
(ver «Correrlo a mano»).

### Variables del modo combinado

| Variable | Dónde | Efecto |
|---|---|---|
| `FUENTES_OMITIDAS` | `env` del paso «Actualizar eventos» del workflow: `allaccess,espn` | Ids de fuentes, separados por comas o por punto y coma (sin distinguir mayúsculas), que la corrida no consulta. Quedan `deshabilitada` y sus eventos conservan lo último conocido. Un id que no existe en `venues.yaml` genera un aviso en el resumen. En local va vacía (el valor por defecto). |
| `TELEGRAM_DIFERIR` | la fija `scripts/sincronizar_local.sh` (`true`) | La corrida local no envía Telegram: sus notificaciones quedan **pendientes** en la base y las procesa la corrida de GitHub que se dispara a continuación. Si GitHub tiene los secretos de Telegram, las envía; si no, las marca `omitido` y ya no se envían (ver «Secretos de Telegram»). |
| `MAX_HORAS_SIN_DATOS` | `env` del workflow: `216` | Horas sin un resultado ejecutado de alguna fuente de eventos tras las cuales la corrida deja la advertencia del código 5. |
| `NEWS_ENABLED` | `env` del workflow: `false`; en la tarea local, `true` por defecto | Activa la vigilancia de noticias en Google News. Para apagarla en la tarea local: `NEWS_ENABLED=false` en `~/Library/Application Support/notificador-estadios/.env`. |

Ninguna hace falta en el `.env` local del repositorio de trabajo: el script y el workflow las
fijan. Las del notificador están documentadas en `.env.example`.

## GitHub Pages y el calendario

- Pages publica el contenido de `public/` que arma cada corrida. Debe estar activado una vez
  en **Settings → Pages → Build and deployment → Source: GitHub Actions**.
- Dirección del calendario:
  `https://sebascaules.github.io/notificador-estadios/monumental.ics`. La página de inicio
  (`https://sebascaules.github.io/notificador-estadios/`) muestra el calendario, leído de
  `eventos.json` (mismos eventos que el `.ics`), y ofrece los enlaces para suscribirse.
- El `.ics` usa un `UID` estable por evento y `SEQUENCE`: un evento reprogramado se actualiza
  en el calendario en lugar de duplicarse. Los eventos sin hora confirmada aparecen como
  eventos de día completo; los que una noticia marcó como `posible_cambio`, como
  `TENTATIVE` y con «[Posible cambio]» en el título.
- El `.ics` incluye el riesgo climático en la descripción: la página mantiene la atribución
  «Datos meteorológicos de Open-Meteo.com (CC BY 4.0)» (ver `docs/SOURCES.md`).

### Cómo suscribirse

En Google Calendar (web): **Otros calendarios → + → Desde URL**, pegar
`https://sebascaules.github.io/notificador-estadios/monumental.ics` y **Agregar calendario**.
En Apple Calendar: **Archivo → Nueva suscripción a calendario** con la misma dirección.

Hay que suscribirse con la dirección, no importar el archivo: un archivo importado no se
actualiza. Google refresca los calendarios suscritos por su cuenta, cada varias horas, y no es
configurable: un cambio puede tardar en verse aunque el `.ics` ya esté publicado.

## Correrlo a mano

Desde la pestaña **Actions → Actualizar calendario → Run workflow**, o con la CLI de GitHub:

```sh
gh workflow run actualizar.yml                 # lo que toque según los intervalos
gh workflow run actualizar.yml -f force=true   # todo ahora, sin mirar los intervalos
gh run watch                                   # seguir la corrida en la terminal
```

La opción `force` equivale a `notificador update --force`.

## Secretos de Telegram (opcionales)

En el modo combinado **solo envía Telegram la corrida de GitHub**, con los secretos del
repositorio: la tarea local corre con `TELEGRAM_DIFERIR=true` y deja sus notificaciones
pendientes. Una corrida a la que no le toca ninguna etapa igual procesa las pendientes.

- **Sin secretos**, la corrida funciona igual (las novedades quedan en la base y en el resumen
  de la corrida, y el calendario se publica), pero marca como `omitido` todo lo pendiente,
  incluido lo que dejó la Mac. Lo `omitido` queda registrado y **no se envía después**, aunque
  luego se carguen los secretos: solo se envían las notificaciones creadas a partir de ese
  momento.
- **Con secretos**, envía las notificaciones agrupadas y las marca `enviado`. Si un envío
  falla, esas notificaciones quedan `error` y se reintentan en las corridas siguientes durante
  15 días; el código final es 4 y el job `avisar` lo deja como advertencia.

Se cargan en **Settings → Secrets and variables → Actions → Repository secrets → New
repository secret** (o con `gh secret set TELEGRAM_BOT_TOKEN`, que pide el valor sin dejarlo en
el historial de la terminal):

| Secreto | Uso |
|---|---|
| `TELEGRAM_BOT_TOKEN` | Token del bot (cómo obtenerlo: `docs/ACCOUNTS.md`) |
| `TELEGRAM_CHAT_ID` | Chat que recibe los mensajes |

Si falta cualquiera de los dos, Telegram cuenta como no configurado. GitHub oculta los
secretos en los registros, y el notificador nunca imprime el token ni el `chat_id`. El resto de
la configuración no es secreta y va en el bloque `env:` del workflow o en `venues.yaml`. Los
secretos nunca se escriben en el repositorio ni en `.env.example`.

## Cuando una fuente falla

`sin_eventos_venue` no cuenta como falla (TheSportsDB queda así casi siempre, y River oficial
entre temporadas), ni `deshabilitada` (incluidas las fuentes omitidas con `FUENTES_OMITIDAS`).
El código final de la corrida (ver «Cómo funciona la corrida semanal») puede ser:

| Código | Origen | Significado |
|---|---|---|
| 3 | `update --strict` o `sources --strict` | Alguna fuente quedó en `vacia` (0 ítems leídos: probablemente el sitio cambió y el parser dejó de funcionar) o en `error` (red, respuesta con error o `robots.txt`), en esta corrida o en la última sincronización local. |
| 4 | `update --strict` | Falló el envío a Telegram (y ninguna fuente falló). Las notificaciones quedan `error` y se reintentan en la próxima corrida. |
| 5 | `sources --strict --max-horas 216` | Alguna fuente de eventos habilitada no tiene datos desde hace más de 9 días: la tarea local de la Mac no está sincronizando. Conviene revisar su registro en `~/Library/Logs/notificador-estadios/sincronizar.log`. |
| 6 | `duplicates` | Hay partidos que saldrían dos veces. **No se exporta ni se publica**: queda la página anterior. El job lo expone aparte, como `repetidos`; la Mac no sube la base. |
| otro | | Falló la corrida. |

- Salvo con el código 6, el calendario y la base **se publican igual**: una fuente rota no
  frena al resto.
- El job **`avisar`** deja una advertencia que explica el código en la página de la corrida. La
  corrida queda en verde y GitHub no envía correos. Para volver a recibirlos: agregar `exit 1`
  al final de ese paso y quitar los `continue-on-error`.
- La muesca de la página pasa a ámbar («Sin actualizar desde hace N días») si pasan más de 9
  días sin una publicación: es la señal de que todo dejó de correr.
- Para ver qué fuente falló: el resumen de la corrida muestra la salida de
  `notificador sources`, el registro del paso que comprueba las fuentes nombra cada fuente con
  problemas (estado y hace cuántas horas), y el del paso de `update` muestra la tabla de
  fuentes con el error.

## Qué no corre en GitHub

- **AllAccess y ESPN.** Rechazan las IP de GitHub y el workflow las omite con
  `FUENTES_OMITIDAS=allaccess,espn`; las lee la tarea local (ver «Modo combinado: GitHub +
  Mac»).
- **Vigilancia de noticias.** En Actions va apagada con `NEWS_ENABLED=false`: no se consulta
  Google News desde GitHub y la fuente `google_news` figura como `deshabilitada` en esas
  corridas. La consulta la tarea local semanal, desde la computadora del usuario; sus
  resultados (título, medio y enlace de cada nota, y el estado `posible_cambio` del evento)
  quedan en la base de la rama pública `estado` y en el calendario publicado. Su
  `robots.txt` no permite `/rss`: la justificación de la excepción está en `docs/SOURCES.md`.
  Para apagarla también en la tarea local: `NEWS_ENABLED=false` en un `.env` dentro de la
  copia de la tarea (`~/Library/Application Support/notificador-estadios/.env`).
- **Tests de los parsers.** El workflow **«Tests»** (`tests.yml`) corre `pytest` en cada push a
  `main` y en cada pull request, sin secretos. Los tests que leen páginas guardadas de las
  fuentes se **saltan**, porque esos fixtures (`tests/fixtures/`) son copias de páginas de
  terceros y no están en el repositorio. Para correrlos completos hay que regenerarlos en local
  con `scripts/capturar_fixtures.sh` (ver `docs/SOURCES.md`).

## Seguridad: secretos y datos del equipo

Como el repositorio es abierto, `scripts/auditar_secretos.sh` busca tokens, valores del `.env`,
la carpeta personal y el nombre del equipo en una carpeta (`--dir`, incluidas bases SQLite),
en el árbol de un commit (`--arbol`) o en el historial (`--historial`). La tarea local lo corre
sobre la base antes de cada subida, y `scripts/instalar_ganchos.sh` instala un gancho
`pre-push` que lo corre antes de cada `git push`.

## Costos y límites

- **Sin costo.** En un repositorio público, los minutos de los runners estándar
  (`ubuntu-latest`) y GitHub Pages son gratuitos. Consumo estimado, sin medir: de 1 a 3
  minutos por corrida, con dos corridas por semana (la programada y la que dispara la Mac).
- **Cron inactivo.** En repositorios públicos, GitHub desactiva los workflows programados tras
  60 días sin actividad en el repositorio. El guardado semanal en la rama `estado` cuenta como
  actividad. Si igual llegara el correo de aviso, se reactiva desde **Actions → Actualizar
  calendario → Enable workflow** o con `gh workflow enable actualizar.yml`.
- **Demoras.** El cron puede demorarse o, con mucha carga, omitir una corrida (ver «Cómo
  funciona la corrida semanal»).
- **Rama por defecto.** Los workflows programados corren solo desde `main`.

## Riesgos

- **Bloqueo de las IP de GitHub.** Algunos sitios bloquean las direcciones de centros de datos
  o muestran desafíos anti-bot a los runners; ya pasa con AllAccess y ESPN. No se elude: si
  una fuente que en local da `ok` falla siempre en Actions (el job `avisar` lo muestra desde la
  primera corrida en que la corre), se agrega su id a `FUENTES_OMITIDAS` en el workflow y la
  sigue leyendo la tarea local, o se deshabilita en `venues.yaml`.
- **Dependencia de la Mac.** Si la tarea local deja de correr (Mac apagada mucho tiempo, sesión
  de `gh` vencida, copia de la tarea rota), AllAccess y ESPN se congelan en su último dato; a
  los 9 días la corrida de GitHub lo deja como advertencia (código 5). El registro de la tarea está en
  `~/Library/Logs/notificador-estadios/sincronizar.log`.
- **Código de la tarea desactualizado.** La copia de la tarea no sigue a `main` sola: después
  de cambiar el código hay que volver a correr `scripts/instalar_tarea_local.sh`.
- **Escrituras cruzadas en `estado`.** Las dos subidas usan `--force-with-lease`, así que
  ninguna reemplaza a ciegas la base que subió la otra. Si una corrida de GitHub está en curso
  cuando la Mac sube su base, el guardado de GitHub se rechaza con un aviso y la corrida que
  disparó la Mac publica lo suyo, pero puede repetir avisos (ver el punto siguiente). Por eso
  conviene no programar la tarea local cerca de las 06:23.
- **Avisos duplicados.** Hay dos casos:
  - Un `update` suelto con credenciales de Telegram en un `.env` local envía desde la base
    local; la corrida de GitHub, con la base compartida, puede volver a enviar los mismos
    avisos.
  - Si una corrida de GitHub envía por Telegram y su guardado se rechaza porque la Mac subió
    mientras tanto, esa base se descarta junto con las marcas `enviado`. En la base de la Mac
    esas notificaciones siguen pendientes, o no existen si las creó la propia corrida de
    GitHub (por ejemplo, las del clima, que pueden volver a crearse), y la corrida siguiente
    las envía otra vez. Para evitarlo, no programar la tarea local cerca de las 06:23.
- **Scraping frágil.** Si un sitio cambia su estructura, la fuente queda `vacia`, el job
  `avisar` lo deja como advertencia y hay que ajustar su adaptador. Como no llegan correos,
  conviene mirar de vez en cuando la página de la última corrida.
- **Datos públicos.** El calendario, la página y la base son públicos. La base incluye las
  notas de noticias y los tiempos de cada corrida (dejan ver a qué hora sincronizó la
  computadora); no contiene credenciales. El aviso de la página recuerda que los datos se
  recopilan automáticamente y conviene verificarlos en la fuente oficial.
