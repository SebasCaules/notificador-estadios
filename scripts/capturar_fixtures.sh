#!/usr/bin/env bash
# Vuelve a descargar los 32 fixtures de los tests (copias de páginas de terceros).
#
# Los fixtures NO se publican con el repositorio: quedan solo en el disco local. Sin ellos,
# los tests que los necesitan se saltan. Este script los recrea en `tests/fixtures/` (o en la
# carpeta que indique NOTIFICADOR_FIXTURES_DIR, la misma variable que lee tests/conftest.py).
#
# Uso, desde cualquier carpeta:
#   scripts/capturar_fixtures.sh
#
# Cortesía con los sitios: User-Agent identificable, pausa de 1,6 s entre pedidos (los
# pedidos están agrupados por host) y 10 s antes de la agenda de daleplay.la, cuyo robots.txt
# declara Crawl-delay: 10. Un error aislado (por ejemplo, un 403) no corta la descarga: se
# informa el código HTTP de cada archivo y el archivo anterior, si existía, no se toca.
#
# Las URLs reproducen la captura original del 2026-12-12 (meses de River, fechas del
# pronóstico y consultas de Google News). Los tests corren "a esa hora" (AHORA en
# tests/conftest.py): una captura nueva trae datos de otro día y puede requerir ajustar
# las aserciones.

set -u

RAIZ="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DESTINO="${NOTIFICADOR_FIXTURES_DIR:-$RAIZ/tests/fixtures}"
UA="notificador-estadios/0.1 (prototipo personal; scraping respetuoso)"
PAUSA_HOST=1.6
PAUSA_DALEPLAY=10

AA="https://www.allaccess.com.ar"
LN="https://www.livenation.lat/__api/search/events?location=Buenos%20Aires"
DF="https://www.dfentertainment.com"
DP="https://daleplay.la"
IH="https://indiehoy.com"
RP="https://www.riverplate.com/api/v1/sports/opta/matches?sport_id=1"
ESPN="https://www.espn.com.ar/futbol/equipo"
TSDB="https://www.thesportsdb.com/api/v1/json/123"
GN="https://news.google.com"
GN_PARAMS="hl=es-419&gl=AR&ceid=AR:es-419"
OM="https://api.open-meteo.com/v1/forecast?latitude=-34.5453&longitude=-58.4498"
OM_PARAMS="hourly=precipitation_probability,precipitation,wind_gusts_10m,weather_code&timezone=America%2FArgentina%2FBuenos_Aires"

# ruta del fixture (relativa a DESTINO) | URL. Agrupados por host, en el orden de descarga.
FIXTURES=(
  "allaccess/robots.txt|$AA/robots.txt"
  "allaccess/venue_estadio-river.html|$AA/venue/estadio-river"
  "allaccess/event_karol-g.html|$AA/event/karol-g"
  "allaccess/event_foo-fighters.html|$AA/event/foo-fighters"
  "allaccess/event_u2.html|$AA/event/u2"
  "allaccess/event_milo-j-5-de-junio.html|$AA/event/milo-j-5-de-junio"

  "livenation/events_p1.json|$LN"
  "livenation/events_p2.json|$LN&page=2"

  "df/shows.html|$DF/shows"
  "df/venue_estadio-river-plate.html|$DF/venues/estadio-river-plate"
  "df/show_u2.html|$DF/shows/u2"
  "df/show_foo-fighters.html|$DF/shows/foo-fighters"
  "df/show_rush.html|$DF/shows/rush"

  "daleplay/robots.txt|$DP/robots.txt"
  "daleplay/agenda.html|$DP/live-shows/live/"

  "indiehoy/estadio-river-plate.ics|$IH/lugares/estadio-river-plate/ical/"

  "river/matches_2026-11.json|$RP&month=11&year=2026&limit=31"
  "river/matches_2026-12.json|$RP&month=12&year=2026&limit=31"
  "river/matches_2027-1.json|$RP&month=1&year=2027&limit=31"

  "espn/calendario_river.html|$ESPN/calendario/_/id/16/river-plate"
  "espn/calendario_argentina.html|$ESPN/calendario/_/id/202/argentina"
  "espn/resultados_river.html|$ESPN/resultados/_/id/16/river-plate"
  "espn/resultados_argentina.html|$ESPN/resultados/_/id/202/argentina"

  "thesportsdb/eventsnext_135171.json|$TSDB/eventsnext.php?id=135171"
  "thesportsdb/eventsnext_134509.json|$TSDB/eventsnext.php?id=134509"
  "thesportsdb/eventslast_135171.json|$TSDB/eventslast.php?id=135171"

  # Consultas: "Foo Fighters" (River OR Monumental) when:14d
  #            "Inter Miami" River when:30d
  #            River Monumental (suspendido OR reprogramado OR postergado) when:30d
  "google_news/robots.txt|$GN/robots.txt"
  "google_news/rss_foo_fighters.xml|$GN/rss/search?q=%22Foo%20Fighters%22%20%28River%20OR%20Monumental%29%20when%3A14d&$GN_PARAMS"
  "google_news/rss_inter_miami.xml|$GN/rss/search?q=%22Inter%20Miami%22%20River%20when%3A30d&$GN_PARAMS"
  "google_news/rss_suspendido.xml|$GN/rss/search?q=River%20Monumental%20%28suspendido%20OR%20reprogramado%20OR%20postergado%29%20when%3A30d&$GN_PARAMS"

  # 2d: el día siguiente a la captura y el posterior; 16d: el horizonte completo.
  "open_meteo/forecast_2d.json|$OM&$OM_PARAMS&start_date=2026-12-13&end_date=2026-12-14"
  "open_meteo/forecast_16d.json|$OM&$OM_PARAMS&forecast_days=16"
)

host_de() {
  local sin_esquema="${1#*://}"
  printf '%s' "${sin_esquema%%/*}"
}

ok=0
fallas=0
host_anterior=""

echo "Destino: $DESTINO"
for entrada in "${FIXTURES[@]}"; do
  ruta="${entrada%%|*}"
  url="${entrada#*|}"
  host="$(host_de "$url")"

  if [ "$ruta" = "daleplay/agenda.html" ]; then
    sleep "$PAUSA_DALEPLAY"
  elif [ "$host" = "$host_anterior" ]; then
    sleep "$PAUSA_HOST"
  fi
  host_anterior="$host"

  archivo="$DESTINO/$ruta"
  mkdir -p "$(dirname "$archivo")"
  temporal="$archivo.descarga"

  codigo="$(curl --compressed --silent --show-error --location --max-time 30 \
    --user-agent "$UA" --output "$temporal" --write-out '%{http_code}' "$url")"
  estado_curl=$?

  if [ "$estado_curl" -eq 0 ] && [ "$codigo" = "200" ]; then
    mv "$temporal" "$archivo"
    ok=$((ok + 1))
    printf '%s  %s\n' "$codigo" "$ruta"
  else
    rm -f "$temporal"
    fallas=$((fallas + 1))
    printf '%s  %s  (falló: curl=%s; se conserva el archivo anterior si existía)\n' \
      "${codigo:-000}" "$ruta" "$estado_curl"
  fi
done

echo "Descargados: $ok de ${#FIXTURES[@]}. Fallas: $fallas."
[ "$fallas" -eq 0 ]
