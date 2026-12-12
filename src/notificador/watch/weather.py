"""Vigilancia de clima con el pronóstico horario de Open-Meteo.

Open-Meteo es una API pública documentada (atribución CC BY 4.0); por eso
`venue.clima.robots` viene en "exento" por defecto. El pedido trae el día del
evento y el siguiente, porque la ventana de un evento nocturno cruza la
medianoche.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from notificador.models import TZ_NAME, Event, RiesgoClima, Venue
from notificador.sources.base import Http

# Las horas de `hourly.time` llegan en hora local sin offset, en la zona que se
# pide en la URL (siempre Buenos Aires).
TZ = ZoneInfo(TZ_NAME)

# Open-Meteo pronostica hasta 16 días (hoy + 15): más allá no hay datos.
DIAS_MAX_PRONOSTICO = 15

URL_BASE = "https://api.open-meteo.com/v1/forecast"
VARIABLES = "precipitation_probability,precipitation,wind_gusts_10m,weather_code"


def url_pronostico(venue: Venue, dia: date) -> str:
    """URL del pronóstico horario para `dia` y el día siguiente."""
    return (
        f"{URL_BASE}?latitude={venue.lat}&longitude={venue.lon}"
        f"&hourly={VARIABLES}"
        "&timezone=America%2FArgentina%2FBuenos_Aires"
        f"&start_date={dia.isoformat()}&end_date={(dia + timedelta(days=1)).isoformat()}"
    )


def _a_local(dt: datetime) -> datetime:
    """Lleva un datetime a Buenos Aires; uno sin zona se toma como hora local."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=TZ)
    return dt.astimezone(TZ)


def _ventana(inicio: datetime, hora_confirmada: bool, tipo: str, venue: Venue) -> tuple[datetime, datetime]:
    """Intervalo semiabierto [desde, hasta) que se evalúa para el evento."""
    inicio = _a_local(inicio)
    if not hora_confirmada:
        # Sin hora conocida: la tarde y la noche del día del evento (12:00 a 24:00).
        dia = datetime.combine(inicio.date(), time(0, 0), tzinfo=TZ)
        return dia + timedelta(hours=12), dia + timedelta(hours=24)
    duracion = venue.duracion_horas.get(tipo, venue.duracion_horas.get("otro", 3.0))
    desde = inicio - timedelta(hours=venue.clima.horas_antes)
    hasta = inicio + timedelta(hours=duracion + venue.clima.horas_despues)
    return desde, hasta


def _fin_evento(inicio: datetime, hora_confirmada: bool, tipo: str, venue: Venue) -> datetime:
    """Momento a partir del cual el evento se considera pasado."""
    inicio = _a_local(inicio)
    if not hora_confirmada:
        return datetime.combine(inicio.date() + timedelta(days=1), time(0, 0), tzinfo=TZ)
    duracion = venue.duracion_horas.get(tipo, venue.duracion_horas.get("otro", 3.0))
    return inicio + timedelta(hours=duracion)


def _numero(valor: float) -> str:
    """Formato estable para el resumen: sin decimales si es entero, si no uno con coma."""
    redondeado = round(valor, 1)
    if redondeado == int(redondeado):
        return str(int(redondeado))
    return f"{redondeado:.1f}".replace(".", ",")


def _resumen(prob: int | None, mm: float | None, rafaga: float | None, tormenta: bool) -> str | None:
    """Texto legible y estable: mismos datos, mismo texto."""
    partes = []
    if prob is not None:
        partes.append(f"prob. lluvia {prob} %")
    if mm is not None:
        partes.append(f"{_numero(mm)} mm")
    if rafaga is not None:
        partes.append(f"ráfagas {_numero(rafaga)} km/h")
    if tormenta:
        partes.append("tormenta")
    return ", ".join(partes) or None


def evaluar(
    payload: dict, inicio: datetime, hora_confirmada: bool, tipo: str, venue: Venue
) -> RiesgoClima:
    """Evalúa el riesgo climático en la ventana del evento.

    Hay riesgo si en la ventana la probabilidad máxima de lluvia, la suma de
    precipitación o la ráfaga máxima alcanzan los umbrales de `venue.clima`, o si
    aparece un código de tormenta. Los valores `null` se ignoran.
    """
    cfg = venue.clima
    desde, hasta = _ventana(inicio, hora_confirmada, tipo, venue)
    horario = (payload or {}).get("hourly") or {}
    tiempos = horario.get("time") or []

    def serie(nombre: str) -> list:
        valores = horario.get(nombre) or []
        return list(valores) + [None] * (len(tiempos) - len(valores))

    probs, precs = serie("precipitation_probability"), serie("precipitation")
    rafagas, codigos = serie("wind_gusts_10m"), serie("weather_code")

    horas = 0
    prob_vals: list[float] = []
    prec_vals: list[float] = []
    rafaga_vals: list[float] = []
    tormenta = False
    for i, texto in enumerate(tiempos):
        momento = _a_local(datetime.fromisoformat(texto))
        if not (desde <= momento < hasta):
            continue
        horas += 1
        if probs[i] is not None:
            prob_vals.append(probs[i])
        if precs[i] is not None:
            prec_vals.append(precs[i])
        if rafagas[i] is not None:
            rafaga_vals.append(rafagas[i])
        if codigos[i] is not None and int(codigos[i]) in cfg.codigos_tormenta:
            tormenta = True

    if horas == 0:
        return RiesgoClima(hay_riesgo=False, horas_evaluadas=0)

    prob_max = int(round(max(prob_vals))) if prob_vals else None
    precipitacion = round(sum(prec_vals), 1) if prec_vals else None
    rafaga_max = round(max(rafaga_vals), 1) if rafaga_vals else None

    hay_riesgo = (
        tormenta
        or (prob_max is not None and prob_max >= cfg.prob_precipitacion)
        or (precipitacion is not None and precipitacion >= cfg.precipitacion_mm)
        or (rafaga_max is not None and rafaga_max >= cfg.rafagas_kmh)
    )
    return RiesgoClima(
        hay_riesgo=hay_riesgo,
        resumen=_resumen(prob_max, precipitacion, rafaga_max, tormenta),
        prob_max=prob_max,
        precipitacion_mm=precipitacion,
        rafaga_max=rafaga_max,
        tormenta=tormenta,
        horas_evaluadas=horas,
    )


def pronostico_evento(evento: Event, venue: Venue, http: Http, ahora: datetime) -> RiesgoClima | None:
    """Pide el pronóstico del día del evento y lo evalúa.

    Devuelve None (sin pedir nada) si el evento ya pasó o empieza en más de 15 días.
    Los errores de red se propagan: el pipeline los refleja en el estado de `open_meteo`.
    """
    inicio = _a_local(evento.fecha_hora_inicio)
    ahora = _a_local(ahora)
    if _fin_evento(inicio, evento.hora_confirmada, evento.tipo, venue) <= ahora:
        return None
    if inicio - ahora > timedelta(days=DIAS_MAX_PRONOSTICO):
        return None
    payload = http.get_json(
        url_pronostico(venue, inicio.date()),
        respetar_robots=(venue.clima.robots == "respetar"),
    )
    return evaluar(payload, inicio, evento.hora_confirmada, evento.tipo, venue)
