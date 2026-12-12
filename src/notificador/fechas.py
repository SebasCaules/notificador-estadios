"""Utilidades de fechas: todo se devuelve como `datetime` con zona de Buenos Aires.

Convención del proyecto: si una fuente no informa la hora, el evento va a las 00:00
locales (y quien arma el ítem marca `hora_confirmada=False`).
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from notificador.models import TZ_NAME

TZ = ZoneInfo(TZ_NAME)

MESES = {
    "enero": 1,
    "febrero": 2,
    "marzo": 3,
    "abril": 4,
    "mayo": 5,
    "junio": 6,
    "julio": 7,
    "agosto": 8,
    "septiembre": 9,
    "setiembre": 9,
    "octubre": 10,
    "noviembre": 11,
    "diciembre": 12,
}


def ahora_local() -> datetime:
    """Momento actual en Buenos Aires."""
    return datetime.now(TZ)


def a_local(dt: datetime) -> datetime:
    """Convierte un `datetime` con zona a Buenos Aires. Uno sin zona es un error."""
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        raise ValueError(f"datetime sin zona horaria: {dt!r}")
    return dt.astimezone(TZ)


def _fromiso(s: str) -> datetime:
    texto = s.strip()
    try:
        return datetime.fromisoformat(texto)
    except ValueError as exc:
        raise ValueError(f"fecha ISO inválida: {s!r}") from exc


def desde_utc_iso(s: str) -> datetime:
    """ISO en UTC ("2027-02-25T23:00:00Z", "2027-01-19T20:00Z") → hora de Buenos Aires.

    Si la cadena no trae zona se asume UTC (p. ej. `strTimestamp` de TheSportsDB); si trae
    otro offset explícito, se respeta.
    """
    dt = _fromiso(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return a_local(dt)


def local_naive(s: str, fmt: str | None = None) -> datetime:
    """Hora local sin zona ("2026-12-06 19:00:00") → `datetime` con zona de Buenos Aires.

    Con `fmt` se usa `strptime`; sin él, `fromisoformat`. Si la cadena trae zona, se convierte.
    """
    if fmt:
        try:
            dt = datetime.strptime(s.strip(), fmt)
        except ValueError as exc:
            raise ValueError(f"fecha {s!r} no cumple el formato {fmt!r}") from exc
    else:
        dt = _fromiso(s)
    if dt.tzinfo is not None:
        return a_local(dt)
    return dt.replace(tzinfo=TZ)


_ISO_FECHA = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})")
_DMY = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})$")
_COMPACTA = re.compile(r"^(\d{4})(\d{2})(\d{2})$")


def solo_fecha(d: date | str) -> datetime:
    """Fecha sin hora → 00:00 locales.

    Acepta `date`, "2027-02-05" (también con hora detrás: solo se toma la fecha),
    "05/02/2027" (día/mes/año) y "20270205". Un `datetime` con zona se pasa antes a
    hora local para tomar su día.
    """
    if isinstance(d, datetime):
        dia = a_local(d).date() if d.tzinfo is not None else d.date()
    elif isinstance(d, date):
        dia = d
    else:
        texto = str(d).strip()
        try:
            if m := _ISO_FECHA.match(texto):
                dia = date(int(m[1]), int(m[2]), int(m[3]))
            elif m := _DMY.match(texto):
                dia = date(int(m[3]), int(m[2]), int(m[1]))
            elif m := _COMPACTA.match(texto):
                dia = date(int(m[1]), int(m[2]), int(m[3]))
            else:
                raise ValueError(f"formato de fecha no reconocido: {d!r}")
        except ValueError as exc:
            raise ValueError(f"fecha inválida: {d!r}") from exc
    return datetime(dia.year, dia.month, dia.day, tzinfo=TZ)


# --------------------------------------------------------------- fechas en español

_NOMBRES_MES = "|".join(sorted(MESES, key=len, reverse=True))
# Sobre texto normalizado (minúsculas, sin acentos, puntuación → espacio):
#   "23 25 27 y 29 de marzo", "5 y 6 de junio", "15 de enero de 2027", "del 5 al 7 de junio"
_DIA = r"\d{1,2}(?:ro|er|o)?"
_PATRON_FECHAS = re.compile(
    rf"\b(?P<dias>(?:{_DIA}\s+(?:(?:y|e|al|a)\s+)?)*{_DIA})"
    rf"\s+de\s+(?P<mes>{_NOMBRES_MES})\b"
    rf"(?:\s+(?:de\s+|del\s+)?(?P<anio>\d{{4}})\b)?"
)
_TOKEN_DIA = re.compile(r"(\d{1,2})(?:ro|er|o)?|(al|a)\b")


def _dias_de(grupo: str) -> list[int]:
    """Lista de días de un grupo como "23 25 27 y 29" o "5 al 7" (rango inclusivo)."""
    dias: list[int] = []
    rango = False
    for m in _TOKEN_DIA.finditer(grupo):
        if m[2]:
            rango = bool(dias)
            continue
        n = int(m[1])
        if rango and dias and dias[-1] < n:
            dias.extend(range(dias[-1] + 1, n + 1))
        else:
            dias.append(n)
        rango = False
    return dias


def _proxima(mes: int, dia: int, limite: date, anio_base: int) -> date | None:
    """Primera fecha (mes, día) con año ≥ `anio_base` que no sea anterior a `limite`."""
    for anio in range(anio_base, anio_base + 9):  # 9 años alcanzan para un 29 de febrero
        try:
            candidata = date(anio, mes, dia)
        except ValueError:
            continue
        if candidata >= limite:
            return candidata
    return None


def parsear_fechas_es(texto: str, ahora: datetime) -> list[date]:
    """Extrae fechas escritas en español de un texto libre.

    "25 de Febrero" → 1 fecha; "23, 25, 27 y 29 de Marzo" → 4; "5 y 6 de junio" → 2;
    "15 de Enero de 2027" usa el año explícito. Sin año: la próxima ocurrencia con fecha
    ≥ `ahora − 30 días` (así un show de hace una semana no salta al año siguiente).
    También acepta guiones ("milo-j-5-de-junio") y rangos ("del 5 al 7 de junio").
    Devuelve fechas únicas en orden ascendente; texto sin fechas → `[]`.
    """
    # Import local para no crear un ciclo si venue_match llegara a usar fechas.
    from notificador.venue_match import normalizar

    if not texto:
        return []
    base = a_local(ahora).date() if ahora.tzinfo is not None else ahora.date()
    limite = base - timedelta(days=30)
    encontradas: set[date] = set()
    for m in _PATRON_FECHAS.finditer(normalizar(texto)):
        mes = MESES[m["mes"]]
        for dia in _dias_de(m["dias"]):
            if m["anio"]:
                try:
                    encontradas.add(date(int(m["anio"]), mes, dia))
                except ValueError:
                    continue
            else:
                fecha = _proxima(mes, dia, limite, base.year)
                if fecha:
                    encontradas.add(fecha)
    return sorted(encontradas)


# ------------------------------------------------------------------- serialización


def iso(dt: datetime) -> str:
    """ISO-8601 en hora de Buenos Aires, con offset y sin microsegundos."""
    return a_local(dt).replace(microsecond=0).isoformat()


def desde_iso(s: str) -> datetime:
    """Inversa de `iso`. Acepta cualquier offset (y "Z"); sin zona se asume hora local."""
    dt = _fromiso(s)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=TZ)
    return a_local(dt)


_DURACION = re.compile(r"^\s*(\d+)\s*([hdw])\s*$", re.IGNORECASE)
_UNIDADES = {"h": "hours", "d": "days", "w": "weeks"}


def parsear_duracion(s: str) -> timedelta:
    """"36h", "7d", "2w" → `timedelta`. Cualquier otro formato → ValueError."""
    m = _DURACION.match(s or "")
    if not m:
        raise ValueError(f"duración inválida: {s!r} (usar p. ej. 36h, 7d o 2w)")
    return timedelta(**{_UNIDADES[m[2].lower()]: int(m[1])})
