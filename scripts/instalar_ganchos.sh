#!/usr/bin/env bash
# Instala el gancho pre-push que corre scripts/auditar_secretos.sh antes de cada envío.
#
# Uso (desde cualquier carpeta dentro del repositorio):
#   scripts/instalar_ganchos.sh            instala el gancho
#   scripts/instalar_ganchos.sh --forzar   reemplaza un pre-push ajeno (guarda una copia)
#
# Por cada ref que se va a enviar, el gancho revisa el árbol del commit y el historial
# nuevo (todo el historial de la ref si el remoto aún no tiene la rama) y bloquea el
# envío si la auditoría encuentra algo. Compatible con bash 3.2 (macOS) y con Linux.

MARCA="gancho-auditar-secretos"

forzar=0
case "${1:-}" in
  "") ;;
  --forzar) forzar=1 ;;
  -h|--help) sed -n '3,6p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
  *) echo "Opción desconocida: $1" >&2; exit 2 ;;
esac

git rev-parse --git-dir >/dev/null 2>&1 || { echo "No es un repositorio git." >&2; exit 2; }
raiz=$(git rev-parse --show-toplevel) || exit 2
if [ ! -x "$raiz/scripts/auditar_secretos.sh" ]; then
  echo "Falta scripts/auditar_secretos.sh (o no es ejecutable)." >&2
  exit 2
fi

gancho=$(git rev-parse --git-path hooks/pre-push) || exit 2
case "$gancho" in
  /*) ;;
  *) gancho="$(pwd)/$gancho" ;;
esac
mkdir -p "$(dirname "$gancho")" || exit 2

if [ -e "$gancho" ] && ! grep -q "$MARCA" "$gancho" 2>/dev/null; then
  if [ "$forzar" -ne 1 ]; then
    echo "Ya existe un gancho pre-push que no es de esta auditoría." >&2
    echo "Revíselo o vuelva a correr con --forzar (se guarda una copia como pre-push.anterior)." >&2
    exit 1
  fi
  cp "$gancho" "$gancho.anterior" || exit 2
fi

cat > "$gancho" <<'GANCHO'
#!/usr/bin/env bash
# gancho-auditar-secretos: instalado por scripts/instalar_ganchos.sh.
# Bloquea el envío si scripts/auditar_secretos.sh encuentra secretos, archivos que no
# deben publicarse o datos del equipo local. Para saltarlo en una emergencia:
# git push --no-verify (no recomendado en un repositorio abierto).

raiz=$(git rev-parse --show-toplevel) || exit 1
auditor="$raiz/scripts/auditar_secretos.sh"

bloquear() {
  echo "" >&2
  echo "ENVÍO BLOQUEADO: $1" >&2
  echo "Corrija los hallazgos de arriba (o reescriba el historial) y vuelva a intentar." >&2
  exit 1
}

[ -x "$auditor" ] || bloquear "no se encontró scripts/auditar_secretos.sh ejecutable."

fallo=0
while read -r ref_local sha_local ref_remota sha_remota; do
  [ -n "$sha_local" ] || continue
  # Borrado de una rama remota: no se envía contenido.
  case "$sha_local" in
    *[!0]*) ;;
    *) continue ;;
  esac
  echo "pre-push: auditando $ref_local -> $ref_remota" >&2

  if ! "$auditor" --arbol "$sha_local" </dev/null >&2; then
    fallo=1
  fi

  rango="$sha_local"
  case "$sha_remota" in
    *[!0]*)
      # El remoto ya tiene la rama: solo lo nuevo. Si su commit no existe en local
      # (por ejemplo, tras un push forzado ajeno), se revisa todo el historial.
      if git cat-file -e "$sha_remota^{commit}" 2>/dev/null; then
        rango="$sha_remota..$sha_local"
      fi
      ;;
  esac
  if ! "$auditor" --historial "$rango" </dev/null >&2; then
    fallo=1
  fi
done

[ "$fallo" -eq 0 ] || bloquear "la auditoría de secretos encontró problemas."
exit 0
GANCHO

chmod +x "$gancho" || exit 2
echo "Gancho pre-push instalado: $(git rev-parse --git-path hooks/pre-push)"
