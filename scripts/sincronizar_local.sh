#!/usr/bin/env bash
# Sincroniza la base local con la rama estado y dispara la publicación del calendario.
#
# Uso (desde cualquier carpeta):
#   scripts/sincronizar_local.sh                  trae la base, actualiza, audita, sube y publica
#   scripts/sincronizar_local.sh --sembrar        no trae la base de la rama estado: sube la local
#   scripts/sincronizar_local.sh --sin-publicar   no dispara el workflow actualizar.yml
#
# Pasos:
#   0. Toma el cerrojo data/.sincronizar.lock (con el PID del dueño) y espera a que haya red:
#      hasta 6 consultas a origin (git ls-remote) separadas por 30 s.
#   1. Trae la base compartida de la rama estado en un repositorio git temporal (el repositorio
#      de trabajo no se toca) y reemplaza data/notificador.db; antes guarda la anterior como
#      data/notificador.db.anterior y aparta un -journal, -wal o -shm huérfano. Si la rama no
#      existe, sigue con la base local.
#   2. Corre todas las fuentes y las noticias sobre esa base:
#      DB_PATH=data/notificador.db TELEGRAM_DIFERIR=true notificador update --force
#      (las notificaciones quedan pendientes y las envía la corrida de GitHub). Después corre
#      notificador duplicates: con partidos repetidos (código 6) falla sin subir nada.
#   3. Hace una única copia compactada de la base (VACUUM INTO) y audita esa copia y su volcado
#      de texto con scripts/auditar_secretos.sh.
#   4. Sube ESA misma copia a la rama estado como un único commit que reemplaza al anterior, con
#      --force-with-lease contra la versión que se trajo. Si otro escritor subió mientras tanto,
#      repite una vez los pasos 1 a 4; si vuelve a pasar, falla sin pisar nada.
#   5. Dispara el workflow actualizar.yml con gh para que GitHub publique el calendario.
#
# Variables opcionales:
#   NOTIFICADOR_REGISTRO    ruta del registro de la tarea; si pasa de 1 MB, al inicio se
#                           conservan sus últimas 2000 líneas (se trunca en el lugar).
#   NOTIFICADOR_ESPERA_RED  segundos entre las consultas a origin al esperar la red (30).
#
# Sale con 0 si todo terminó y con un código distinto de 0 (y un mensaje) si algo falló;
# ante cualquier falla antes de subir, no sube nada. Nunca imprime tokens ni la URL del
# remoto. Compatible con bash 3.2 (macOS). Pensado para la tarea semanal que instala
# scripts/instalar_tarea_local.sh.

PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:$PATH"
export PATH
# Sin preguntas interactivas de git (bajo launchd no hay quien responda).
GIT_TERMINAL_PROMPT=0
export GIT_TERMINAL_PROMPT

registrar() {
  printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*"
}

fallar() {
  # $1 mensaje, $2 código de salida (por defecto 1)
  registrar "ERROR: $1" >&2
  registrar "Sincronización interrumpida." >&2
  exit "${2:-1}"
}

sembrar=0
publicar=1
while [ $# -gt 0 ]; do
  case "$1" in
    --sembrar) sembrar=1 ;;
    --sin-publicar) publicar=0 ;;
    -h|--help) sed -n '2,7p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Opción desconocida: $1" >&2; sed -n '2,7p' "$0" | sed 's/^# \{0,1\}//' >&2; exit 2 ;;
  esac
  shift
done

# ------------------------------------------------------------- registro acotado
# Si el registro de la tarea pasa de 1 MB, se conservan sus últimas 2000 líneas. Se trunca
# en el lugar (mismo inodo): launchd lo mantiene abierto en modo de agregar.
if [ -n "${NOTIFICADOR_REGISTRO:-}" ] && [ -f "$NOTIFICADOR_REGISTRO" ]; then
  tamano=$(wc -c < "$NOTIFICADOR_REGISTRO" 2>/dev/null | tr -d '[:space:]')
  case "$tamano" in
    ''|*[!0-9]*) tamano=0 ;;
  esac
  if [ "$tamano" -gt 1048576 ]; then
    tmp_registro=$(mktemp 2>/dev/null || mktemp -t sincronizar)
    if [ -n "$tmp_registro" ] \
        && tail -n 2000 "$NOTIFICADOR_REGISTRO" > "$tmp_registro" \
        && cat "$tmp_registro" > "$NOTIFICADOR_REGISTRO"; then
      registrar "Registro recortado a sus últimas 2000 líneas (pasaba de 1 MB)."
    else
      registrar "Aviso: no se pudo recortar el registro; se sigue igual." >&2
    fi
    [ -n "$tmp_registro" ] && rm -f "$tmp_registro"
  fi
fi

# ------------------------------------------------------------------ raíz del repositorio
dir_script=$(cd "$(dirname "$0")" && pwd -P) || { echo "No se pudo ubicar el script." >&2; exit 1; }
raiz=$(cd "$dir_script/.." && pwd -P) || { echo "No se pudo ubicar la raíz del repositorio." >&2; exit 1; }
cd "$raiz" || { echo "No se pudo entrar a la raíz del repositorio." >&2; exit 1; }

BASE="data/notificador.db"
CERROJO="data/.sincronizar.lock"
TMP_TRAER=""
TMP_SUBIR=""
TMP_BASE=""
tengo_cerrojo=0
sha_estado=""
url_origin=""
url_origin_sin_cred=""
base_anterior_guardada=0
# Código con que ciclo() avisa que el push se rechazó porque la rama cambió.
RECHAZO_LEASE=10

limpiar() {
  [ -n "$TMP_TRAER" ] && [ -d "$TMP_TRAER" ] && rm -rf "$TMP_TRAER"
  [ -n "$TMP_SUBIR" ] && [ -d "$TMP_SUBIR" ] && rm -rf "$TMP_SUBIR"
  [ -n "$TMP_BASE" ] && [ -f "$TMP_BASE" ] && rm -f "$TMP_BASE"
  # El cerrojo se borra solo si sigue siendo de este proceso (o si falló al escribir el PID).
  if [ "$tengo_cerrojo" -eq 1 ]; then
    case "$(cat "$CERROJO/pid" 2>/dev/null)" in
      "$$"|'') rm -rf "$CERROJO" ;;
    esac
  fi
  return 0
}
trap limpiar EXIT
trap 'fallar "interrumpido por una señal." 130' INT TERM

# Muestra la salida de git sin la URL de origin ni credenciales incrustadas en URLs.
# Primero quita las credenciales (git suele imprimir la URL ya sin ellas) y después
# reemplaza la URL por <origin>, tanto con credenciales como sin ellas.
filtrar_git() {
  local linea
  sed -E 's#([A-Za-z][A-Za-z0-9+.-]*://)[^/@[:space:]]*@#\1#g' | while IFS= read -r linea || [ -n "$linea" ]; do
    if [ -n "$url_origin" ]; then
      linea="${linea//"$url_origin"/<origin>}"
    fi
    if [ -n "$url_origin_sin_cred" ]; then
      linea="${linea//"$url_origin_sin_cred"/<origin>}"
    fi
    printf '%s\n' "$linea"
  done
}

# git con las credenciales de gh y sin otros ayudantes de credenciales.
git_gh() {
  git -c credential.helper= -c credential.helper='!gh auth git-credential' "$@"
}

nuevo_tmp() {
  mktemp -d 2>/dev/null || mktemp -d -t sincronizar
}

registrar "Inicio de la sincronización$( [ "$sembrar" -eq 1 ] && printf ' (--sembrar)')$( [ "$publicar" -eq 0 ] && printf ' (--sin-publicar)')."

# gh se usa siempre: da las credenciales de git y dispara el workflow.
for herramienta in git uv sqlite3 gh; do
  command -v "$herramienta" >/dev/null 2>&1 || fallar "no se encontró '$herramienta' en el PATH."
done
git rev-parse --git-dir >/dev/null 2>&1 || fallar "la carpeta del script no está dentro de un repositorio git."
[ -x scripts/auditar_secretos.sh ] || fallar "falta scripts/auditar_secretos.sh (o no es ejecutable)."

# ------------------------------------------------------------------ cerrojo con dueño
mkdir -p data || fallar "no se pudo crear la carpeta data/."

# Devuelve 0 si el cerrojo actual está abandonado: su PID no está vivo (o no es una
# sincronización), no tiene PID o tiene más de 6 horas.
cerrojo_abandonado() {
  local pid comando
  [ -d "$CERROJO" ] || return 0
  if [ -n "$(find "$CERROJO" -maxdepth 0 -mmin +360 2>/dev/null)" ]; then
    registrar "El cerrojo tiene más de 6 horas."
    return 0
  fi
  pid=$(cat "$CERROJO/pid" 2>/dev/null)
  if [ -z "$pid" ]; then
    # Otro proceso pudo crear la carpeta y estar por escribir su PID.
    sleep 2
    pid=$(cat "$CERROJO/pid" 2>/dev/null)
  fi
  case "$pid" in
    ''|*[!0-9]*) registrar "El cerrojo no tiene un PID válido."; return 0 ;;
  esac
  [ "$pid" = "$$" ] && return 0
  if ! kill -0 "$pid" 2>/dev/null; then
    registrar "El proceso dueño del cerrojo (PID $pid) ya no existe."
    return 0
  fi
  # PID reutilizado por otro programa (por ejemplo, tras reiniciar el equipo).
  comando=$(ps -ww -p "$pid" -o command= 2>/dev/null)
  case "$comando" in
    *sincronizar*) return 1 ;;
    '') return 1 ;;
    *) registrar "El PID $pid del cerrojo es de otro programa."; return 0 ;;
  esac
}

tomar_cerrojo() {
  if mkdir "$CERROJO" 2>/dev/null; then
    tengo_cerrojo=1
    printf '%s\n' "$$" > "$CERROJO/pid" || fallar "no se pudo escribir el PID en $CERROJO/pid."
    return 0
  fi
  return 1
}

if ! tomar_cerrojo; then
  if cerrojo_abandonado; then
    registrar "Se borra el cerrojo abandonado $CERROJO y se reintenta."
    rm -rf "$CERROJO"
    tomar_cerrojo \
      || fallar "no se pudo tomar el cerrojo tras borrar el abandonado; si no hay otra sincronización en curso, borre la carpeta data/.sincronizar.lock (rm -r)."
  else
    fallar "ya hay otra sincronización en curso (PID $(cat "$CERROJO/pid" 2>/dev/null)); si no es así, borre la carpeta data/.sincronizar.lock (rm -r)."
  fi
fi

# ----------------------------------------------------------------------- origin
# URL de origin (puede traer credenciales incrustadas: nunca se imprime).
url_origin=$(git remote get-url origin 2>/dev/null) || fallar "el repositorio no tiene un remoto 'origin'."
[ -n "$url_origin" ] || fallar "el remoto 'origin' no tiene URL."
# La misma URL sin credenciales, que es como git la muestra en sus errores.
url_origin_sin_cred=$(printf '%s' "$url_origin" | sed -E 's#^([A-Za-z][A-Za-z0-9+.-]*://)[^/@]*@#\1#')
# owner/repo a partir de la URL (https://host/owner/repo(.git) o git@host:owner/repo(.git)).
repo_gh=$(printf '%s\n' "$url_origin" | sed -E -e 's#\.git/?$##' -e 's#/$##' -e 's#^.*[:/]([^/:]+/[^/:]+)$#\1#')
case "$repo_gh" in
  */*) ;;
  *) fallar "no se pudo deducir owner/repo de la URL de origin." ;;
esac
registrar "Repositorio: $repo_gh"

# Consulta la rama estado en origin. Deja en sha_remoto su commit (vacío si no existe) y
# devuelve 0 (existe), 2 (no existe) u otro código (sin red o sin acceso); el error de git
# queda en $1.
consultar_estado() {
  local error="$1" salida cod
  sha_remoto=""
  salida=$(git_gh ls-remote --exit-code --heads "$url_origin" refs/heads/estado 2>"$error")
  cod=$?
  if [ "$cod" -eq 0 ]; then
    sha_remoto=$(printf '%s\n' "$salida" | awk '$2 == "refs/heads/estado" { print $1; exit }')
    if [ -z "$sha_remoto" ]; then
      echo "respuesta inesperada de git ls-remote" > "$error"
      return 1
    fi
  fi
  return "$cod"
}

# ------------------------------------------------------------------ esperar la red
espera_red="${NOTIFICADOR_ESPERA_RED:-30}"
case "$espera_red" in
  ''|*[!0-9]*) espera_red=30 ;;
esac
TMP_TRAER=$(nuevo_tmp) || fallar "no se pudo crear un directorio temporal."
intento=1
while :; do
  consultar_estado "$TMP_TRAER/ls-remote.err"
  cod=$?
  if [ "$cod" -eq 0 ] || [ "$cod" -eq 2 ]; then
    break
  fi
  if [ "$intento" -ge 6 ]; then
    filtrar_git < "$TMP_TRAER/ls-remote.err" >&2
    fallar "no se pudo consultar origin tras 6 intentos (¿sin red o sin acceso?); no se sube nada."
  fi
  registrar "Sin respuesta de origin (intento $intento de 6, código $cod); reintento en $espera_red s."
  sleep "$espera_red"
  intento=$((intento + 1))
done
if [ "$cod" -eq 0 ]; then
  registrar "origin responde; la rama estado está en ${sha_remoto:0:7}."
else
  registrar "origin responde; la rama estado todavía no existe."
fi
rm -rf "$TMP_TRAER"
TMP_TRAER=""

# ------------------------------------------------------------------ pasos de un ciclo
# 1. Traer la base compartida (o, con --sembrar, solo anotar la versión actual de la rama).
traer_base() {
  local error cod
  if [ "$sembrar" -eq 1 ]; then
    registrar "Paso 1: --sembrar: se usa la base local sin traer la rama estado."
    TMP_TRAER=$(nuevo_tmp) || fallar "no se pudo crear un directorio temporal."
    consultar_estado "$TMP_TRAER/ls-remote.err"
    cod=$?
    case "$cod" in
      0|2) sha_estado="$sha_remoto" ;;
      *) filtrar_git < "$TMP_TRAER/ls-remote.err" >&2
         fallar "no se pudo consultar la rama estado (código $cod); no se sube nada." ;;
    esac
    rm -rf "$TMP_TRAER"
    TMP_TRAER=""
    return 0
  fi

  registrar "Paso 1: trayendo la base de la rama estado..."
  # Repositorio temporal: el fetch no toca el repositorio de trabajo (ni lo vuelve superficial).
  TMP_TRAER=$(nuevo_tmp) || fallar "no se pudo crear un directorio temporal."
  git init -q "$TMP_TRAER/repo" || fallar "no se pudo crear un repositorio temporal."
  error="$TMP_TRAER/fetch.err"
  if git_gh -C "$TMP_TRAER/repo" fetch -q --depth=1 "$url_origin" refs/heads/estado 2>"$error"; then
    sha_estado=$(git -C "$TMP_TRAER/repo" rev-parse --verify -q FETCH_HEAD) \
      || fallar "no se pudo leer el commit traído de la rama estado."
    TMP_BASE=$(mktemp "data/notificador.db.XXXXXX") || fallar "no se pudo crear un archivo temporal en data/."
    git -C "$TMP_TRAER/repo" show FETCH_HEAD:notificador.db > "$TMP_BASE" \
      || fallar "la rama estado no contiene notificador.db; no se modificó la base local."
    [ -s "$TMP_BASE" ] || fallar "la base de la rama estado está vacía; no se modificó la base local."
    if [ -f "$BASE" ] && [ "$base_anterior_guardada" -eq 0 ]; then
      cp -p "$BASE" "$BASE.anterior" || fallar "no se pudo guardar la base anterior."
      base_anterior_guardada=1
      registrar "Base local anterior guardada como $BASE.anterior."
    fi
    # Un journal huérfano se aplicaría sobre la base nueva: se aparta.
    for sufijo in -journal -wal -shm; do
      if [ -e "$BASE$sufijo" ]; then
        mv -f "$BASE$sufijo" "$BASE$sufijo.anterior" || fallar "no se pudo apartar $BASE$sufijo."
        registrar "Archivo huérfano $BASE$sufijo apartado como $BASE$sufijo.anterior."
      fi
    done
    mv -f "$TMP_BASE" "$BASE" || fallar "no se pudo reemplazar la base local."
    TMP_BASE=""
    registrar "Base reemplazada por la de la rama estado (${sha_estado:0:7})."
  else
    # Solo se sigue con la base local si la rama no existe; ante otra falla (red,
    # permisos) no se sigue, para no pisar la base compartida con una vieja.
    consultar_estado "$TMP_TRAER/ls-remote.err"
    cod=$?
    if [ "$cod" -eq 2 ]; then
      sha_estado=""
      registrar "La rama estado todavía no existe: se sigue con la base local."
    else
      filtrar_git < "$error" >&2
      fallar "no se pudo traer la rama estado (¿sin red o sin acceso?); no se sube nada."
    fi
  fi
  rm -rf "$TMP_TRAER"
  TMP_TRAER=""
  return 0
}

# 2. Actualizar la base.
actualizar_base() {
  local cod
  registrar "Paso 2: corriendo notificador update --force (Telegram diferido)..."
  if [ ! -t 1 ]; then
    # Salida a un registro: tablas anchas y sin colores.
    COLUMNS="${COLUMNS:-140}"
    NO_COLOR="${NO_COLOR:-1}"
    export COLUMNS NO_COLOR
  fi
  DB_PATH="$BASE" TELEGRAM_DIFERIR=true uv run --frozen notificador update --force
  cod=$?
  if [ "$cod" -ne 0 ]; then
    fallar "notificador update terminó con código $cod; no se sube nada." "$cod"
  fi
  [ -s "$BASE" ] || fallar "no existe $BASE después de la actualización; no se sube nada."
  registrar "Actualización terminada."
}

# Un partido repetido no llega a la base compartida: desde ahí saldría dos veces publicado.
comprobar_repetidos() {
  local cod
  registrar "Paso 2: comprobando que no haya partidos repetidos..."
  DB_PATH="$BASE" uv run --frozen notificador duplicates
  cod=$?
  if [ "$cod" -ne 0 ]; then
    fallar "notificador duplicates terminó con código $cod (6 = partidos repetidos); no se sube nada." "$cod"
  fi
}

# 3. Una sola copia compactada: se audita y es la que se sube.
auditar_copia() {
  local destino comilla
  registrar "Paso 3: auditando la base antes de subirla..."
  TMP_SUBIR=$(nuevo_tmp) || fallar "no se pudo crear un directorio temporal."
  destino="$TMP_SUBIR/notificador.db"
  comilla="'"
  sqlite3 "$BASE" "VACUUM INTO '${destino//$comilla/$comilla$comilla}'" \
    || fallar "no se pudo copiar la base con sqlite3 (VACUUM INTO); no se sube nada."
  [ -s "$destino" ] || fallar "la copia compactada de la base está vacía; no se sube nada."
  sqlite3 "$destino" .dump > "$TMP_SUBIR/notificador.sql" \
    || fallar "no se pudo volcar la copia de la base con sqlite3; no se sube nada."
  echo "Rama de estado: base SQLite del notificador; cada sincronización la reemplaza." > "$TMP_SUBIR/README.md"
  # Se corre desde la raíz para que la auditoría tome también los valores del .env local.
  if ! scripts/auditar_secretos.sh --dir "$TMP_SUBIR"; then
    fallar "LA AUDITORÍA DE SECRETOS ENCONTRÓ PROBLEMAS EN LA BASE: no se subió nada. Revise los hallazgos de arriba."
  fi
  registrar "Auditoría en verde."
}

# 4. Subir la copia auditada. Devuelve 0 si subió y $RECHAZO_LEASE si la rama cambió.
subir_copia() {
  local salida cod
  registrar "Paso 4: subiendo la base a la rama estado..."
  (
    cd "$TMP_SUBIR" || exit 1
    # -f: un .gitignore global del usuario (core.excludesfile) puede ignorar *.db.
    git init -q -b estado \
      && git add -f notificador.db README.md \
      && git -c user.name="notificador-estadios (tarea local)" \
             -c user.email="tarea-local@notificador-estadios.invalid" \
             -c commit.gpgsign=false \
             commit -q -m "Estado de la sincronización local del $(date '+%Y-%m-%d')"
  ) || fallar "no se pudo preparar el commit de la rama estado."
  # Con el lease, el push solo reemplaza la rama si sigue en la versión que se trajo
  # (valor vacío: la rama no debe existir).
  salida=$(cd "$TMP_SUBIR" && git_gh push -q --force-with-lease="refs/heads/estado:${sha_estado}" \
    "$url_origin" HEAD:refs/heads/estado 2>&1)
  cod=$?
  if [ -n "$salida" ]; then
    printf '%s\n' "$salida" | filtrar_git
  fi
  if [ "$cod" -ne 0 ]; then
    case "$salida" in
      *"stale info"*) return "$RECHAZO_LEASE" ;;
    esac
    fallar "git push a la rama estado falló (código $cod). ¿Está iniciada la sesión de gh (gh auth status)?"
  fi
  registrar "Base subida a la rama estado."
  rm -rf "$TMP_SUBIR"
  TMP_SUBIR=""
  return 0
}

ciclo() {
  traer_base
  actualizar_base
  comprobar_repetidos
  auditar_copia
  subir_copia
}

ciclo
cod=$?
if [ "$cod" -eq "$RECHAZO_LEASE" ]; then
  registrar "La rama estado cambió desde que se trajo (otro escritor subió una base): no se pisa; se repite el ciclo una vez."
  rm -rf "$TMP_SUBIR"
  TMP_SUBIR=""
  ciclo
  cod=$?
  if [ "$cod" -eq "$RECHAZO_LEASE" ]; then
    fallar "la rama estado volvió a cambiar durante la sincronización: no se subió nada para no pisar la otra base. Vuelva a intentarlo más tarde."
  fi
fi
[ "$cod" -eq 0 ] || fallar "la subida terminó con un código inesperado ($cod)."

# ------------------------------------------------------------------- 5. publicar
if [ "$publicar" -eq 1 ]; then
  registrar "Paso 5: disparando el workflow actualizar.yml en $repo_gh..."
  gh workflow run actualizar.yml -R "$repo_gh" \
    || fallar "no se pudo disparar el workflow (la base ya quedó subida; la próxima corrida de GitHub la publicará)."
  registrar "Workflow disparado: GitHub publicará el calendario en unos minutos."
else
  registrar "Paso 5: --sin-publicar: no se dispara el workflow."
fi

registrar "Sincronización terminada."
exit 0
