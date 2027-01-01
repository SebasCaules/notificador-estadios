"""Modelos de datos compartidos (contrato entre módulos).

Todas las fechas son `datetime` con zona horaria America/Argentina/Buenos_Aires.
Cuando una fuente no informa la hora, `inicio` va a las 00:00 locales y
`hora_confirmada` es False.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

TZ_NAME = "America/Argentina/Buenos_Aires"

Tipo = Literal["partido", "recital", "otro"]
Estado = Literal[
    "confirmado", "posible_cambio", "reprogramado", "suspendido", "cancelado", "finalizado"
]
Confianza = Literal["oficial", "secundaria"]
EstadoFuente = Literal["ok", "sin_eventos_venue", "vacia", "error", "deshabilitada"]
EstadoReportado = Literal["programado", "reprogramado", "suspendido", "cancelado", "finalizado"]
Robots = Literal["respetar", "exento"]


# ---------------------------------------------------------------- configuración


class FuenteConfig(BaseModel):
    id: str  # nombre en el registro de fuentes, p. ej. "allaccess"
    habilitada: bool = True
    confianza: Confianza = "oficial"
    prioridad: int = 100  # número menor = manda más
    robots: Robots = "respetar"
    params: dict[str, Any] = Field(default_factory=dict)


class ClimaConfig(BaseModel):
    robots: Robots = "exento"
    prob_precipitacion: int = 60
    precipitacion_mm: float = 10.0
    rafagas_kmh: float = 60.0
    codigos_tormenta: list[int] = Field(default_factory=lambda: [95, 96, 97, 99])
    horas_antes: int = 2
    horas_despues: int = 4


class DedupConfig(BaseModel):
    umbral_similitud: int = 80
    tolerancia_dias: int = 0
    tolerancia_dias_partido: int = 3  # solo partidos, entre los mismos equipos


class NoticiasConfig(BaseModel):
    dias: int = 14
    robots: Robots = "exento"
    terminos_venue: list[str] = Field(default_factory=lambda: ["River", "Monumental"])
    keywords: list[str] = Field(default_factory=list)


class Venue(BaseModel):
    id: str
    nombre: str
    ciudad: str
    pais: str = "Argentina"
    lat: float
    lon: float
    tz: str = TZ_NAME
    alias_fuertes: list[str]
    alias_ambiguos: list[str] = Field(default_factory=list)
    ciudades_validas: list[str] = Field(default_factory=list)
    excluir: list[str] = Field(default_factory=list)
    duracion_horas: dict[str, float] = Field(
        default_factory=lambda: {"partido": 2.0, "recital": 3.0, "otro": 3.0}
    )
    dedup: DedupConfig = Field(default_factory=DedupConfig)
    noticias: NoticiasConfig = Field(default_factory=NoticiasConfig)
    clima_dias: int = 7
    clima: ClimaConfig = Field(default_factory=ClimaConfig)
    fuentes: list[FuenteConfig] = Field(default_factory=list)

    def fuente(self, fuente_id: str) -> FuenteConfig | None:
        return next((f for f in self.fuentes if f.id == fuente_id), None)

    def fuentes_por_id(self) -> dict[str, FuenteConfig]:
        return {f.id: f for f in self.fuentes}


# ------------------------------------------------------- lo que entrega una fuente


class RawItem(BaseModel):
    """Un evento tal como lo reporta UNA fuente, ya filtrado por estadio."""

    fuente: str
    id_externo: str  # estable entre corridas para la misma función o partido
    venue_id: str
    tipo: Tipo
    titulo: str
    participantes: list[str] = Field(default_factory=list)  # artista(s) o [local, visitante]
    inicio: datetime  # con zona de Buenos Aires
    hora_confirmada: bool
    estado_reportado: EstadoReportado = "programado"
    url: str | None = None
    url_entradas: str | None = None
    venue_texto: str | None = None  # el nombre del estadio tal como lo escribe la fuente
    extra: dict[str, Any] = Field(default_factory=dict)


class SourceResult(BaseModel):
    fuente: str
    estado: EstadoFuente
    items: list[RawItem] = Field(default_factory=list)  # solo los del estadio
    total_parseados: int = 0  # ítems leídos antes de filtrar por estadio
    error: str | None = None
    detalle: str | None = None  # aclaración para la consola (p. ej. por qué se omitió)
    duracion_s: float = 0.0
    requests: int = 0


# ------------------------------------------------------------------ filas de la base


class Event(BaseModel):
    id: int
    venue_id: str
    tipo: Tipo
    titulo: str
    artistas_o_equipos: list[str] = Field(default_factory=list)
    fecha_hora_inicio: datetime
    hora_confirmada: bool
    estado: Estado
    confianza: Confianza
    url_entradas: str | None = None
    riesgo_climatico: str | None = None
    creado_en: datetime
    actualizado_en: datetime


class EventSource(BaseModel):
    event_id: int
    fuente: str
    id_externo: str
    url: str | None = None
    visto_por_ultima_vez: datetime
    hash_contenido: str
    fecha_hora_reportada: datetime
    hora_confirmada: bool
    titulo_reportado: str
    estado_reportado: EstadoReportado = "programado"


class EventChange(BaseModel):
    id: int
    event_id: int
    campo: str  # alta | fecha_hora_inicio | hora | estado | confianza | dia_dejado
    valor_anterior: str | None = None
    valor_nuevo: str | None = None
    fuente: str
    detectado_en: datetime


class NewsItem(BaseModel):
    id: int | None = None
    event_id: int
    guid: str
    titulo: str
    url: str
    medio: str | None = None
    publicado_en: datetime | None = None
    keywords_detectadas: list[str] = Field(default_factory=list)
    visto_en: datetime


class Notification(BaseModel):
    id: int
    event_id: int | None = None
    tipo: Literal["alta", "cambio", "noticia", "clima", "prueba"]
    clave: str  # única: alta:<id> | cambio:<change_id> | noticia:<news_id> | clima:<id>:<fecha>
    mensaje: str
    creado_en: datetime
    telegram_estado: Literal["pendiente", "enviado", "omitido", "error"] = "pendiente"


# ------------------------------------------------------------- resultados de proceso


class RiesgoClima(BaseModel):
    hay_riesgo: bool
    resumen: str | None = None  # "prob. lluvia 80 %, ráfagas 65 km/h, tormenta"
    prob_max: int | None = None
    precipitacion_mm: float | None = None
    rafaga_max: float | None = None
    tormenta: bool = False
    horas_evaluadas: int = 0


class ResultadoConsolidacion(BaseModel):
    nuevos: list[int] = Field(default_factory=list)  # ids de eventos creados
    cambios: list[int] = Field(default_factory=list)  # ids de event_changes (sin las altas)
    tocados: list[int] = Field(default_factory=list)  # ids de eventos vistos en esta corrida
    posibles_duplicados: list[str] = Field(default_factory=list)  # avisos legibles


class CambioDetalle(BaseModel):
    evento: Event
    cambio: EventChange


class NoticiaDetalle(BaseModel):
    evento: Event
    noticia: NewsItem


class RiesgoDetalle(BaseModel):
    evento: Event
    riesgo: RiesgoClima


class ResultadoWatch(BaseModel):
    fuentes: list[SourceResult] = Field(default_factory=list)  # google_news y open_meteo
    vigilados_noticias: int = 0
    vigilados_clima: int = 0
    posibles_cambios: list[NoticiaDetalle] = Field(default_factory=list)
    riesgos: list[RiesgoDetalle] = Field(default_factory=list)


class RunResumen(BaseModel):
    """Todo lo que la consola necesita para mostrar una corrida (sirve también en dry-run)."""

    corridas: list[str] = Field(default_factory=list)  # subconjunto de ["full", "watch"]
    dry_run: bool = False
    inicio: datetime
    fin: datetime
    fuentes: list[SourceResult] = Field(default_factory=list)
    nuevos: list[Event] = Field(default_factory=list)
    cambios: list[CambioDetalle] = Field(default_factory=list)
    posibles_cambios: list[NoticiaDetalle] = Field(default_factory=list)
    riesgos: list[RiesgoDetalle] = Field(default_factory=list)
    no_listados: list[Event] = Field(default_factory=list)
    posibles_duplicados: list[str] = Field(default_factory=list)
    vigilados_noticias: int = 0
    vigilados_clima: int = 0
    notificaciones_creadas: int = 0
    telegram: str = "no configurado"
    # True si el despacho a Telegram devolvió un error (`telegram` empieza con "error").
    telegram_error: bool = False
    # Advertencias de configuración que el resumen muestra a la vista (p. ej. ids de
    # FUENTES_OMITIDAS que no existen en venues.yaml).
    avisos: list[str] = Field(default_factory=list)
    # Partidos repetidos que se unieron al actualizar, un par por elemento.
    unidos: list[str] = Field(default_factory=list)

    @property
    def hay_fallas(self) -> bool:
        return any(f.estado in ("vacia", "error") for f in self.fuentes)
