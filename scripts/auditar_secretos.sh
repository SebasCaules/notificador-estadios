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
#   2. Archivos que no deben publicarse (.env, claves, credenciales, data/,
#      .workforce/, .claude/, tests/fixtures/).
#   3. Valores del .env local cuyo nombre contiene TOKEN, KEY, SECRET, PASSWORD o
#      CHAT_ID (se buscan como texto literal).
#   4. Datos del equipo local calculados al ejecutar: carpeta personal, carpeta
#      temporal privada del sistema y nombre del equipo.
#
# Salida: 0 sin hallazgos, 1 con hallazgos (lista archivo:línea y solo los primeros
# 6 caracteres de cada hallazgo), 2 ante un error de uso.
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

# Rutas que no deben publicarse (ERE sobre la ruta relativa a la raíz revisada).
RUTA_TIPOS=()
RUTA_PATRONES=()
agregar_ruta() {
  RUTA_TIPOS[${#RUTA_TIPOS[@]}]="$1"
  RUTA_PATRONES[${#RUTA_PATRONES[@]}]="$2"
}
agregar_ruta "archivo .env"            '(^|/)[.]env$'
agregar_ruta "archivo .env"            '(^|/)[.]env[.][^/]+$'
agregar_ruta "certificado o clave"     '[.](pem|key|p12|pfx)$'
agregar_ruta "clave SSH"               '(^|/)id_(rsa|dsa|ecdsa|ed25519)[^/]*$'
agregar_ruta "archivo .netrc"          '(^|/)[.]netrc$'
agregar_ruta "credenciales"            '(^|/)credentials[^/]*$'
agregar_ruta "carpeta data/"           '^data/'
agregar_ruta "carpeta .workforce/"     '(^|/)[.]workforce/'
agregar_ruta "carpeta .claude/"        '(^|/)[.]claude/'
agregar_ruta "fixtures de terceros"    '^tests/fixtures/'
# Excepciones explícitas a las reglas de rutas.
RUTA_PERMITIDA='(^|/)[.]env[.](example|sample|template)$'

# --------------------------------------------------------------- valores literales
LIT_TIPOS=()
LIT_VALORES=()
agregar_literal() {
  LIT_TIPOS[${#LIT_TIPOS[@]}]="$1"
  LIT_VALORES[${#LIT_VALORES[@]}]="$2"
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

# Datos del equipo local. Se calculan aquí: nunca se escriben en ningún archivo.
cargar_equipo() {
  local casa temporal equipo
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

  equipo=$(hostname -s 2>/dev/null || hostname 2>/dev/null || true)
  case "$equipo" in
    ''|localhost|*[!A-Za-z0-9._-]*) ;;
    *[A-Za-z]*)
      if [ "${#equipo}" -ge 4 ]; then
        agregar_literal "nombre del equipo" "$equipo"
      fi
      ;;
  esac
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

informar() {
  # $1 ubicación, $2 tipo, $3 fragmento (ya recortado)
  HALLAZGOS=$((HALLAZGOS + 1))
  if [ -n "$3" ]; then
    printf '%s: %s: %s...\n' "$1" "$2" "$3"
  else
    printf '%s: %s\n' "$1" "$2"
  fi
}

# Revisa un flujo con formato "ubicación<TAB>contenido" (una línea por línea de texto).
revisar_contenido() {
  local flujo="$1" i re tipo linea ubic cont m val
  i=0
  while [ "$i" -lt "${#PATRONES[@]}" ]; do
    re="${PATRONES[$i]}"
    tipo="${TIPOS[$i]}"
    while IFS= read -r linea; do
      ubic="${linea%%"$TAB"*}"
      cont="${linea#*"$TAB"}"
      m=$(printf '%s\n' "$cont" | grep -o -E -e "$re" 2>/dev/null | head -n 1)
      [ -n "$m" ] || m=$(printf '%s\n' "$linea" | grep -o -E -e "$re" 2>/dev/null | head -n 1)
      informar "$ubic" "$tipo" "$(recortar "$m")"
    done < <(grep -E -e "$re" "$flujo" 2>/dev/null)
    i=$((i + 1))
  done

  i=0
  while [ "$i" -lt "${#LIT_VALORES[@]}" ]; do
    val="${LIT_VALORES[$i]}"
    tipo="${LIT_TIPOS[$i]}"
    while IFS= read -r linea; do
      ubic="${linea%%"$TAB"*}"
      informar "$ubic" "$tipo" "${val:0:6}"
    done < <(grep -F -e "$val" "$flujo" 2>/dev/null)
    i=$((i + 1))
  done
}

# Revisa una lista de rutas (una por línea; con "prefijo<TAB>ruta" si hay prefijo).
revisar_rutas() {
  local lista="$1" linea pref ruta i
  while IFS= read -r linea; do
    [ -n "$linea" ] || continue
    case "$linea" in
      *"$TAB"*) pref="${linea%%"$TAB"*}:"; ruta="${linea#*"$TAB"}" ;;
      *) pref=""; ruta="$linea" ;;
    esac
    if printf '%s\n' "$ruta" | grep -q -E -e "$RUTA_PERMITIDA"; then
      continue
    fi
    i=0
    while [ "$i" -lt "${#RUTA_PATRONES[@]}" ]; do
      if printf '%s\n' "$ruta" | grep -q -E -e "${RUTA_PATRONES[$i]}"; then
        informar "$pref$ruta" "no debe publicarse (${RUTA_TIPOS[$i]})" ""
        break
      fi
      i=$((i + 1))
    done
  done < "$lista"

  # Los valores literales también se buscan en los nombres de archivo.
  i=0
  while [ "$i" -lt "${#LIT_VALORES[@]}" ]; do
    while IFS= read -r linea; do
      informar "${linea#*"$TAB"}" "nombre de archivo con ${LIT_TIPOS[$i]}" "${LIT_VALORES[$i]:0:6}"
    done < <(grep -F -e "${LIT_VALORES[$i]}" "$lista" 2>/dev/null)
    i=$((i + 1))
  done
}

# ------------------------------------------------------------------------ modos
preparar() {
  TMP_TRABAJO=$(mktemp -d 2>/dev/null || mktemp -d -t auditar) || error "no se pudo crear un directorio temporal"
  cargar_env "$(raiz_repo)/.env"
  cargar_equipo
}

modo_arbol() {
  local rev="$1" sha
  git rev-parse --git-dir >/dev/null 2>&1 || error "no es un repositorio git"
  sha=$(git rev-parse --verify --quiet "$rev^{commit}") || error "no existe la revisión: $rev"
  cd "$(git rev-parse --show-toplevel)" || error "no se pudo entrar a la raíz del repositorio"
  preparar
  git -c core.quotepath=off ls-tree -r --name-only "$sha" > "$TMP_TRABAJO/rutas" \
    || error "no se pudo listar el árbol de $rev"
  # git grep -z deja "sha:ruta\0línea\0contenido"; se convierte a "ruta:línea<TAB>contenido".
  git -c core.quotepath=off grep -I -n -z --full-name -e '' "$sha" 2>/dev/null \
    | tr '\000' '\t' \
    | sed -e "s/^$sha://" -e "s/$TAB/:/" > "$TMP_TRABAJO/flujo"
  echo "Auditando el árbol de $rev (${sha:0:7})..."
  revisar_rutas "$TMP_TRABAJO/rutas"
  revisar_contenido "$TMP_TRABAJO/flujo"
}

modo_historial() {
  local rango="$1"
  git rev-parse --git-dir >/dev/null 2>&1 || error "no es un repositorio git"
  git rev-list -n 1 "$rango" -- >/dev/null 2>&1 || error "rango inválido: $rango"
  preparar
  # Rutas agregadas o modificadas en el rango, con el commit como prefijo.
  git -c core.quotepath=off log --no-renames --format='commit %h' --name-only \
      --diff-filter=ACMRT "$rango" -- \
    | awk -v t="$TAB" '/^commit /{c=$2; next} NF{print c t $0}' > "$TMP_TRABAJO/rutas"
  # Líneas agregadas en el rango: "commit:ruta:línea<TAB>contenido".
  git -c core.quotepath=off log -p --no-renames --no-color --no-ext-diff --no-textconv \
      --src-prefix=a/ --dst-prefix=b/ -U0 --format='commit %h' "$rango" -- \
    | awk -v t="$TAB" '
        /^commit [0-9a-f]+$/ { c = $2; f = ""; next }
        /^diff --git / { f = ""; next }
        /^\+\+\+ / {
          f = substr($0, 5)
          gsub(/^"|"$/, "", f)
          sub(/^b\//, "", f)
          if (f == "/dev/null") f = ""
          next
        }
        /^--- / { next }
        /^@@ / {
          s = $0
          sub(/^@@ -[0-9,]+ \+/, "", s)
          sub(/[ ,].*$/, "", s)
          n = s + 0
          next
        }
        /^\+/ { if (f != "") { print c ":" f ":" n t substr($0, 2) } n++; next }
      ' > "$TMP_TRABAJO/flujo"
  echo "Auditando el historial de $rango..."
  revisar_rutas "$TMP_TRABAJO/rutas"
  revisar_contenido "$TMP_TRABAJO/flujo"
}

modo_dir() {
  local dir="$1" f rel
  [ -d "$dir" ] || error "no existe la carpeta: $dir"
  preparar
  : > "$TMP_TRABAJO/rutas"
  : > "$TMP_TRABAJO/flujo"
  while IFS= read -r -d '' f; do
    rel="${f#./}"
    printf '%s\n' "$rel" >> "$TMP_TRABAJO/rutas"
    if grep -I -q -e '' "$dir/$rel" 2>/dev/null; then
      F="$rel" awk -v t="$TAB" '{ print ENVIRON["F"] ":" FNR t $0 }' "$dir/$rel" >> "$TMP_TRABAJO/flujo"
    fi
  done < <(cd "$dir" && find . -name .git -prune -o \( -type f -o -type l \) -print0)
  echo "Auditando la carpeta $dir..."
  revisar_rutas "$TMP_TRABAJO/rutas"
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

  esperar() {
    # $1 descripción, $2 código esperado, $3 texto que debe aparecer ("" = nada),
    # resto: comando. Además verifica que nunca se muestre el token falso entero.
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
    if printf '%s\n' "$salida" | grep -q -F -e "$token" -e "$fake_aws" -e "$fake_env"; then
      printf 'FALLA: %s (la salida muestra un valor entero)\n' "$desc"
      fallas=$((fallas + 1))
      return
    fi
    printf 'ok: %s\n' "$desc"
  }

  # Carpeta limpia: incluye una copia de este script, que no debe marcarse a sí mismo.
  mkdir -p "$base/limpio/scripts" "$base/limpio/src"
  cp "$SCRIPT_PATH" "$base/limpio/scripts/auditar_secretos.sh"
  printf 'print("hola")\nTOKEN = os.environ.get("TELEGRAM_BOT_TOKEN")\n' > "$base/limpio/src/app.py"
  printf 'TELEGRAM_BOT_TOKEN=\n' > "$base/limpio/.env.example"

  # Carpetas sucias, una por regla.
  mkdir -p "$base/token" "$base/aws" "$base/nombre" "$base/fixtures/tests/fixtures" "$base/casa"
  printf 'x = 1\nclave = "%s"\n' "$token" > "$base/token/config.py"
  printf 'id = %s\n' "$fake_aws" > "$base/aws/a.txt"
  printf 'X=1\n' > "$base/nombre/.env"
  printf '<html></html>\n' > "$base/fixtures/tests/fixtures/pagina.html"
  printf 'ruta = "%s/proyecto"\n' "${HOME%/}" > "$base/casa/notas.txt"

  esperar "carpeta limpia (con copia del script) da verde" 0 "VERDE" \
    /bin/sh -c 'cd "$1" && exec "$2" --dir limpio' _ "$base" "$SCRIPT_PATH"
  esperar "detecta un token falso de GitHub" 1 "config.py:2: token de GitHub: ghp_aa..." \
    /bin/sh -c 'cd "$1" && exec "$2" --dir token' _ "$base" "$SCRIPT_PATH"
  esperar "detecta una clave falsa de AWS" 1 "clave de AWS" \
    /bin/sh -c 'cd "$1" && exec "$2" --dir aws' _ "$base" "$SCRIPT_PATH"
  esperar "detecta un archivo .env" 1 "archivo .env" \
    /bin/sh -c 'cd "$1" && exec "$2" --dir nombre' _ "$base" "$SCRIPT_PATH"
  esperar "detecta tests/fixtures/" 1 "fixtures de terceros" \
    /bin/sh -c 'cd "$1" && exec "$2" --dir fixtures' _ "$base" "$SCRIPT_PATH"
  case "${HOME%/}" in
    ''|/|/root|/tmp|/home) printf 'omitido: carpeta personal (HOME no aplica en este entorno)\n' ;;
    *) esperar "detecta la ruta de la carpeta personal" 1 "carpeta personal" \
         /bin/sh -c 'cd "$1" && exec "$2" --dir casa' _ "$base" "$SCRIPT_PATH" ;;
  esac

  # Repositorio git temporal: modos --arbol y --historial y valores del .env.
  if command -v git >/dev/null 2>&1; then
    local repo="$base/repo"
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

    esperar "árbol limpio (con copia del script) da verde" 0 "VERDE" \
      /bin/sh -c 'cd "$1" && exec "$2" --arbol HEAD' _ "$repo" "$SCRIPT_PATH"

    printf 'valor = "%s"\nvisible = "%s"\n' "$fake_env" "$fake_visible" > "$repo/app.py"
    printf 'k = "%s"\n' "$token" > "$repo/otro.py"
    (
      cd "$repo" || exit 1
      git add -A && git -c user.name=autotest -c user.email=autotest@example.invalid \
                        -c commit.gpgsign=false commit -q -m sucio
    ) >/dev/null 2>&1

    esperar "árbol detecta un valor del .env" 1 "valor de .env (MI_TOKEN): valorf..." \
      /bin/sh -c 'cd "$1" && exec "$2" --arbol HEAD' _ "$repo" "$SCRIPT_PATH"
    esperar "historial detecta el token agregado" 1 "otro.py:1: token de GitHub" \
      /bin/sh -c 'cd "$1" && exec "$2" --historial HEAD~1..HEAD' _ "$repo" "$SCRIPT_PATH"
    esperar "historial del primer commit da verde" 0 "VERDE" \
      /bin/sh -c 'cd "$1" && exec "$2" --historial HEAD~1' _ "$repo" "$SCRIPT_PATH"
    salida=$(cd "$repo" && "$SCRIPT_PATH" --arbol HEAD 2>&1)
    if printf '%s\n' "$salida" | grep -q -F -e "${fake_visible:0:6}"; then
      echo "FALLA: se marcó un valor del .env cuyo nombre no es sensible"
      fallas=$((fallas + 1))
    else
      echo "ok: ignora valores del .env con nombres no sensibles"
    fi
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
