# Despliegue en GitHub Actions y GitHub Pages

El notificador corre solo una vez por día en GitHub Actions, sin servidores propios, y publica
el calendario en GitHub Pages:

**`https://sebascaules.github.io/notificador-estadios/monumental.ics`**

Repositorio: <https://github.com/SebasCaules/notificador-estadios>. Todo lo que se describe
aquí está en `.github/workflows/actualizar.yml` (corrida diaria y publicación) y
`.github/workflows/tests.yml` (tests en cada cambio). La página de inicio del sitio es
`public/index.html`.

## Cómo funciona la corrida diaria

El workflow **«Actualizar calendario»** (`actualizar.yml`) se dispara con el cron
`23 9 * * *`, es decir, a las 09:23 UTC (06:23 en Buenos Aires), y también a mano (ver
«Correrlo a mano»). Nunca hay dos corridas a la vez (`concurrency: actualizar`, sin cancelar la
que está en curso). Tiene tres jobs:

1. **`actualizar`** (hasta 20 minutos):
   1. Descarga el código, instala `uv` y las dependencias de `uv.lock` (`uv sync --frozen
      --no-dev`).
   2. Recupera la base de la corrida anterior desde la rama `estado` (ver más abajo). En la
      primera corrida esa rama no existe y la base empieza vacía.
   3. Corre `notificador update --strict` (con `--force` si se pidió) con
      `NEWS_ENABLED=false` y los secretos de Telegram, si están cargados. Si `update` falla,
      el job **no se corta**: guarda el código de salida y sigue.
   4. Exporta `public/monumental.ics` y agrega al resumen de la corrida (la página de la
      corrida en la pestaña **Actions**) la salida de `notificador list --days 365` y de
      `notificador sources`.
   5. Guarda la base en la rama `estado`.
   6. Prepara la carpeta `public/` (página de inicio y calendario) como artefacto de Pages.
2. **`publicar`**: despliega ese artefacto en GitHub Pages.
3. **`avisar`**: solo si `update` no terminó con código 0. Escribe el motivo como error y
   termina en rojo (ver «Cuando una fuente falla»).

`update` sin `--force` decide qué toca según la tabla `runs` de la base, con los intervalos por
defecto: la corrida `full` (todas las fuentes de eventos) cada 72 h y la `watch` (clima de los
eventos de los próximos 7 días) cada 24 h. Por eso la base tiene que persistir entre corridas.
El cron de GitHub suele demorarse de minutos a más de una hora. Para que esa demora no haga
saltar una etapa, el workflow corre con un margen: `WATCH_INTERVAL_HOURS=20` y
`FULL_INTERVAL_HOURS=68`. Con `force` se corre todo en el momento.

Ningún paso imprime secretos ni usa `set -x`. Las acciones de terceros están fijadas por SHA
(con la versión en un comentario), no por etiqueta.

## La rama `estado` (la base de datos)

La base `data/notificador.db` guarda el historial de cambios y las notificaciones ya enviadas:
sin ella, cada corrida volvería a avisar de todos los eventos como nuevos.

- Vive en la rama **`estado`**, separada de `main`, con **un solo commit** que se reemplaza
  en cada corrida (`git push --force`). Contiene `notificador.db` y un `README.md` de una
  línea. El historial de `main` no recibe commits de datos y el repositorio no crece día a
  día.
- El commit lo firma `github-actions[bot]` y se envía con el token temporal que GitHub da a
  cada corrida (`github.token`), sin credenciales propias.
- La base es pública, como todo el repositorio. Contiene solo datos de eventos, sus fuentes,
  los cambios, el estado de cada corrida y el texto de las notificaciones. No guarda el token
  ni el `chat_id` de Telegram: si un envío falla, el error que queda registrado los muestra
  ocultos.
- Para copiarla a la máquina local (reemplaza la base local):

  ```sh
  git fetch origin estado
  git show FETCH_HEAD:notificador.db > data/notificador.db
  ```

- Si se borra la rama `estado`, la siguiente corrida empieza con la base vacía y vuelve a
  notificar todos los eventos vigentes como altas.

## GitHub Pages y el calendario

- Pages publica el contenido de `public/` que arma cada corrida. Debe estar activado una vez
  en **Settings → Pages → Build and deployment → Source: GitHub Actions**.
- Dirección del calendario:
  `https://sebascaules.github.io/notificador-estadios/monumental.ics`. La página de inicio
  (`https://sebascaules.github.io/notificador-estadios/`) explica cómo suscribirse.
- El `.ics` usa un `UID` estable por evento y `SEQUENCE`: un evento reprogramado se actualiza
  en el calendario en lugar de duplicarse. Los eventos sin hora confirmada aparecen como
  eventos de día completo.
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

Sin secretos, la corrida funciona igual: las novedades quedan en la base y en el resumen de la
corrida, y el calendario se publica. Con ellos, `update` envía las notificaciones por Telegram.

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

`update --strict` sale con código **3** si alguna fuente quedó en `vacia` (0 ítems leídos:
probablemente el sitio cambió y el parser dejó de funcionar) o en `error` (red, respuesta con
error o `robots.txt`). `sin_eventos_venue` no cuenta como falla (TheSportsDB queda así casi
siempre, y River oficial entre temporadas).

- El calendario y la base **se publican igual**: una fuente rota no frena al resto.
- El job **`avisar`** termina en rojo con un mensaje que explica el código (3: alguna fuente
  quedó vacía o con error; otro: falló la corrida) y GitHub envía por correo el aviso de
  corrida fallida al dueño del repositorio (configurable en las notificaciones de GitHub).
- Para ver qué fuente falló: el resumen de la corrida muestra la salida de
  `notificador sources`, y el registro del paso de `update` muestra la tabla de fuentes con el
  error.

## Qué no corre en GitHub

- **Vigilancia de noticias.** En Actions va apagada con `NEWS_ENABLED=false`: no se consulta
  Google News y la fuente `google_news` figura como `deshabilitada` en el resumen. El motivo
  está en `docs/SOURCES.md` (su `robots.txt` no permite `/rss` y la excepción se pensó para un
  lector personal, no para una automatización pública). En local sigue activa
  (`NEWS_ENABLED=true` por defecto).
- **Tests de los parsers.** El workflow **«Tests»** (`tests.yml`) corre `pytest` en cada push a
  `main` y en cada pull request, sin secretos. Los tests que leen páginas guardadas de las
  fuentes se **saltan**, porque esos fixtures (`tests/fixtures/`) son copias de páginas de
  terceros y no están en el repositorio. Para correrlos completos hay que regenerarlos en local
  con `scripts/capturar_fixtures.sh` (ver `docs/SOURCES.md`).

## Costos y límites

- **Sin costo.** En un repositorio público, los minutos de los runners estándar
  (`ubuntu-latest`) y GitHub Pages son gratuitos. Consumo estimado, sin medir: de 1 a 3
  minutos por día.
- **Cron inactivo.** En repositorios públicos, GitHub desactiva los workflows programados tras
  60 días sin actividad en el repositorio. El guardado diario en la rama `estado` cuenta como
  actividad. Si igual llegara el correo de aviso, se reactiva desde **Actions → Actualizar
  calendario → Enable workflow** o con `gh workflow enable actualizar.yml`.
- **Demoras.** El cron puede demorarse o, con mucha carga, omitir una corrida (ver «Cómo
  funciona la corrida diaria»).
- **Rama por defecto.** Los workflows programados corren solo desde `main`.

## Riesgos

- **Bloqueo de las IP de GitHub.** Algunos sitios bloquean las direcciones de centros de datos
  o muestran desafíos anti-bot a los runners. Si una fuente que en local
  da `ok` falla siempre en Actions, el job `avisar` lo muestra desde la primera corrida. No se
  elude: se deshabilita en `venues.yaml` o se busca otra fuente.
- **Scraping frágil.** Si un sitio cambia su estructura, la fuente queda `vacia`, el job
  `avisar` termina en rojo y hay que ajustar su adaptador.
- **Datos públicos.** El calendario, la página y la base son públicos. No contienen datos
  personales ni credenciales; el aviso de la página recuerda que los datos se recopilan
  automáticamente y conviene verificarlos en la fuente oficial.
