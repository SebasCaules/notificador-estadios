#!/usr/bin/env bash
# Auditoría de secretos antes de publicar en un repositorio abierto.
#
# Uso (desde cualquier carpeta dentro del repositorio):
#   scripts/auditar_secretos.sh                    revisa los archivos de HEAD
#   scripts/auditar_secretos.sh --arbol <rev>      revisa los archivos de ese commit
#   scripts/auditar_secretos.sh --historial <rango>  revisa lo agregado en ese rango
#                                                  (por ejemplo origin/main..HEAD, o una
#                                                  sola ref para todo su historial)
#   scripts/auditar_secretos.sh --dir <carpeta>    revisa una carpeta cualquiera
#   scripts/auditar_secretos.sh --autotest         se prueba a sí mismo
#
# Qué busca:
#   1. Secretos con formato conocido (GitHub, AWS, Slack, bot de Telegram, Google,
#      claves sk-, JWT y cabeceras de claves privadas).
#   2. Archivos que no deben publicarse (.env y .env.* salvo .env.example, claves,
#      credenciales, data/, .workforce/, .claude/, tests/fixtures/). Solo en --arbol y
#      --historial, además: bases SQLite y sus restos (*.db, *.sqlite, *.sqlite3,
#      *.db-journal, *.db-wal, *.db-shm) y copias *.anterior. --dir no los marca
#      porque se usa justamente para auditar una base antes de subirla.
#   3. Valores del .env local cuyo nombre contiene TOKEN, KEY, SECRET, PASSWORD o
#      CHAT_ID (se buscan como texto literal).
#   4. Datos del equipo local calculados al ejecutar: carpeta personal, carpeta
#      temporal privada del sistema y nombres del equipo (hostname corto y completo,
#      con y sin .local; en macOS también LocalHostName y ComputerName; sin distinguir
#      mayúsculas; solo los de 4 caracteres o más).
#
# Los archivos binarios (por ejemplo una base SQLite) también se revisan: los valores
# literales se buscan en los bytes crudos y los patrones sobre su texto imprimible, así
# que aparecen filas sobrescritas, espacio libre de las páginas y BLOB. Los valores
# literales se buscan además sobre una copia normalizada del texto en la que las barras
# escapadas (\/, /, \x2f, &#47;, &#x2f;, &sol;, %2f) pasan a ser "/". En --dir se
# omite la caché de Python (__pycache__/ y *.pyc, que guarda rutas absolutas y nunca se
# publica); en --arbol e --historial se revisa como cualquier otro archivo.
#
# Las rutas se leen sin las comillas ni los escapes que git agrega a los nombres raros,
# las reglas de ruta no distinguen mayúsculas, --historial revisa también los commits
# de merge y los valores se buscan solo en el contenido (los nombres de archivo, aparte).
#
# Salida: 0 sin hallazgos, 1 con hallazgos (lista archivo:línea, o "(binario)", y solo
# el comienzo de cada hallazgo: nunca un valor entero; si un nombre de archivo contiene
# un valor, se muestra recortado con "…"), 2 ante un error de uso.
#
# Este archivo se publica: no contiene ningún valor real. Los patrones son expresiones
# regulares que no coinciden con su propio texto y los valores falsos del autotest se
# arman al ejecutar. Compatible con bash 3.2 (macOS) y con Linux.

LC_ALL=C
export LC_ALL

TAB=$(printf '\t')
SCRIPT_PATH="$0"
case "$SCRIPT_PATH" in
  /*) ;;
  *) SCRIPT_PATH="$(pwd)/$SCRIPT_PATH" ;;
esac

TMP_TRABAJO=""
HALLAZGOS=0
NUM_BIN=0

limpiar() {
  if [ -n "$TMP_TRABAJO" ] && [ -d "$TMP_TRABAJO" ]; then
    rm -rf "$TMP_TRABAJO"
  fi
}
trap limpiar EXIT
trap 'exit 2' INT TERM

error() {
  printf 'auditar_secretos: %s\n' "$1" >&2
  exit 2
}

uso() {
  sed -n '3,11p' "$SCRIPT_PATH" | sed 's/^# \{0,1\}//'
}

minusculas() {
  printf '%s' "$1" | tr '[:upper:]' '[:lower:]'
}

# --------------------------------------------------------------------------- patrones
# Expresiones regulares extendidas (POSIX ERE, válidas para grep -E en macOS y Linux).
# Ninguna coincide con el texto de este archivo: después de cada prefijo viene un
# corchete o una llave, que no pertenece a la clase de caracteres exigida.
TIPOS=()
PATRONES=()
agregar_patron() {
  TIPOS[${#TIPOS[@]}]="$1"
  PATRONES[${#PATRONES[@]}]="$2"
}
agregar_patron "token de GitHub"        '(ghp|gho|ghs|ghu|ghr)_[A-Za-z0-9]{36}'
agregar_patron "token de GitHub"        'github_pat_[A-Za-z0-9_]{22,}'
agregar_patron "clave de AWS"           '(AKIA|ASIA)[0-9A-Z]{16}'
agregar_patron "token de Slack"         'xox[abeposr]-[A-Za-z0-9-]{10,}'
agregar_patron "token de bot de Telegram" '(^|[^0-9])[0-9]{8,10}:[A-Za-z0-9_-]{35}'
agregar_patron "clave de Google"        'AIza[0-9A-Za-z_-]{35}'
agregar_patron "clave sk-"              '(^|[^A-Za-z0-9_-])sk-[A-Za-z0-9_-]{20,}'
agregar_patron "JWT"                    'eyJ[A-Za-z0-9_-]{8,}[.]eyJ[A-Za-z0-9_-]{8,}[.][A-Za-z0-9_-]{8,}'
agregar_patron "clave privada"          '-{5}BEGIN[A-Z ]*PRIVATE KEY-{5}'
# Todos los patrones en una sola expresión (para un primer filtro rápido).
PATRON_UNIDO=""
for _p in "${PATRONES[@]}"; do PATRON_UNIDO="${PATRON_UNIDO:+$PATRON_UNIDO|}($_p)"; done
unset _p

# Función de awk: reemplaza los caracteres de control de una ruta por "?".
AWK_SANEAR='
  function sanear(s,   r, i, ch) {
    r = ""
    for (i = 1; i <= length(s); i++) {
      ch = substr(s, i, 1)
      if (ch < " " || ch == "\177") ch = "?"
      r = r ch
    }
    return r
  }'

# Rutas que no deben publicarse (ERE sobre la ruta relativa a la raíz revisada).
# Alcance: "todos" = todos los modos; "git" = solo --arbol y --historial.
# Excepción: ERE de rutas que esa regla (y solo esa) deja pasar ("" = ninguna).
RUTA_TIPOS=()
RUTA_PATRONES=()
RUTA_ALCANCES=()
RUTA_EXCEPCIONES=()
agregar_ruta() {
  RUTA_TIPOS[${#RUTA_TIPOS[@]}]="$1"
  RUTA_PATRONES[${#RUTA_PATRONES[@]}]="$2"
  RUTA_ALCANCES[${#RUTA_ALCANCES[@]}]="$3"
  RUTA_EXCEPCIONES[${#RUTA_EXCEPCIONES[@]}]="$4"
}
agregar_ruta "archivo .env"            '(^|/)[.]env$'                         todos ''
agregar_ruta "archivo .env"            '(^|/)[.]env[.][^/]+$'                 todos '(^|/)[.]env[.]example$'
agregar_ruta "certificado o clave"     '[.](pem|key|p12|pfx)$'                todos ''
agregar_ruta "clave SSH"               '(^|/)id_(rsa|dsa|ecdsa|ed25519)[^/]*$' todos ''
agregar_ruta "archivo .netrc"          '(^|/)[.]netrc$'                       todos ''
agregar_ruta "credenciales"            '(^|/)credentials[^/]*$'               todos ''
agregar_ruta "carpeta data/"           '^data/'                               todos ''
agregar_ruta "carpeta .workforce/"     '(^|/)[.]workforce/'                   todos ''
agregar_ruta "carpeta .claude/"        '(^|/)[.]claude/'                      todos ''
agregar_ruta "fixtures de terceros"    '^tests/fixtures/'                     todos ''
agregar_ruta "base SQLite"             '[.](db|sqlite|sqlite3)$'              git   ''
agregar_ruta "resto de una base SQLite" '[.](db|sqlite|sqlite3)-(journal|wal|shm)$' git ''
agregar_ruta "copia .anterior"         '[.]anterior$'                         git   ''

# --------------------------------------------------------------- valores literales
# Modo "i": se busca sin distinguir mayúsculas (nombres del equipo).
LIT_TIPOS=()
LIT_VALORES=()
LIT_MODOS=()
agregar_literal() {
  LIT_TIPOS[${#LIT_TIPOS[@]}]="$1"
  LIT_VALORES[${#LIT_VALORES[@]}]="$2"
  LIT_MODOS[${#LIT_MODOS[@]}]="${3:-}"
}

raiz_repo() {
  git rev-parse --show-toplevel 2>/dev/null || pwd
}

# Lee el .env local y registra los valores sensibles como literales a buscar.
cargar_env() {
  local archivo="$1" linea nombre valor mayus
  [ -f "$archivo" ] || return 0
  while IFS= read -r linea || [ -n "$linea" ]; do
    linea="${linea%$'\r'}"
    case "$linea" in
      *=*) ;;
      *) continue ;;
    esac
    linea="${linea#"${linea%%[![:space:]]*}"}"
    case "$linea" in
      export\ *) linea="${linea#export }"; linea="${linea#"${linea%%[![:space:]]*}"}" ;;
    esac
    nombre="${linea%%=*}"
    case "$nombre" in
      ''|[0-9]*|*[!A-Za-z0-9_]*) continue ;;
    esac
    valor="${linea#*=}"
    valor="${valor#"${valor%%[![:space:]]*}"}"
    case "$valor" in
      \"*) valor="${valor#\"}"; valor="${valor%%\"*}" ;;
      \'*) valor="${valor#\'}"; valor="${valor%%\'*}" ;;
      *) valor="${valor%%[[:space:]]#*}"; valor="${valor%"${valor##*[![:space:]]}"}" ;;
    esac
    [ -n "$valor" ] || continue
    mayus=$(printf '%s' "$nombre" | tr '[:lower:]' '[:upper:]')
    case "$mayus" in
      *TOKEN*|*KEY*|*SECRET*|*PASSWORD*|*CHAT_ID*) ;;
      *) continue ;;
    esac
    if [ "${#valor}" -lt 6 ]; then
      printf 'aviso: el valor de %s en .env tiene menos de 6 caracteres; no se busca literal.\n' "$nombre" >&2
      continue
    fi
    agregar_literal "valor de .env ($nombre)" "$valor"
  done < "$archivo"
}

# Candidatos a nombre del equipo (se filtran en registrar_nombres_equipo).
NOMBRES_EQUIPO=()
candidato_equipo() {
  local v="$1" baja i
  v="${v%$'\r'}"
  v="${v#"${v%%[![:space:]]*}"}"
  v="${v%"${v##*[![:space:]]}"}"
  [ "${#v}" -ge 4 ] || return 0
  case "$v" in
    *[A-Za-z]*) ;;
    *) return 0 ;;
  esac
  baja=$(minusculas "$v")
  case "$baja" in
    localhost|localhost.local|localhost.localdomain) return 0 ;;
  esac
  i=0
  while [ "$i" -lt "${#NOMBRES_EQUIPO[@]}" ]; do
    [ "$(minusculas "${NOMBRES_EQUIPO[$i]}")" = "$baja" ] && return 0
    i=$((i + 1))
  done
  NOMBRES_EQUIPO[${#NOMBRES_EQUIPO[@]}]="$v"
}

# Registra los candidatos; omite los que ya contienen a otro más corto (sería redundante).
registrar_nombres_equipo() {
  local i j vi vj
  i=0
  while [ "$i" -lt "${#NOMBRES_EQUIPO[@]}" ]; do
    vi=$(minusculas "${NOMBRES_EQUIPO[$i]}")
    j=0
    while [ "$j" -lt "${#NOMBRES_EQUIPO[@]}" ]; do
      if [ "$j" -ne "$i" ]; then
        vj=$(minusculas "${NOMBRES_EQUIPO[$j]}")
        case "$vi" in
          *"$vj"*) [ "${#vj}" -lt "${#vi}" ] && break ;;
        esac
      fi
      j=$((j + 1))
    done
    if [ "$j" -ge "${#NOMBRES_EQUIPO[@]}" ]; then
      agregar_literal "nombre del equipo" "${NOMBRES_EQUIPO[$i]}" i
    fi
    i=$((i + 1))
  done
}

# Datos del equipo local. Se calculan aquí: nunca se escriben en ningún archivo.
cargar_equipo() {
  local casa temporal corto completo
  casa="${HOME%/}"
  case "$casa" in
    ''|/|/root|/tmp|/home) ;;
    *) agregar_literal "ruta de la carpeta personal" "$casa" ;;
  esac

  temporal="${TMPDIR:-}"
  if [ -z "$temporal" ] && command -v getconf >/dev/null 2>&1; then
    temporal=$(getconf DARWIN_USER_TEMP_DIR 2>/dev/null || true)
  fi
  while [ "${temporal%/}" != "$temporal" ]; do temporal="${temporal%/}"; done
  temporal="${temporal#/private}"
  case "$temporal" in
    */T|*/C) temporal="${temporal%/?}" ;;
  esac
  case "$temporal" in
    ''|/tmp|/var/tmp|/private/tmp|/dev/shm) ;;
    "$casa"*) ;;
    *) agregar_literal "ruta temporal privada del sistema" "$temporal" ;;
  esac

  corto=$(hostname -s 2>/dev/null || true)
  completo=$(hostname 2>/dev/null || true)
  candidato_equipo "$corto"
  candidato_equipo "$completo"
  candidato_equipo "${completo%.local}"
  candidato_equipo "${corto%.local}"
  if [ "$(uname -s 2>/dev/null)" = "Darwin" ] && command -v scutil >/dev/null 2>&1; then
    candidato_equipo "$(scutil --get LocalHostName 2>/dev/null || true)"
    candidato_equipo "$(scutil --get ComputerName 2>/dev/null || true)"
  fi
  registrar_nombres_equipo
}

# ---------------------------------------------------------------------- informes
recortar() {
  # Primeros 6 caracteres de un hallazgo, sin el separador inicial de los patrones.
  local m="$1"
  case "$m" in
    [!A-Za-z0-9-]*) m="${m#?}" ;;
  esac
  printf '%s' "${m:0:6}"
}

prefijo_seguro() {
  # Comienzo de un valor literal: hasta 6 caracteres y nunca el valor entero
  # (en valores cortos se muestran como mucho largo - 3).
  local v="$1" n=6
  if [ $(( ${#v} - 3 )) -lt "$n" ]; then n=$(( ${#v} - 3 )); fi
  [ "$n" -ge 1 ] || n=1
  printf '%s' "${v:0:$n}"
}

# Ubicación apta para imprimir: los caracteres de control pasan a "?" y todo valor
# literal o secreto que aparezca en ella (por ejemplo en el nombre de un archivo) se
# reemplaza por su comienzo seguido de "…".
ocultar_ubicacion() {
  local s="$1" i val rep lval low pre n vuelta re m
  s="${s//[[:cntrl:]]/?}"
  if [ -s "$TMP_TRABAJO/literales" ] \
     && printf '%s\n' "$s" | grep -a -q -i -F -f "$TMP_TRABAJO/literales" 2>/dev/null; then
    i=0
    while [ "$i" -lt "${#LIT_VALORES[@]}" ]; do
      val="${LIT_VALORES[$i]}"
      rep="$(prefijo_seguro "$val")…"
      if [ "${LIT_MODOS[$i]}" = "i" ]; then
        lval=$(minusculas "$val")
        vuelta=0
        while [ "$vuelta" -lt 50 ]; do
          low=$(minusculas "$s")
          case "$low" in
            *"$lval"*) ;;
            *) break ;;
          esac
          pre="${low%%"$lval"*}"
          n=${#pre}
          s="${s:0:$n}$rep${s:$((n + ${#val}))}"
          vuelta=$((vuelta + 1))
        done
      else
        s="${s//"$val"/$rep}"
      fi
      i=$((i + 1))
    done
  fi
  if printf '%s\n' "$s" | grep -a -q -E -e "$PATRON_UNIDO" 2>/dev/null; then
    i=0
    while [ "$i" -lt "${#PATRONES[@]}" ]; do
      re="${PATRONES[$i]}"
      vuelta=0
      while [ "$vuelta" -lt 50 ]; do
        m=$(printf '%s\n' "$s" | grep -a -o -E -e "$re" 2>/dev/null | head -n 1)
        [ -n "$m" ] || break
        s="${s//"$m"/$(recortar "$m")…}"
        vuelta=$((vuelta + 1))
      done
      i=$((i + 1))
    done
  fi
  # Una forma escapada (por ejemplo %2F en lugar de "/") que siga mostrando un valor
  # completo: se oculta la ubicación entera.
  if [ -s "$TMP_TRABAJO/literales" ] \
     && printf '%s\n' "$s" | normalizar | grep -a -q -i -F -f "$TMP_TRABAJO/literales" 2>/dev/null; then
    s="(ubicación oculta: contiene un valor sensible)"
  fi
  printf '%s' "$s"
}

informar() {
  # $1 ubicación, $2 tipo, $3 fragmento (ya recortado). No repite un hallazgo idéntico.
  local texto ubic
  ubic=$(ocultar_ubicacion "$1")
  if [ -n "$3" ]; then
    texto=$(printf '%s: %s: %s...' "$ubic" "$2" "$3")
  else
    texto=$(printf '%s: %s' "$ubic" "$2")
  fi
  if [ -n "$TMP_TRABAJO" ]; then
    if grep -q -x -F -e "$texto" "$TMP_TRABAJO/informados" 2>/dev/null; then
      return 0
    fi
    printf '%s\n' "$texto" >> "$TMP_TRABAJO/informados"
  fi
  HALLAZGOS=$((HALLAZGOS + 1))
  printf '%s\n' "$texto"
}

# Copia del texto (archivo o entrada estándar) con las barras escapadas convertidas en "/".
normalizar() {
  sed -e 's|\\/|/|g' \
      -e 's|\\[uU]002[fF]|/|g' \
      -e 's|\\[xX]2[fF]|/|g' \
      -e 's|&#0*47;|/|g' \
      -e 's|&#[xX]0*2[fF];|/|g' \
      -e 's|&sol;|/|g' \
      -e 's|%2[fF]|/|g' \
      "$@"
}

# Agrega a cada línea "n:texto" leída de la entrada su ubicación (línea n del archivo
# de ubicaciones $1): imprime "ubicación<TAB>texto".
ubicar() {
  awk -v t="$TAB" '
    NR == FNR { u[FNR] = $0; next }
    { i = index($0, ":"); n = substr($0, 1, i - 1) + 0; print u[n] t substr($0, i + 1) }' "$1" -
}

# Busca un literal en un archivo (texto o bytes crudos) según su modo.
grep_literal() {
  # $1 modo, $2 valor, resto: opciones y archivo
  local modo="$1" val="$2"
  shift 2
  if [ "$modo" = "i" ]; then
    grep -a -i -F -e "$val" "$@" 2>/dev/null
  else
    grep -a -F -e "$val" "$@" 2>/dev/null
  fi
}

# Registra un archivo binario: sus bytes crudos se revisan con los literales y su texto
# imprimible (tramos de 6 o más caracteres, como strings -n 6) entra al flujo con la
# ubicación "<ruta> (binario)". Se usa tr y no strings para no depender de herramientas
# de desarrollo (en macOS, strings puede no estar instalado).
registrar_binario() {
  # $1 ubicación, $2 archivo en disco, $3 flujo
  local ubic="$1 (binario)" archivo="$2"
  printf '%s\t%s\n' "$ubic" "$archivo" >> "$TMP_TRABAJO/binarios"
  tr -c '\011\040-\176\200-\377' '\n' < "$archivo" 2>/dev/null \
    | grep -a -E -e '.{6,}' \
    | U="$ubic" awk -v t="$TAB" '{ print ENVIRON["U"] t $0 }' >> "$3"
}

# Revisa un flujo con formato "ubicación<TAB>contenido" (una línea por línea de texto)
# y los binarios registrados.
revisar_contenido() {
  local flujo="$1" ubics="$TMP_TRABAJO/ubicaciones" cont="$TMP_TRABAJO/contenido"
  local norm="$TMP_TRABAJO/contenido_normalizado" i re tipo linea ubic m val modo f
  # Los patrones y los literales se buscan solo en el contenido (lo que sigue al primer
  # TAB); la ubicación se recupera por número de línea. Así el nombre de un archivo no
  # marca cada una de sus líneas (los nombres se revisan aparte, en revisar_rutas).
  cut -f1 "$flujo" > "$ubics"
  cut -f2- "$flujo" > "$cont"
  normalizar "$cont" > "$norm"
  : > "$TMP_TRABAJO/binarios.tmp"
  [ -f "$TMP_TRABAJO/binarios" ] && cp "$TMP_TRABAJO/binarios" "$TMP_TRABAJO/binarios.tmp"

  i=0
  while [ "$i" -lt "${#PATRONES[@]}" ]; do
    re="${PATRONES[$i]}"
    tipo="${TIPOS[$i]}"
    while IFS= read -r linea; do
      ubic="${linea%%"$TAB"*}"
      m=$(printf '%s\n' "${linea#*"$TAB"}" | grep -a -o -E -e "$re" 2>/dev/null | head -n 1)
      informar "$ubic" "$tipo" "$(recortar "$m")"
    done < <(grep -a -n -E -e "$re" "$cont" 2>/dev/null | ubicar "$ubics")
    i=$((i + 1))
  done

  i=0
  while [ "$i" -lt "${#LIT_VALORES[@]}" ]; do
    val="${LIT_VALORES[$i]}"
    tipo="${LIT_TIPOS[$i]}"
    modo="${LIT_MODOS[$i]}"
    # Texto tal cual y su copia normalizada.
    for f in "$cont" "$norm"; do
      while IFS= read -r linea; do
        ubic="${linea%%"$TAB"*}"
        informar "$ubic" "$tipo" "$(prefijo_seguro "$val")"
      done < <(grep_literal "$modo" "$val" -n "$f" | ubicar "$ubics")
    done
    # Bytes crudos de cada binario.
    while IFS= read -r linea; do
      ubic="${linea%%"$TAB"*}"
      f="${linea#*"$TAB"}"
      if grep_literal "$modo" "$val" -q "$f"; then
        informar "$ubic" "$tipo" "$(prefijo_seguro "$val")"
      fi
    done < "$TMP_TRABAJO/binarios.tmp"
    i=$((i + 1))
  done
}

# Revisa una lista de rutas, una por línea con el formato "prefijo<TAB>ruta" (el prefijo
# puede estar vacío; en --historial es el commit). Las rutas ya vienen sin caracteres de
# control. Las reglas de ruta no distinguen mayúsculas.
# $2: "git" en --arbol e --historial, "dir" en --dir.
revisar_rutas() {
  local lista="$1" modo="$2" linea pref ruta i exc f re
  awk -v t="$TAB" '{ i = index($0, t); if (i > 1) print substr($0, 1, i - 1) ":" substr($0, i + 1); else print substr($0, i + 1) }' \
    "$lista" > "$lista.ubicaciones"
  cut -f2- "$lista" > "$lista.nombres"
  while IFS= read -r linea; do
    [ -n "$linea" ] || continue
    pref="${linea%%"$TAB"*}"
    ruta="${linea#*"$TAB"}"
    [ -n "$pref" ] && pref="$pref:"
    i=0
    while [ "$i" -lt "${#RUTA_PATRONES[@]}" ]; do
      if [ "${RUTA_ALCANCES[$i]}" = "git" ] && [ "$modo" != "git" ]; then
        i=$((i + 1)); continue
      fi
      if printf '%s\n' "$ruta" | grep -q -i -E -e "${RUTA_PATRONES[$i]}"; then
        exc="${RUTA_EXCEPCIONES[$i]}"
        if [ -z "$exc" ] || ! printf '%s\n' "$ruta" | grep -q -i -E -e "$exc"; then
          informar "$pref$ruta" "no debe publicarse (${RUTA_TIPOS[$i]})" ""
          break
        fi
      fi
      i=$((i + 1))
    done
  done < "$lista"

  # Los valores literales también se buscan en los nombres de archivo (tal cual y
  # normalizados), igual que los patrones de secretos.
  normalizar "$lista.nombres" > "$lista.normalizada"
  i=0
  while [ "$i" -lt "${#LIT_VALORES[@]}" ]; do
    for f in "$lista.nombres" "$lista.normalizada"; do
      while IFS= read -r linea; do
        informar "${linea%%"$TAB"*}" "nombre de archivo con ${LIT_TIPOS[$i]}" "$(prefijo_seguro "${LIT_VALORES[$i]}")"
      done < <(grep_literal "${LIT_MODOS[$i]}" "${LIT_VALORES[$i]}" -n "$f" | ubicar "$lista.ubicaciones")
    done
    i=$((i + 1))
  done
  i=0
  while [ "$i" -lt "${#PATRONES[@]}" ]; do
    re="${PATRONES[$i]}"
    while IFS= read -r linea; do
      informar "${linea%%"$TAB"*}" "nombre de archivo con ${TIPOS[$i]}" \
        "$(recortar "$(printf '%s\n' "${linea#*"$TAB"}" | grep -a -o -E -e "$re" 2>/dev/null | head -n 1)")"
    done < <(grep -a -n -E -e "$re" "$lista.nombres" 2>/dev/null | ubicar "$lista.ubicaciones")
    i=$((i + 1))
  done
}

# ------------------------------------------------------------------------ modos
preparar() {
  TMP_TRABAJO=$(mktemp -d 2>/dev/null || mktemp -d -t auditar) || error "no se pudo crear un directorio temporal"
  : > "$TMP_TRABAJO/informados"
  : > "$TMP_TRABAJO/binarios"
  cargar_env "$(raiz_repo)/.env"
  cargar_equipo
  # Lista de literales (para el filtro rápido de ocultar_ubicacion). Solo vive en el
  # directorio temporal, que se borra al salir.
  : > "$TMP_TRABAJO/literales"
  if [ "${#LIT_VALORES[@]}" -gt 0 ]; then
    printf '%s\n' "${LIT_VALORES[@]}" > "$TMP_TRABAJO/literales"
  fi
}

# Extrae un blob de git a un archivo temporal y lo registra como binario.
registrar_blob() {
  # $1 ubicación, $2 objeto, $3 flujo
  NUM_BIN=$((NUM_BIN + 1))
  local archivo="$TMP_TRABAJO/bin.$NUM_BIN"
  if git cat-file blob "$2" > "$archivo" 2>/dev/null; then
    registrar_binario "$1" "$archivo" "$3"
  else
    informar "$1" "no se pudo leer el contenido para revisarlo" ""
  fi
}

modo_arbol() {
  local rev="$1" sha obj ruta
  git rev-parse --git-dir >/dev/null 2>&1 || error "no es un repositorio git"
  sha=$(git rev-parse --verify --quiet "$rev^{commit}") || error "no existe la revisión: $rev"
  cd "$(git rev-parse --show-toplevel)" || error "no se pudo entrar a la raíz del repositorio"
  preparar
  # Listado separado por NUL: las rutas llegan tal cual, sin comillas ni escapes C
  # (git los agrega a los nombres con comillas, barras invertidas o caracteres de control).
  git ls-tree -r -z "$sha" > "$TMP_TRABAJO/arbol" \
    || error "no se pudo listar el árbol de $rev"
  # git grep -z deja "sha:ruta\0línea\0contenido"; se convierte a "ruta:línea<TAB>contenido".
  git -c core.quotepath=off grep -I -n -z --full-name -e '' "$sha" 2>/dev/null \
    | tr '\000' '\t' \
    | sed -e "s/^$sha://" -e "s/$TAB/:/" > "$TMP_TRABAJO/flujo"
  # Lo que git grep -I no mostró (binarios y archivos vacíos) se revisa como binario.
  # La primera línea (un carácter de control, que ninguna ruta saneada contiene) evita
  # que la lista quede vacía y awk confunda los dos archivos.
  {
    printf '\001\n'
    awk -F"$TAB" "$AWK_SANEAR"'{ u = $1; sub(/:[0-9]+$/, "", u); print sanear(u) }' "$TMP_TRABAJO/flujo" \
      | sort -u
  } > "$TMP_TRABAJO/textos"
  # "modo tipo objeto<TAB>ruta\0" → rutas ("<TAB>ruta") y blobs sin texto ("objeto<TAB>ruta").
  tr '\n\000' '?\n' < "$TMP_TRABAJO/arbol" \
    | RUTAS="$TMP_TRABAJO/rutas" awk -v t="$TAB" "$AWK_SANEAR"'
        NR == FNR { vistos[$0] = 1; next }
        {
          i = index($0, t); meta = substr($0, 1, i - 1); ruta = sanear(substr($0, i + 1))
          split(meta, m, " ")
          print t ruta > ENVIRON["RUTAS"]
          if (m[2] == "blob" && !(ruta in vistos)) print m[3] t ruta
        }' "$TMP_TRABAJO/textos" - > "$TMP_TRABAJO/sin_texto"
  [ -f "$TMP_TRABAJO/rutas" ] || : > "$TMP_TRABAJO/rutas"
  while IFS= read -r linea; do
    obj="${linea%%"$TAB"*}"
    ruta="${linea#*"$TAB"}"
    registrar_blob "$ruta" "$obj" "$TMP_TRABAJO/flujo"
  done < "$TMP_TRABAJO/sin_texto"
  echo "Auditando el árbol de $rev (${sha:0:7})..."
  revisar_rutas "$TMP_TRABAJO/rutas" git
  revisar_contenido "$TMP_TRABAJO/flujo"
}

modo_historial() {
  local rango="$1" linea obj ruta merges
  git rev-parse --git-dir >/dev/null 2>&1 || error "no es un repositorio git"
  git rev-list -n 1 "$rango" -- >/dev/null 2>&1 || error "rango inválido: $rango"
  preparar
  # Los commits de merge también se revisan (lo que el merge trae respecto de su primer
  # padre, que incluye lo agregado al resolverlo). Con un git anterior a 2.31: -m.
  merges="--diff-merges=first-parent"
  git log -n 0 "$merges" "$rango" -- >/dev/null 2>&1 || merges="-m"
  # Una sola pasada por git log -p (los NUL de un texto pasan a espacios, para que awk no
  # corte la línea; los números de línea se conservan). De ella salen:
  #   flujo: líneas agregadas, "commit:ruta:línea<TAB>contenido";
  #   rutas: archivos agregados o modificados, "commit<TAB>ruta";
  #   bin_historial: binarios agregados o modificados, "objeto<TAB>commit:ruta".
  # La ruta se toma de la línea "diff --git", sin las comillas ni los escapes C que git
  # agrega a los nombres con comillas, barras invertidas o caracteres de control.
  : > "$TMP_TRABAJO/rutas"
  : > "$TMP_TRABAJO/bin_historial"
  git -c core.quotepath=off -c log.showRoot=true log -p "$merges" --no-renames --no-color \
      --no-ext-diff --no-textconv --full-index --src-prefix=a/ --dst-prefix=b/ -U0 \
      --format='commit %h' "$rango" -- \
    | tr '\000' ' ' \
    | RUTAS="$TMP_TRABAJO/rutas" BINS="$TMP_TRABAJO/bin_historial" awk -v t="$TAB" "$AWK_SANEAR"'
        function descomillar(s,   r, i, ch) {
          if (substr(s, 1, 1) != "\"") return s
          s = substr(s, 2, length(s) - 2)
          r = ""
          for (i = 1; i <= length(s); i++) {
            ch = substr(s, i, 1)
            if (ch == "\\") {
              i++
              ch = substr(s, i, 1)
              if (ch ~ /[0-7]/) { i += 2; ch = "?" }
              else if (ch != "\"" && ch != "\\") ch = "?"
            }
            r = r ch
          }
          return r
        }
        function cerrar() { if (pend != "") print pend > ENVIRON["RUTAS"]; pend = "" }
        /^commit [0-9a-f]+/ { cerrar(); c = $2; f = ""; h = 0; next }
        /^diff --git / {
          cerrar()
          r = substr($0, 12)
          f = descomillar(substr(r, int((length(r) + 1) / 2) + 1))
          sub(/^b\//, "", f)
          f = sanear(f)
          pend = c t f
          dst = ""
          h = 1
          next
        }
        h && /^deleted file mode/ { pend = ""; f = ""; next }
        h && /^index / { dst = $2; sub(/^.*[.][.]/, "", dst); next }
        h && /^Binary files / {
          if (f != "" && dst != "" && dst !~ /^0+$/) print dst t c ":" f > ENVIRON["BINS"]
          next
        }
        h && /^(---|[+][+][+]) / { next }
        /^@@ / {
          h = 0
          s = $0
          sub(/^@@ -[0-9,]+ [+]/, "", s)
          sub(/[ ,].*$/, "", s)
          n = s + 0
          next
        }
        !h && /^[+]/ { if (f != "") print c ":" f ":" n t substr($0, 2); n++; next }
        END { cerrar() }
      ' > "$TMP_TRABAJO/flujo"
  # Binarios: git log -p no muestra su contenido; se leen por su objeto.
  while IFS= read -r linea; do
    obj="${linea%%"$TAB"*}"
    ruta="${linea#*"$TAB"}"
    registrar_blob "$ruta" "$obj" "$TMP_TRABAJO/flujo"
  done < "$TMP_TRABAJO/bin_historial"
  echo "Auditando el historial de $rango..."
  revisar_rutas "$TMP_TRABAJO/rutas" git
  revisar_contenido "$TMP_TRABAJO/flujo"
}

modo_dir() {
  local dir="$1" f rel vista omitidos
  [ -d "$dir" ] || error "no existe la carpeta: $dir"
  preparar
  : > "$TMP_TRABAJO/rutas"
  : > "$TMP_TRABAJO/flujo"
  while IFS= read -r -d '' f; do
    rel="${f#./}"
    vista="${rel//[[:cntrl:]]/?}"
    printf '\t%s\n' "$vista" >> "$TMP_TRABAJO/rutas"
    if grep -I -q -e '' "$dir/$rel" 2>/dev/null; then
      # Los NUL pasan a espacios: un texto con un NUL más allá del tramo que mira grep -I
      # no pierde lo que sigue (awk cortaría la línea en el NUL).
      tr '\000' ' ' < "$dir/$rel" \
        | F="$vista" awk -v t="$TAB" '{ print ENVIRON["F"] ":" FNR t $0 }' >> "$TMP_TRABAJO/flujo"
    elif [ -f "$dir/$rel" ]; then
      registrar_binario "$vista" "$dir/$rel" "$TMP_TRABAJO/flujo"
    fi
  done < <(cd "$dir" && find . \( -name .git -o -name __pycache__ -o -name '*.pyc' \) -prune \
                           -o \( -type f -o -type l \) -print0)
  echo "Auditando la carpeta $dir..."
  # La caché de Python (.pyc) guarda la ruta absoluta de cada fuente: es local, .gitignore
  # la excluye y, si alguna vez entrara a un commit, --arbol e --historial la revisan.
  omitidos=$(cd "$dir" && find . -name .git -prune -o \( -name __pycache__ -o -name '*.pyc' \) -prune -print | wc -l)
  omitidos=$((omitidos + 0))
  if [ "$omitidos" -gt 0 ]; then
    echo "aviso: se omite la caché de Python ($omitidos entrada(s) __pycache__/ o *.pyc); no se publica."
  fi
  revisar_rutas "$TMP_TRABAJO/rutas" dir
  revisar_contenido "$TMP_TRABAJO/flujo"
}

resultado() {
  if [ "$HALLAZGOS" -gt 0 ]; then
    echo "ROJO: $HALLAZGOS hallazgo(s). Corrija lo anterior antes de publicar."
    exit 1
  fi
  echo "VERDE: sin hallazgos."
  exit 0
}

# ---------------------------------------------------------------------- autotest
modo_autotest() {
  local base fallas letras i token fake_aws fake_env fake_visible salida cod
  local casa_falsa nombre_corto nombre_completo nombre_local nombre_pc hex sqlite_ok
  base=$(mktemp -d 2>/dev/null || mktemp -d -t auditar) || error "no se pudo crear un directorio temporal"
  TMP_TRABAJO="$base"
  fallas=0

  # Valores falsos armados al ejecutar: ninguno aparece entero en este archivo.
  letras=""
  i=0
  while [ "$i" -lt 36 ]; do letras="${letras}a"; i=$((i + 1)); done
  token="gh""p_${letras}"
  fake_aws="AK""IA"$(printf '%s' "$letras" | tr 'a' 'Q' | cut -c1-16)
  fake_env="valor""falso""$((1000 + 234))567"
  fake_visible="valor""visible""$((1000 + 234))"
  casa_falsa="/Users/usuario""prueba""$((7 * 11))"
  nombre_corto="ab""c"
  nombre_completo="no""do""$((3 * 3)).local"
  nombre_local="Equipo-""Falso-""$((2 * 21))"
  nombre_pc="Equipo de ""Prueba "$(printf '\303\261')" $((5 * 5))"

  esperar() {
    # $1 descripción, $2 código esperado, $3 texto que debe aparecer ("" = nada),
    # resto: comando. Además verifica que nunca se muestre un valor falso entero.
    local desc="$1" esperado="$2" texto="$3"
    shift 3
    salida=$("$@" 2>&1)
    cod=$?
    if [ "$cod" -ne "$esperado" ]; then
      printf 'FALLA: %s (salida %s, se esperaba %s)\n%s\n' "$desc" "$cod" "$esperado" "$salida"
      fallas=$((fallas + 1))
      return
    fi
    if [ -n "$texto" ] && ! printf '%s\n' "$salida" | grep -q -F -e "$texto"; then
      printf 'FALLA: %s (no aparece "%s")\n%s\n' "$desc" "$texto" "$salida"
      fallas=$((fallas + 1))
      return
    fi
    if printf '%s\n' "$salida" | grep -q -i -F -e "$token" -e "$fake_aws" -e "$fake_env" \
         -e "$casa_falsa" -e "${nombre_completo%.local}" -e "$nombre_local" -e "$nombre_pc"; then
      printf 'FALLA: %s (la salida muestra un valor entero)\n' "$desc"
      fallas=$((fallas + 1))
      return
    fi
    printf 'ok: %s\n' "$desc"
  }

  en() {
    # Corre el auditor desde una carpeta: en <carpeta> <argumentos...>
    local d="$1"
    shift
    (cd "$d" && exec "$SCRIPT_PATH" "$@")
  }

  con_casa() {
    # Corre el auditor con la carpeta personal falsa: con_casa <carpeta> <argumentos...>
    local d="$1"
    shift
    (cd "$d" && HOME="$casa_falsa" exec "$SCRIPT_PATH" "$@")
  }

  # Carpeta limpia: incluye una copia de este script, que no debe marcarse a sí mismo.
  mkdir -p "$base/limpio/scripts" "$base/limpio/src"
  cp "$SCRIPT_PATH" "$base/limpio/scripts/auditar_secretos.sh"
  printf 'print("hola")\nTOKEN = os.environ.get("TELEGRAM_BOT_TOKEN")\n' > "$base/limpio/src/app.py"
  printf 'TELEGRAM_BOT_TOKEN=\n' > "$base/limpio/.env.example"
  printf 'equipo corto: %s\n' "$nombre_corto" > "$base/limpio/src/notas.txt"

  # Carpetas sucias, una por regla.
  mkdir -p "$base/token" "$base/aws" "$base/nombre" "$base/fixtures/tests/fixtures" "$base/casa" \
           "$base/envlocal"
  printf 'x = 1\nclave = "%s"\n' "$token" > "$base/token/config.py"
  printf 'id = %s\n' "$fake_aws" > "$base/aws/a.txt"
  printf 'X=1\n' > "$base/nombre/.env"
  printf '<html></html>\n' > "$base/fixtures/tests/fixtures/pagina.html"
  printf 'ruta = "%s/proyecto"\n' "$casa_falsa" > "$base/casa/notas.txt"
  printf 'X=1\n' > "$base/envlocal/.env.local"

  esperar "carpeta limpia (con copia del script) da verde" 0 "VERDE" en "$base" --dir limpio
  esperar "carpeta limpia con la carpeta personal falsa da verde" 0 "VERDE" con_casa "$base" --dir limpio
  esperar "detecta un token falso de GitHub" 1 "config.py:2: token de GitHub: ghp_aa..." \
    en "$base" --dir token
  esperar "detecta una clave falsa de AWS" 1 "clave de AWS" en "$base" --dir aws
  esperar "detecta un archivo .env" 1 "archivo .env" en "$base" --dir nombre
  esperar "detecta un archivo .env.local" 1 ".env.local: no debe publicarse (archivo .env)" \
    en "$base" --dir envlocal
  esperar "detecta tests/fixtures/" 1 "fixtures de terceros" en "$base" --dir fixtures
  esperar "detecta la ruta de la carpeta personal" 1 "notas.txt:1: ruta de la carpeta personal" \
    con_casa "$base" --dir casa

  # Formas escapadas de la carpeta personal (JSON, unicode, HTML, URL).
  mkdir -p "$base/esc_json" "$base/esc_uni" "$base/esc_html" "$base/esc_url"
  printf '{"ruta": "%s"}\n' "$(printf '%s' "$casa_falsa" | sed 's|/|\\/|g')" > "$base/esc_json/a.json"
  printf '{"ruta": "%s"}\n' "$(printf '%s' "$casa_falsa" | sed 's|/|\\u002f|g')" > "$base/esc_uni/a.json"
  printf '<a href="%s">x</a>\n' "$(printf '%s' "$casa_falsa" | sed 's|/|\&#x2F;|g')" > "$base/esc_html/a.html"
  printf 'u=%s\n' "$(printf '%s' "$casa_falsa" | sed 's|/|%2F|g')" > "$base/esc_url/a.txt"
  esperar "detecta la carpeta personal con barras escapadas (\\/)" 1 "a.json:1: ruta de la carpeta personal" \
    con_casa "$base" --dir esc_json
  esperar "detecta la carpeta personal con unicode escapado" 1 "a.json:1: ruta de la carpeta personal" \
    con_casa "$base" --dir esc_uni
  esperar "detecta la carpeta personal con entidades HTML" 1 "a.html:1: ruta de la carpeta personal" \
    con_casa "$base" --dir esc_html
  esperar "detecta la carpeta personal codificada en una URL" 1 "a.txt:1: ruta de la carpeta personal" \
    con_casa "$base" --dir esc_url

  # Binarios sintéticos (con bytes nulos), sin depender de sqlite3.
  mkdir -p "$base/bin_casa" "$base/bin_token" "$base/bin_limpio" "$base/bin_esc"
  printf 'SQLite format 3\000\001\002%s/proyecto\000\003' "$casa_falsa" > "$base/bin_casa/x.db"
  printf '\000\001\002clave=%s\000\003' "$token" > "$base/bin_token/datos.bin"
  printf 'SQLite format 3\000\001\002contenido sin secretos\000\003' > "$base/bin_limpio/x.db"
  printf '\000\001{"r":"%s"}\000' "$(printf '%s' "$casa_falsa" | sed 's|/|\\/|g')" > "$base/bin_esc/x.db"
  esperar "binario con la carpeta personal da rojo" 1 "x.db (binario): ruta de la carpeta personal" \
    con_casa "$base" --dir bin_casa
  esperar "binario con un token falso da rojo" 1 "datos.bin (binario): token de GitHub" \
    en "$base" --dir bin_token
  esperar "binario con la carpeta personal escapada da rojo" 1 "x.db (binario): ruta de la carpeta personal" \
    con_casa "$base" --dir bin_esc
  esperar "--dir no marca *.db por su nombre (binario limpio da verde)" 0 "VERDE" \
    con_casa "$base" --dir bin_limpio
  mkdir -p "$base/cache_py/pkg/__pycache__"
  printf 'print("hola")\n' > "$base/cache_py/pkg/m.py"
  printf '\000\001%s/pkg/m.py\000' "$casa_falsa" > "$base/cache_py/pkg/__pycache__/m.cpython-312.pyc"
  esperar "--dir omite la caché de Python y lo avisa" 0 "se omite la caché de Python" \
    con_casa "$base" --dir cache_py

  # Texto con un NUL después de los primeros 32 KB (grep -I y git lo toman por texto):
  # lo que sigue al NUL también se revisa.
  relleno() {
    awk 'BEGIN { for (i = 1; i <= 800; i++) printf "linea de relleno %05d con texto comun y corriente\n", i }'
  }
  mkdir -p "$base/nul_casa" "$base/nul_token"
  { relleno; printf 'antes\000despues %s/x\n' "$casa_falsa"; } > "$base/nul_casa/grande.txt"
  { relleno; printf 'antes\000despues %s\n' "$token"; } > "$base/nul_token/grande.txt"
  esperar "texto con un NUL después de 32 KB: ve la carpeta personal tras el NUL" 1 \
    "grande.txt:801: ruta de la carpeta personal" con_casa "$base" --dir nul_casa
  esperar "texto con un NUL después de 32 KB: ve un token tras el NUL" 1 \
    "grande.txt:801: token de GitHub" en "$base" --dir nul_token

  # Base SQLite real: ruta personal en una fila sobrescrita con UPDATE y en un BLOB.
  # La copia de texto (.dump) no la muestra; los bytes crudos sí.
  crear_base() {
    # $1 archivo, $2 SQL
    if command -v sqlite3 >/dev/null 2>&1; then
      sqlite3 "$1" "$2" >/dev/null 2>&1
    elif command -v python3 >/dev/null 2>&1; then
      python3 -I -c 'import sqlite3, sys; c = sqlite3.connect(sys.argv[1]); c.executescript(sys.argv[2]); c.commit()' \
        "$1" "$2" >/dev/null 2>&1
    else
      return 1
    fi
  }
  volcar_base() {
    if command -v sqlite3 >/dev/null 2>&1; then
      sqlite3 "$1" .dump 2>/dev/null
    else
      python3 -I -c 'import sqlite3, sys; print("\n".join(sqlite3.connect(sys.argv[1]).iterdump()))' "$1" 2>/dev/null
    fi
  }
  mkdir -p "$base/sql_update" "$base/sql_blob" "$base/sql_limpio"
  hex=$(printf '%s/proyecto' "$casa_falsa" | od -An -tx1 | tr -d ' \n')
  sqlite_ok=1
  crear_base "$base/sql_update/notificador.db" \
    "PRAGMA secure_delete=OFF; CREATE TABLE t(id INTEGER PRIMARY KEY, v TEXT);
     INSERT INTO t VALUES (1, 'ruta $casa_falsa/proyecto/un-archivo-con-nombre-largo');
     UPDATE t SET v = 'corto' WHERE id = 1;" || sqlite_ok=0
  crear_base "$base/sql_blob/notificador.db" \
    "CREATE TABLE t(id INTEGER PRIMARY KEY, b BLOB); INSERT INTO t VALUES (1, X'$hex');" || sqlite_ok=0
  crear_base "$base/sql_limpio/notificador.db" \
    "CREATE TABLE t(id INTEGER PRIMARY KEY, v TEXT); INSERT INTO t VALUES (1, 'nada que ocultar');" || sqlite_ok=0
  if [ "$sqlite_ok" -eq 1 ]; then
    for d in sql_update sql_blob sql_limpio; do
      volcar_base "$base/$d/notificador.db" > "$base/$d/notificador.sql"
    done
    if grep -q -F -e "$casa_falsa" "$base/sql_update/notificador.sql" "$base/sql_blob/notificador.sql"; then
      echo "FALLA: el volcado de prueba ya muestra la ruta (el caso no prueba los binarios)"
      fallas=$((fallas + 1))
    fi
    if grep -a -q -F -e "$casa_falsa" "$base/sql_update/notificador.db"; then
      esperar "base SQLite con la ruta en una fila sobrescrita (UPDATE) da rojo" 1 \
        "notificador.db (binario): ruta de la carpeta personal" con_casa "$base" --dir sql_update
    else
      echo "omitido: fila sobrescrita (este SQLite borra el contenido viejo al sobrescribir)"
    fi
    esperar "base SQLite con la ruta en un BLOB da rojo" 1 \
      "notificador.db (binario): ruta de la carpeta personal" con_casa "$base" --dir sql_blob
    esperar "base SQLite limpia con su volcado da verde" 0 "VERDE" con_casa "$base" --dir sql_limpio
  else
    echo "omitido: bases SQLite reales (no hay sqlite3 ni python3)"
  fi

  # Nombres del equipo: hostname, scutil y uname falsos delante en el PATH.
  mkdir -p "$base/bin" "$base/eq_completo" "$base/eq_local" "$base/eq_pc" "$base/eq_bin"
  printf '#!/bin/sh\nif [ "$1" = "-s" ]; then echo "%s"; else echo "%s"; fi\n' \
    "$nombre_corto" "$nombre_completo" > "$base/bin/hostname"
  printf '#!/bin/sh\necho Darwin\n' > "$base/bin/uname"
  printf '#!/bin/sh\ncase "$2" in LocalHostName) echo "%s" ;; ComputerName) echo "%s" ;; *) exit 1 ;; esac\n' \
    "$nombre_local" "$nombre_pc" > "$base/bin/scutil"
  chmod +x "$base/bin/hostname" "$base/bin/uname" "$base/bin/scutil"
  printf 'servidor: %s\n' "${nombre_completo%.local}" > "$base/eq_completo/a.txt"
  printf 'equipo: %s.local\n' "$(minusculas "$nombre_local")" > "$base/eq_local/a.txt"
  printf 'dueño: %s\n' "$nombre_pc" > "$base/eq_pc/a.txt"
  # Nombre de 5 caracteres entre bytes nulos: el texto imprimible (tramos de 6 o más)
  # no lo contiene; solo lo encuentra la búsqueda en los bytes crudos.
  printf '\000\001%s\000\002' "${nombre_completo%.local}" > "$base/eq_bin/a.bin"
  con_equipo() {
    local d="$1"
    shift
    (cd "$d" && PATH="$base/bin:$PATH" exec "$SCRIPT_PATH" "$@")
  }
  esperar "nombre corto de menos de 4 caracteres no se marca" 0 "VERDE" con_equipo "$base" --dir limpio
  esperar "detecta el hostname completo sin .local" 1 "a.txt:1: nombre del equipo" \
    con_equipo "$base" --dir eq_completo
  esperar "detecta LocalHostName sin distinguir mayúsculas" 1 "a.txt:1: nombre del equipo" \
    con_equipo "$base" --dir eq_local
  esperar "detecta ComputerName con espacios y símbolos" 1 "a.txt:1: nombre del equipo: Equipo..." \
    con_equipo "$base" --dir eq_pc
  esperar "detecta un nombre corto del equipo en los bytes crudos de un binario" 1 "a.bin (binario): nombre del equipo" \
    con_equipo "$base" --dir eq_bin
  # Nombre del equipo en el nombre de un archivo cuyo contenido está limpio: se informa
  # el nombre (oculto) y no cada línea del contenido.
  mkdir -p "$base/eq_nombre"
  printf 'x\n' > "$base/eq_nombre/respaldo-$nombre_local-notas.txt"
  esperar "nombre del equipo en un nombre de archivo, oculto" 1 \
    "respaldo-Equipo…-notas.txt: nombre de archivo con nombre del equipo: Equipo..." \
    con_equipo "$base" --dir eq_nombre
  if printf '%s\n' "$salida" | grep -q -F -e ":1: nombre del equipo"; then
    printf 'FALLA: el contenido limpio de un archivo se marca por su nombre\n%s\n' "$salida"
    fallas=$((fallas + 1))
  else
    echo "ok: el nombre de un archivo no marca su contenido"
  fi

  # Repositorio git temporal: modos --arbol y --historial y valores del .env.
  if command -v git >/dev/null 2>&1; then
    local repo="$base/repo" repo2="$base/repo2" r
    mkdir -p "$repo/scripts"
    cp "$SCRIPT_PATH" "$repo/scripts/auditar_secretos.sh"
    printf 'print("hola")\n' > "$repo/app.py"
    printf '.env\n' > "$repo/.gitignore"
    printf 'MI_TOKEN=%s\nOTRA=%s\n' "$fake_env" "$fake_visible" > "$repo/.env"
    (
      cd "$repo" || exit 1
      git init -q . && git add -A \
        && git -c user.name=autotest -c user.email=autotest@example.invalid \
               -c commit.gpgsign=false commit -q -m limpio
    ) >/dev/null 2>&1 || { echo "FALLA: no se pudo crear el repositorio temporal"; fallas=$((fallas + 1)); }

    esperar "árbol limpio (con copia del script) da verde" 0 "VERDE" en "$repo" --arbol HEAD

    printf 'valor = "%s"\nvisible = "%s"\n' "$fake_env" "$fake_visible" > "$repo/app.py"
    printf 'k = "%s"\n' "$token" > "$repo/otro.py"
    (
      cd "$repo" || exit 1
      git add -A && git -c user.name=autotest -c user.email=autotest@example.invalid \
                        -c commit.gpgsign=false commit -q -m sucio
    ) >/dev/null 2>&1

    esperar "árbol detecta un valor del .env" 1 "valor de .env (MI_TOKEN): valorf..." \
      en "$repo" --arbol HEAD
    esperar "historial detecta el token agregado" 1 "otro.py:1: token de GitHub" \
      en "$repo" --historial HEAD~1..HEAD
    esperar "historial del primer commit da verde" 0 "VERDE" en "$repo" --historial HEAD~1
    salida=$(cd "$repo" && "$SCRIPT_PATH" --arbol HEAD 2>&1)
    if printf '%s\n' "$salida" | grep -q -F -e "${fake_visible:0:6}"; then
      echo "FALLA: se marcó un valor del .env cuyo nombre no es sensible"
      fallas=$((fallas + 1))
    else
      echo "ok: ignora valores del .env con nombres no sensibles"
    fi

    # Archivos que no deben viajar y binarios dentro de commits.
    mkdir -p "$repo2"
    printf 'print("hola")\n' > "$repo2/app.py"
    printf 'TELEGRAM_BOT_TOKEN=\n' > "$repo2/.env.example"
    (
      cd "$repo2" || exit 1
      git init -q . && git add -A \
        && git -c user.name=autotest -c user.email=autotest@example.invalid \
               -c commit.gpgsign=false commit -q -m limpio
    ) >/dev/null 2>&1 || { echo "FALLA: no se pudo crear el segundo repositorio temporal"; fallas=$((fallas + 1)); }
    esperar "árbol con .env.example (y sin binarios) da verde" 0 "VERDE" con_casa "$repo2" --arbol HEAD

    printf '\000\001\002%s/proyecto\000' "$casa_falsa" > "$repo2/imagen.bin"
    mkdir -p "$repo2/__pycache__"
    printf '\000\001%s/app.py\000' "$casa_falsa" > "$repo2/__pycache__/app.cpython-312.pyc"
    (
      cd "$repo2" || exit 1
      git add -A && git -c user.name=autotest -c user.email=autotest@example.invalid \
                        -c commit.gpgsign=false commit -q -m binario
    ) >/dev/null 2>&1
    esperar "árbol detecta la carpeta personal en un binario" 1 \
      "imagen.bin (binario): ruta de la carpeta personal" con_casa "$repo2" --arbol HEAD
    esperar "historial detecta la carpeta personal en un binario" 1 \
      "imagen.bin (binario): ruta de la carpeta personal" con_casa "$repo2" --historial HEAD~1..HEAD
    esperar "árbol revisa un .pyc confirmado (la omisión es solo de --dir)" 1 \
      "app.cpython-312.pyc (binario): ruta de la carpeta personal" con_casa "$repo2" --arbol HEAD
    (
      cd "$repo2" || exit 1
      git rm -q -r imagen.bin __pycache__ &&git -c user.name=autotest -c user.email=autotest@example.invalid \
                                  -c commit.gpgsign=false commit -q -m quitar
    ) >/dev/null 2>&1

    for r in x.db a.sqlite b.sqlite3 c.db-journal d.db-wal e.db-shm f.anterior .env.local .env.sample; do
      printf 'nada\n' > "$repo2/$r"
    done
    (
      cd "$repo2" || exit 1
      git add -f -A && git -c user.name=autotest -c user.email=autotest@example.invalid \
                           -c commit.gpgsign=false commit -q -m prohibidos
    ) >/dev/null 2>&1
    for modo in --arbol --historial; do
      salida=$(cd "$repo2" && HOME="$casa_falsa" "$SCRIPT_PATH" "$modo" HEAD 2>&1)
      cod=$?
      for r in x.db a.sqlite b.sqlite3 c.db-journal d.db-wal e.db-shm f.anterior .env.local .env.sample; do
        if [ "$cod" -ne 1 ] || ! printf '%s\n' "$salida" | grep -q -F -e "$r: no debe publicarse"; then
          printf 'FALLA: %s no marca %s (salida %s)\n%s\n' "$modo" "$r" "$cod" "$salida"
          fallas=$((fallas + 1))
        fi
      done
      if printf '%s\n' "$salida" | grep -q -F -e ".env.example"; then
        printf 'FALLA: %s marca .env.example\n' "$modo"
        fallas=$((fallas + 1))
      else
        printf 'ok: %s marca bases, restos, *.anterior y .env.* (salvo .env.example)\n' "$modo"
      fi
    done
    salida=$(cd "$repo2" && HOME="$casa_falsa" "$SCRIPT_PATH" --historial HEAD 2>&1)
    if printf '%s\n' "$salida" | grep -q -F -e "imagen.bin (binario)"; then
      echo "ok: historial completo detecta un binario ya borrado"
    else
      printf 'FALLA: el historial completo no detecta el binario borrado\n%s\n' "$salida"
      fallas=$((fallas + 1))
    fi

    confirmar() {
      git -c user.name=autotest -c user.email=autotest@example.invalid -c commit.gpgsign=false "$@"
    }

    # Nombres que git muestra entre comillas (comillas, barra invertida), en mayúsculas,
    # y un texto con un NUL después de 32 KB.
    local repo3="$base/repo3" repo4="$base/repo4" esperado
    mkdir -p "$repo3"
    printf 'print("hola")\n' > "$repo3/app.py"
    (
      cd "$repo3" || exit 1
      git init -q . && git add -A && confirmar commit -q -m limpio
    ) >/dev/null 2>&1 || { echo "FALLA: no se pudo crear el tercer repositorio temporal"; fallas=$((fallas + 1)); }
    mkdir -p "$repo3/data" "$repo3/tests/fixtures"
    printf 'nada\n' > "$repo3/data/a\"b.txt"
    printf 'nada\n' > "$repo3/copia \"vieja\".db"
    printf '<html></html>\n' > "$repo3/tests/fixtures/p\\q.html"
    printf '\000\001\002%s/proyecto\000' "$casa_falsa" > "$repo3/img\"1.bin"
    printf 'nada\n' > "$repo3/MAYUS.DB"
    printf 'X=1\n' > "$repo3/.ENV.LOCAL"
    { relleno; printf 'antes\000despues %s/x\n' "$casa_falsa"; } > "$repo3/grande.txt"
    (
      cd "$repo3" || exit 1
      git add -f -A && confirmar commit -q -m raros
    ) >/dev/null 2>&1
    for modo in --arbol --historial; do
      if [ "$modo" = "--arbol" ]; then r=HEAD; else r=HEAD~1..HEAD; fi
      salida=$(cd "$repo3" && HOME="$casa_falsa" "$SCRIPT_PATH" "$modo" "$r" 2>&1)
      cod=$?
      for esperado in 'data/a"b.txt: no debe publicarse' 'copia "vieja".db: no debe publicarse' \
                      'tests/fixtures/p\q.html: no debe publicarse' 'MAYUS.DB: no debe publicarse' \
                      '.ENV.LOCAL: no debe publicarse' 'img"1.bin (binario): ruta de la carpeta personal' \
                      'grande.txt:801: ruta de la carpeta personal'; do
        if [ "$cod" -ne 1 ] || ! printf '%s\n' "$salida" | grep -q -F -e "$esperado"; then
          printf 'FALLA: %s no informa «%s» (salida %s)\n%s\n' "$modo" "$esperado" "$cod" "$salida"
          fallas=$((fallas + 1))
        fi
      done
      printf 'ok: %s revisa nombres con comillas, mayúsculas y texto tras un NUL\n' "$modo"
    done

    # Un merge que agrega un archivo al resolverse (y un commit posterior que lo quita).
    mkdir -p "$repo4"
    printf 'print("hola")\n' > "$repo4/app.py"
    (
      cd "$repo4" || exit 1
      git init -q . && git add -A && confirmar commit -q -m limpio \
        && git checkout -q -b lado && printf 'lado\n' > lado.txt && git add lado.txt \
        && confirmar commit -q -m lado && git checkout -q - \
        && printf 'base\n' > base.txt && git add base.txt && confirmar commit -q -m base \
        && git tag antes \
        && confirmar merge -q --no-ff --no-commit lado \
        && printf 'r = "%s/x"\n' "$casa_falsa" > fusion.txt && git add fusion.txt \
        && confirmar commit -q -m fusion \
        && git rm -q fusion.txt && confirmar commit -q -m quitar
    ) >/dev/null 2>&1 || { echo "FALLA: no se pudo crear el repositorio con merge"; fallas=$((fallas + 1)); }
    esperar "historial revisa lo que agrega un commit de merge" 1 \
      "fusion.txt:1: ruta de la carpeta personal" con_casa "$repo4" --historial antes..HEAD
    esperar "el árbol final del repositorio con merge da verde" 0 "VERDE" con_casa "$repo4" --arbol HEAD
  else
    echo "omitido: modos git (git no está instalado)"
  fi

  if [ "$fallas" -gt 0 ]; then
    echo "AUTOTEST ROJO: $fallas falla(s)."
    exit 1
  fi
  echo "AUTOTEST VERDE."
  exit 0
}

# ------------------------------------------------------------------- argumentos
case "${1:-}" in
  "")            modo_arbol HEAD ;;
  --arbol)       modo_arbol "${2:-HEAD}" ;;
  --historial)   [ -n "${2:-}" ] || error "falta el rango de --historial"; modo_historial "$2" ;;
  --dir)         [ -n "${2:-}" ] || error "falta la carpeta de --dir"; modo_dir "$2" ;;
  --autotest)    modo_autotest ;;
  -h|--help)     uso; exit 0 ;;
  *)             uso >&2; exit 2 ;;
esac
resultado
