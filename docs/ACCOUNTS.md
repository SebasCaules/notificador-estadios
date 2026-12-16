# Cuentas y credenciales

**Nada es obligatorio.** Sin ninguna credencial el notificador consulta todas sus fuentes,
guarda los eventos en SQLite, muestra el resumen en la consola y exporta el `.ics`. Las
credenciales solo agregan:

| Servicio | Para qué | Variables en `.env` | Estado |
|---|---|---|---|
| Telegram | Recibir las notificaciones en el teléfono | `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | Opcional, listo para usar |
| API-Football | Una fuente de fútbol más | `API_FOOTBALL_KEY` | No verificada; deshabilitada |

Las credenciales van en `.env` (copiado de `.env.example`), que está en `.gitignore`, o, para
la corrida de GitHub Actions, en los secretos del repositorio. No se escriben en
`venues.yaml`, en el código ni en mensajes de commit.

## Telegram

Sin Telegram, las novedades se ven en el resumen de `update` en la consola y las
notificaciones quedan marcadas como `omitido` en la base: quedan registradas y **no se envían
después**, aunque luego se configure Telegram. Con Telegram, las envía agrupadas (un mensaje
por tipo: alta, cambio, noticia, clima) y las marca como `enviado`; si el envío falla, las
marca `error`, la corrida sigue (con `update --strict`, termina con código 4) y se reintentan
en las corridas siguientes durante 15 días. El token nunca aparece en los mensajes de error ni
en los registros.

### En el modo combinado (GitHub + Mac)

En el modo combinado (ver `docs/MIGRATION.md`) **las credenciales que cuentan son los
secretos del repositorio en GitHub** (`TELEGRAM_BOT_TOKEN` y `TELEGRAM_CHAT_ID` en
**Settings → Secrets and variables → Actions**):

- La tarea local corre con `TELEGRAM_DIFERIR=true`: no envía nada, aunque la copia de la tarea
  tenga credenciales en su `.env`. Sus notificaciones quedan pendientes en la base compartida.
- La corrida de GitHub las procesa: con los secretos cargados, las envía; sin ellos, las marca
  `omitido` y ya no se envían.
- Un `uv run notificador update` suelto en el repositorio de trabajo, con credenciales en su
  `.env`, envía desde la base local; la corrida de GitHub, con la base compartida, puede
  volver a enviar los mismos avisos (duplicados). Para actualizar a mano conviene
  `scripts/sincronizar_local.sh`, que difiere el envío.

Los pasos de abajo sirven igual para obtener el token y el `chat_id`; en el modo combinado se
cargan como secretos de GitHub en lugar de (o además de) en `.env`, y `notify-test` en local
sirve para probarlos.

### 1. Crear el bot y obtener el token

1. En Telegram, abrir un chat con **@BotFather** (la cuenta oficial, con la marca de
   verificación).
2. Enviar `/newbot`.
3. Elegir un nombre visible (por ejemplo, «Eventos Monumental») y un nombre de usuario que
   termine en `bot` (por ejemplo, `eventos_monumental_bot`; debe estar libre).
4. BotFather responde con el **token**, de la forma `123456789:AA...`. Ese es el valor de
   `TELEGRAM_BOT_TOKEN`. Quien tenga el token controla el bot: no compartirlo. Si se filtra,
   en @BotFather `/revoke` genera uno nuevo.

### 2. Obtener el `chat_id`

El bot solo puede escribir a un chat que antes le haya escrito.

1. Abrir el chat con el bot recién creado (el enlace `t.me/<usuario_del_bot>` que dio
   BotFather) y enviar `/start` o cualquier mensaje.
   - Para recibir las notificaciones en un **grupo**: agregar el bot al grupo y enviar un
     mensaje en el grupo que lo mencione (`/start@<usuario_del_bot>`).
2. Consultar los mensajes recibidos por el bot (reemplazar `<TOKEN>` por el token completo):

   ```sh
   curl -s "https://api.telegram.org/bot<TOKEN>/getUpdates"
   ```

   También sirve abrir esa URL en el navegador.
3. En la respuesta JSON, buscar `"chat":{"id": ... }` dentro de `result[].message`. Ese número
   es el `TELEGRAM_CHAT_ID`. En un chat privado es positivo; en un grupo es negativo (por
   ejemplo, `-1001234567890`) y se copia con el signo.
   - Si `result` viene vacío (`[]`), enviar otro mensaje al bot y repetir la consulta.

### 3. Configurar las variables

```sh
cp .env.example .env    # si todavía no existe
```

Completar en `.env`:

```dotenv
TELEGRAM_BOT_TOKEN=123456789:AA...
TELEGRAM_CHAT_ID=123456789
```

Si falta cualquiera de las dos (o está vacía), Telegram cuenta como no configurado.

### 4. Probar

```sh
uv run notificador notify-test
```

- Sin credenciales: explica cómo configurarlas y termina con código 0.
- Con credenciales: envía un mensaje de prueba al chat. Si no llega, revisar que el token esté
  completo, que el `chat_id` lleve el signo si es un grupo y que el chat le haya escrito antes
  al bot.

A partir de ahí, cada `uv run notificador update` envía las notificaciones nuevas (salvo con
`TELEGRAM_DIFERIR=true`, que las deja pendientes). Con `--dry-run` no se envía nada. En el modo
combinado, ver el aviso de duplicados de «En el modo combinado».

## API-Football

**No está verificada.** Su documentación está detrás de Cloudflare y no se pudo comprobar sin
abrir una cuenta, así que no hay ninguna respuesta real con la que escribir y probar un
parser. Por eso:

- `src/notificador/sources/football_api_football.py` es un stub: su `fetch` lanza
  `NotImplementedError("API-Football no está verificada: requiere cuenta. Ver docs/ACCOUNTS.md")`.
- En `venues.yaml` la fuente figura con `habilitada: false`; `update` la informa como
  `deshabilitada` y no la ejecuta.
- `API_FOOTBALL_KEY` existe en la configuración, pero hoy no tiene efecto.

No hace falta: River oficial y ESPN cubren los partidos del estadio y TheSportsDB sirve de
verificación cruzada (ver `docs/SOURCES.md`).

### Cómo comprobarla si se abre una cuenta

1. Abrir una cuenta en el proveedor y anotar, desde su documentación oficial (ya con sesión
   iniciada): la URL base, el encabezado de autenticación, el endpoint de partidos por equipo
   o por estadio, los ids de River Plate, de la Selección y del estadio, y el límite diario de
   pedidos del plan gratuito.
2. Guardar la clave en `.env` como `API_FOOTBALL_KEY` (nunca en el repositorio).
3. Hacer un pedido de prueba a mano con `curl` y guardar la respuesta real en
   `tests/fixtures/api_football/` (quitando la clave si aparece en la respuesta).
4. Comprobar en esa respuesta que trae los partidos futuros del estadio, con qué nombre o id
   lo identifica y si informa la hora o la marca «a confirmar».
5. Solo entonces: escribir el parser en `football_api_football.py` siguiendo a
   `football_espn.py` (heredando de `FootballSource` y usando `item_partido`), con su test sobre
   el fixture y la clave leída de `Settings.api_football_key`.
6. Habilitarla en `venues.yaml` (`habilitada: true`) y correr
   `uv run notificador update --force --only full`. Debe figurar en el resumen como `ok` o
   `sin_eventos_venue`, nunca como `vacia` ni `error`.

Si el plan gratuito no alcanza para una corrida por semana, o la respuesta no permite
identificar el estadio sin ambigüedad, conviene dejarla deshabilitada.
