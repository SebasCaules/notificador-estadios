#!/usr/bin/env bash
# Instala (o desinstala) la tarea semanal de macOS que corre scripts/sincronizar_local.sh.
#
# Uso (desde cualquier carpeta):
#   scripts/instalar_tarea_local.sh                      instala o actualiza la tarea
#                                                        (los lunes a las 08:30)
#   scripts/instalar_tarea_local.sh --dia <día>          otro día: lunes, martes... domingo
#   scripts/instalar_tarea_local.sh --hora HH:MM         instala la tarea a esa hora
#   scripts/instalar_tarea_local.sh --destino <carpeta>  usa otra carpeta para la copia
#   scripts/instalar_tarea_local.sh --desinstalar        descarga la tarea y borra su plist
#   scripts/instalar_tarea_local.sh --desinstalar --borrar-copia
#                                                        además borra la copia y el registro
#   scripts/instalar_tarea_local.sh --simular <carpeta>  hace la copia en <carpeta>/copia y
#                                                        escribe ahí el plist y el registro,
#                                                        sin uv sync ni launchd (para probar)
#
# La tarea NO corre desde este repositorio de trabajo: macOS protege Escritorio,
# Documentos, Descargas e iCloud Drive, y una tarea de launchd que ejecuta /bin/bash no
# puede leer ahí. Por eso el instalador mantiene una copia de la tarea, un clon del
# último commit de este repositorio, en una carpeta no protegida:
#   ~/Library/Application Support/notificador-estadios   (copia de la tarea)
#   ~/Library/Logs/notificador-estadios/sincronizar.log   (registro)
#   ~/Library/LaunchAgents/com.notificador-estadios.sincronizar.plist
# Todas las rutas se calculan al ejecutar a partir de $HOME (ninguna ruta del equipo
# queda escrita en este script). Los cambios sin confirmar no viajan a la copia: para
# actualizar el código de la tarea, confirme los cambios y vuelva a correr el instalador.
# Las carpetas data/ y .venv/ y el archivo .env de la copia se conservan.
# Cada copia lleva la marca notificador.copia=true en su configuración git: el instalador
# solo actualiza o borra carpetas con esa marca (nunca otro clon del proyecto).
#
# La tarea corre /bin/bash <copia>/scripts/sincronizar_local.sh una vez por semana, el día y
# a la hora indicados, no corre al cargarse y deja la salida y los errores en el registro.
# Si la Mac estaba dormida a esa hora, launchd corre la tarea al despertar; si estaba
# apagada, esa corrida se pierde hasta la semana siguiente.
#
# Salida: 0 si terminó, 1 ante una falla, 2 ante un error de uso.
# Compatible con bash 3.2 (macOS).

ETIQUETA="com.notificador-estadios.sincronizar"
NOMBRE="notificador-estadios"

uso() {
  awk 'NR == 1 { next } /^#/ { sub(/^# ?/, ""); print; next } { exit }' "$0" | sed -n '1,14p'
}

error_uso() {
  echo "$1" >&2
  uso >&2
  exit 2
}

fallar() {
  echo "Error: $1" >&2
  exit "${2:-1}"
}

aviso() {
  echo "Aviso: $1" >&2
}

dia="lunes"
hora="08:30"
destino=""
desinstalar=0
borrar_copia=0
simular=""
while [ $# -gt 0 ]; do
  case "$1" in
    --dia)
      case "${2:-}" in
        ""|--*) error_uso "Falta el valor de --dia (lunes, martes... domingo)." ;;
      esac
      dia="$2"; shift ;;
    --hora)
      [ -n "${2:-}" ] || error_uso "Falta el valor de --hora (HH:MM)."
      hora="$2"; shift ;;
    --destino)
      case "${2:-}" in
        ""|--*) error_uso "Falta la carpeta de --destino." ;;
      esac
      destino="$2"; shift ;;
    --desinstalar) desinstalar=1 ;;
    --borrar-copia) borrar_copia=1 ;;
    --simular)
      case "${2:-}" in
        ""|--*) error_uso "Falta la carpeta de --simular." ;;
      esac
      simular="$2"; shift ;;
    -h|--help) uso; exit 0 ;;
    *) error_uso "Opción desconocida: $1" ;;
  esac
  shift
done

if [ "$borrar_copia" -eq 1 ] && [ "$desinstalar" -eq 0 ]; then
  error_uso "--borrar-copia solo se usa junto con --desinstalar."
fi

# ---------------------------------------------------------------- día y hora
# Weekday de launchd: 0 = domingo ... 6 = sábado.
case "$(printf '%s' "$dia" | tr '[:upper:]' '[:lower:]')" in
  domingo) dia_num=0; dia_txt="los domingos" ;;
  lunes) dia_num=1; dia_txt="los lunes" ;;
  martes) dia_num=2; dia_txt="los martes" ;;
  miercoles|miércoles) dia_num=3; dia_txt="los miércoles" ;;
  jueves) dia_num=4; dia_txt="los jueves" ;;
  viernes) dia_num=5; dia_txt="los viernes" ;;
  sabado|sábado) dia_num=6; dia_txt="los sábados" ;;
  *) error_uso "Día inválido: $dia (use lunes, martes, miércoles, jueves, viernes, sábado o domingo)." ;;
esac
case "$hora" in
  [0-9]:[0-5][0-9]|[0-1][0-9]:[0-5][0-9]|2[0-3]:[0-5][0-9]) ;;
  *) error_uso "Hora inválida: $hora (use HH:MM, de 00:00 a 23:59)." ;;
esac
hh=$((10#${hora%%:*}))
mm=$((10#${hora##*:}))
hora_txt=$(printf '%02d:%02d' "$hh" "$mm")

# --------------------------------------------------------------- utilidades

# Convierte una ruta (absoluta o relativa, exista o no) en una ruta absoluta física:
# resuelve los enlaces simbólicos de la parte que existe y los componentes "." y "..".
ruta_fisica() {
  local ruta="$1" actual parte candidato
  local -a partes
  case "$ruta" in
    /*) ;;
    *) ruta="$(pwd -P)/$ruta" ;;
  esac
  actual="/"
  IFS='/' read -r -a partes <<< "$ruta"
  for parte in ${partes[@]+"${partes[@]}"}; do
    case "$parte" in
      ""|.) continue ;;
      ..)
        actual=$(dirname "$actual")
        continue ;;
    esac
    if [ "$actual" = "/" ]; then
      candidato="/$parte"
    else
      candidato="$actual/$parte"
    fi
    if [ -d "$candidato" ]; then
      actual=$(cd "$candidato" 2>/dev/null && pwd -P) || return 1
    else
      actual="$candidato"
    fi
  done
  printf '%s\n' "$actual"
}

minusculas() {
  printf '%s' "$1" | tr '[:upper:]' '[:lower:]'
}

# ¿$1 es igual a $2 o está dentro de $2? (sin distinguir mayúsculas, como APFS)
dentro_de() {
  local a b
  a="$(minusculas "${1%/}")/"
  b="$(minusculas "${2%/}")/"
  case "$a" in
    "$b"*) return 0 ;;
  esac
  return 1
}

# Escapa los caracteres especiales de XML.
xml() {
  printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g' -e 's/"/\&quot;/g'
}

# Marca que el instalador escribe en la configuración git de cada copia que crea.
MARCA="notificador.copia"

# ¿La carpeta $1 es un repositorio git sin ningún commit y sin nada más que .git?
repo_vacio() {
  git -C "$1" rev-parse --verify -q HEAD >/dev/null 2>&1 && return 1
  [ "$(ls -A "$1" 2>/dev/null)" = ".git" ]
}

# ¿La carpeta $1 es una copia de la tarea? Solo lo es un repositorio git que lleva la
# marca del instalador, o uno sin commits que no contiene nada más que .git (una copia
# interrumpida justo al crearse). Otro clon del proyecto NO es una copia: el instalador
# no lo actualiza (descartaría sus cambios) ni lo borra.
es_copia() {
  [ -d "$1/.git" ] || return 1
  [ "$(git -C "$1" config --local --get "$MARCA" 2>/dev/null)" = "true" ] && return 0
  repo_vacio "$1"
}

# ---------------------------------------------------------------- ubicaciones
dir_script=$(cd "$(dirname "$0")" && pwd -P) || fallar "no se pudo ubicar el script."
raiz=$(cd "$dir_script/.." && pwd -P) || fallar "no se pudo ubicar la raíz del repositorio."

[ -n "${HOME:-}" ] || fallar "HOME no está definido."
casa="${HOME%/}"
casa_fisica=$(cd "$casa" 2>/dev/null && pwd -P) || casa_fisica="$casa"

if [ -n "$simular" ]; then
  [ -d "$simular" ] || fallar "no existe la carpeta de --simular: $simular" 2
  dir_simular=$(cd "$simular" && pwd -P) || fallar "no se pudo entrar a la carpeta de --simular." 2
  copia_defecto="$dir_simular/copia"
  copia_pedida="${destino:-$copia_defecto}"
  registro="$dir_simular/logs/sincronizar.log"
  dir_plist="$dir_simular"
else
  [ "$(uname -s)" = "Darwin" ] || fallar "esta tarea es para macOS (launchd)."
  copia_defecto="$casa/Library/Application Support/$NOMBRE"
  copia_pedida="${destino:-$copia_defecto}"
  registro="$casa/Library/Logs/$NOMBRE/sincronizar.log"
  dir_plist="$casa/Library/LaunchAgents"
fi
plist="$dir_plist/$ETIQUETA.plist"
dir_registro=$(dirname "$registro")
dominio="gui/$(id -u)"

copia=$(ruta_fisica "$copia_pedida") || fallar "no se pudo resolver la carpeta de la copia: $copia_pedida"

# La copia no puede quedar en una carpeta protegida por macOS (TCC).
for protegida in "Desktop" "Documents" "Downloads" "Library/Mobile Documents"; do
  for base in "$casa" "$casa_fisica"; do
    if dentro_de "$copia" "$base/$protegida"; then
      case "$protegida" in
        Desktop) nombre_carpeta="Escritorio" ;;
        Documents) nombre_carpeta="Documentos" ;;
        Downloads) nombre_carpeta="Descargas" ;;
        *) nombre_carpeta="iCloud Drive" ;;
      esac
      fallar "la copia de la tarea no puede estar dentro de $nombre_carpeta ($copia): macOS no deja que una tarea de launchd lea ahí. Elija otra carpeta con --destino o use la ruta por defecto."
    fi
  done
done

# Ni dentro del repositorio de trabajo, ni conteniéndolo.
if dentro_de "$copia" "$raiz" || dentro_de "$raiz" "$copia"; then
  fallar "la copia de la tarea no puede estar dentro del repositorio de trabajo ni contenerlo ($copia)."
fi

# ¿Sigue cargada la tarea en launchd?
cargada() {
  launchctl print "$dominio/$ETIQUETA" >/dev/null 2>&1
}

descargar() {
  # Ignora el error si la tarea no estaba cargada.
  launchctl bootout "$dominio/$ETIQUETA" >/dev/null 2>&1 || true
}

# ---------------------------------------------------------------- desinstalar
if [ "$desinstalar" -eq 1 ]; then
  if [ -n "$simular" ]; then
    echo "Simulación: no se toca launchd."
  else
    descargar
    i=0
    while cargada && [ "$i" -lt 10 ]; do
      sleep 1
      i=$((i + 1))
    done
    if cargada; then
      fallar "la tarea $ETIQUETA sigue cargada en launchd (¿sesión sin interfaz gráfica, como SSH?); no se borró el plist. Vuelva a intentarlo desde una sesión de la Mac."
    fi
    echo "Tarea $ETIQUETA descargada."
  fi
  # Sin --destino, la copia que vale es la que usa el plist instalado (pudo instalarse
  # con otro --destino): se lee su WorkingDirectory antes de borrarlo.
  if [ -z "$destino" ] && [ -f "$plist" ] && command -v plutil >/dev/null 2>&1; then
    copia_plist=$(plutil -extract WorkingDirectory raw -o - "$plist" 2>/dev/null) || copia_plist=""
    if [ -n "$copia_plist" ]; then
      copia_plist=$(ruta_fisica "$copia_plist") || copia_plist=""
    fi
    if [ -n "$copia_plist" ] && [ "$copia_plist" != "$copia" ]; then
      if dentro_de "$copia_plist" "$raiz" || dentro_de "$raiz" "$copia_plist"; then
        aviso "el plist apunta a una copia dentro del repositorio de trabajo o que lo contiene ($copia_plist); se ignora."
      else
        copia="$copia_plist"
        echo "Copia de la tarea según el plist instalado: $copia"
      fi
    fi
  fi
  copia_defecto_fisica=$(ruta_fisica "$copia_defecto") || copia_defecto_fisica="$copia_defecto"
  if [ -f "$plist" ]; then
    rm -f "$plist" || fallar "no se pudo borrar el plist ($plist)."
    echo "Plist borrado: $plist"
  else
    echo "No había plist que borrar ($plist)."
  fi
  if [ "$borrar_copia" -eq 1 ]; then
    if [ -d "$copia" ]; then
      command -v git >/dev/null 2>&1 || fallar "no se encontró git en el PATH; no se borró la copia ($copia)."
      es_copia "$copia" || fallar "$copia no es una copia creada por este instalador (no tiene su marca $MARCA); no se borró."
      rm -rf "$copia" || fallar "no se pudo borrar la copia ($copia)."
      echo "Copia de la tarea borrada: $copia"
    else
      echo "No había copia que borrar ($copia)."
    fi
    if [ -f "$registro" ]; then
      rm -f "$registro" || fallar "no se pudo borrar el registro ($registro)."
      echo "Registro borrado: $registro"
    fi
    rmdir "$dir_registro" 2>/dev/null || true
  else
    [ -d "$copia" ] && echo "La copia de la tarea queda en: $copia"
    [ -f "$registro" ] && echo "El registro queda en: $registro"
    if [ -d "$copia" ] || [ -f "$registro" ]; then
      # El plist ya no existe: si la copia no está en la ruta por defecto, hay que nombrarla.
      opcion_destino=""
      if [ -d "$copia" ] && [ "$copia" != "$copia_defecto_fisica" ]; then
        opcion_destino=" --destino \"$copia\""
      fi
      if [ -n "$simular" ]; then
        echo "Para borrarlos también: $0 --simular <carpeta> --desinstalar --borrar-copia$opcion_destino"
      else
        echo "Para borrarlos también: $0 --desinstalar --borrar-copia$opcion_destino"
      fi
    fi
  fi
  exit 0
fi

# ------------------------------------------------------- copia de la tarea
command -v git >/dev/null 2>&1 || fallar "no se encontró git en el PATH."
top=$(git -C "$raiz" rev-parse --show-toplevel 2>/dev/null) || fallar "el script no está dentro de un repositorio git."
top=$(cd "$top" && pwd -P)
[ "$top" = "$raiz" ] || fallar "el script no está en la carpeta scripts/ de la raíz de un repositorio git."
commit=$(git -C "$raiz" rev-parse --verify -q HEAD) || fallar "el repositorio no tiene ningún commit."
commit_corto=$(git -C "$raiz" rev-parse --short HEAD)

# Antes de tocar la carpeta de la copia: el último commit debe traer los dos scripts.
for necesario in scripts/sincronizar_local.sh scripts/auditar_secretos.sh; do
  git -C "$raiz" cat-file -e "HEAD:$necesario" 2>/dev/null \
    || fallar "el último commit ($commit_corto) no tiene $necesario: confírmelo en el repositorio y vuelva a correr el instalador (no se tocó la copia)."
done

if [ -n "$(git -C "$raiz" status --porcelain 2>/dev/null)" ]; then
  aviso "el repositorio tiene cambios sin confirmar (o archivos nuevos): NO viajan a la copia de la tarea, que usa el último commit ($commit_corto)."
fi

# URL de origin: puede traer credenciales incrustadas, así que nunca se imprime.
url_origin=$(git -C "$raiz" config --get remote.origin.url 2>/dev/null)
url_push=$(git -C "$raiz" config --get remote.origin.pushurl 2>/dev/null)
# Una ruta local relativa se resuelve desde la raíz del repositorio de trabajo.
absoluta_local() {
  case "$1" in
    ""|/*|*://*|*:*) printf '%s' "$1" ;;
    *) if [ -e "$raiz/$1" ]; then (cd "$raiz/$1" && pwd -P); else printf '%s' "$1"; fi ;;
  esac
}
url_origin=$(absoluta_local "$url_origin")
url_push=$(absoluta_local "$url_push")
if [ -z "$url_origin" ]; then
  if [ -n "$simular" ]; then
    aviso "el repositorio no tiene un remoto 'origin'; la copia queda sin origin (la tarea real lo necesita)."
  else
    fallar "el repositorio no tiene un remoto 'origin': la tarea lo necesita para sincronizar."
  fi
fi

# La carpeta de la copia debe no existir, estar vacía o ser ya una copia de la tarea
# (con la marca del instalador): nunca se convierte en copia una carpeta con otro
# contenido, ni otro clon del proyecto (el checkout forzado descartaría sus cambios).
if [ -e "$copia" ] || [ -L "$copia" ]; then
  [ -d "$copia" ] || fallar "$copia existe y no es una carpeta."
  if [ -d "$copia/.git" ]; then
    es_copia "$copia" \
      || fallar "$copia es un repositorio git que este instalador no creó (no tiene su marca $MARCA); no se tocó. Elija otra carpeta con --destino."
  elif [ -n "$(ls -A "$copia" 2>/dev/null)" ]; then
    fallar "$copia no está vacía y no es una copia de la tarea; elija otra carpeta con --destino."
  fi
fi

mkdir -p "$copia" || fallar "no se pudo crear la carpeta de la copia ($copia)."
if [ ! -d "$copia/.git" ]; then
  git init -q "$copia" || fallar "no se pudo crear el repositorio de la copia ($copia)."
fi
# La marca va antes que cualquier otro paso: si algo falla después, la próxima corrida
# reconoce la copia y la reanuda, y --desinstalar --borrar-copia la puede limpiar.
git -C "$copia" config --local "$MARCA" true || fallar "no se pudo marcar la copia ($copia)."
if [ -n "$(git -C "$copia" status --porcelain --untracked-files=no 2>/dev/null)" ]; then
  aviso "la copia tenía cambios en archivos del repositorio; se descartan al ponerla en el último commit."
fi
git -C "$copia" fetch -q "$raiz" HEAD || fallar "no se pudo traer el último commit a la copia."
git -C "$copia" checkout -q -f --detach FETCH_HEAD || fallar "no se pudo poner la copia en el último commit."
[ "$(git -C "$copia" rev-parse HEAD)" = "$commit" ] || fallar "la copia no quedó en el commit $commit_corto."

if [ -n "$url_origin" ]; then
  if git -C "$copia" config --get remote.origin.url >/dev/null 2>&1; then
    git -C "$copia" remote set-url origin "$url_origin" >/dev/null 2>&1
  else
    git -C "$copia" remote add origin "$url_origin" >/dev/null 2>&1
  fi || fallar "no se pudo configurar el remoto origin de la copia."
  if [ -n "$url_push" ]; then
    git -C "$copia" config remote.origin.pushurl "$url_push" >/dev/null 2>&1 \
      || fallar "no se pudo configurar la URL de envío de origin en la copia."
  else
    git -C "$copia" config --unset remote.origin.pushurl >/dev/null 2>&1 || true
  fi
fi

for necesario in scripts/sincronizar_local.sh scripts/auditar_secretos.sh; do
  [ -f "$copia/$necesario" ] || fallar "la copia no tiene $necesario: confírmelo en el repositorio y vuelva a correr el instalador."
done
mkdir -p "$copia/data" || fallar "no se pudo crear la carpeta data/ de la copia."
echo "Copia de la tarea en el commit $commit_corto: $copia"

# ---------------------------------------------------------- entorno de la copia
if [ -z "$simular" ]; then
  command -v uv >/dev/null 2>&1 || fallar "no se encontró uv en el PATH; la tarea no se cargó."
  echo "Preparando el entorno de la copia (uv sync --frozen)..."
  if ! (cd "$copia" && uv sync --frozen); then
    fallar "uv sync --frozen falló en la copia; la tarea no se cargó."
  fi
else
  echo "Simulación: no se corre uv sync."
fi

# ------------------------------------------------------------------- plist
mkdir -p "$dir_registro" || fallar "no se pudo crear la carpeta del registro ($dir_registro)."
mkdir -p "$dir_plist" || fallar "no se pudo crear la carpeta del plist ($dir_plist)."
tmp_plist=$(mktemp "$dir_plist/.$ETIQUETA.XXXXXX") || fallar "no se pudo crear un archivo temporal para el plist."
cat > "$tmp_plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>Label</key>
	<string>$ETIQUETA</string>
	<key>ProgramArguments</key>
	<array>
		<string>/bin/bash</string>
		<string>$(xml "$copia/scripts/sincronizar_local.sh")</string>
	</array>
	<key>WorkingDirectory</key>
	<string>$(xml "$copia")</string>
	<key>EnvironmentVariables</key>
	<dict>
		<key>NOTIFICADOR_REGISTRO</key>
		<string>$(xml "$registro")</string>
	</dict>
	<key>StartCalendarInterval</key>
	<dict>
		<key>Weekday</key>
		<integer>$dia_num</integer>
		<key>Hour</key>
		<integer>$hh</integer>
		<key>Minute</key>
		<integer>$mm</integer>
	</dict>
	<key>StandardOutPath</key>
	<string>$(xml "$registro")</string>
	<key>StandardErrorPath</key>
	<string>$(xml "$registro")</string>
	<key>RunAtLoad</key>
	<false/>
</dict>
</plist>
PLIST
if command -v plutil >/dev/null 2>&1; then
  if ! plutil -lint "$tmp_plist" >/dev/null; then
    rm -f "$tmp_plist"
    fallar "el plist generado no es válido; no se instaló."
  fi
elif [ -z "$simular" ]; then
  rm -f "$tmp_plist"
  fallar "no se encontró plutil para validar el plist; no se instaló."
fi
chmod 644 "$tmp_plist"
mv -f "$tmp_plist" "$plist" || { rm -f "$tmp_plist"; fallar "no se pudo escribir el plist ($plist)."; }

# ------------------------------------------------------------------ cargar
if [ -n "$simular" ]; then
  echo "Simulación: launchd no se tocó."
else
  descargar
  i=0
  while cargada && [ "$i" -lt 10 ]; do
    sleep 1
    i=$((i + 1))
  done
  if ! launchctl bootstrap "$dominio" "$plist"; then
    echo "launchctl bootstrap falló; se reintenta en 2 s..." >&2
    sleep 2
    launchctl bootstrap "$dominio" "$plist" \
      || fallar "launchctl bootstrap falló: la tarea no quedó cargada (el plist queda en $plist)."
  fi
fi

# ----------------------------------------------------------------- resumen
echo ""
if [ -n "$simular" ]; then
  echo "Tarea $ETIQUETA simulada: $dia_txt a las $hora_txt."
else
  echo "Tarea $ETIQUETA instalada: $dia_txt a las $hora_txt."
fi
echo "Copia de la tarea: $copia"
echo "Registro:          $registro"
echo "Plist:             $plist"
echo "Para probarla ahora: launchctl kickstart -p $dominio/$ETIQUETA"
echo "Para actualizar el código de la tarea: confirme los cambios en el repositorio y vuelva"
echo "a correr este instalador (la copia usa siempre el último commit)."
if [ ! -f "$copia/.env" ] && [ -f "$raiz/.env" ]; then
  echo ""
  echo "Nota: la copia no tiene .env. Si la tarea necesita sus variables (por ejemplo, para"
  echo "que la auditoría busque sus valores), copie el .env del repositorio a la copia."
fi
exit 0
