// Eventos del Estadio Monumental. Todo en hora de Buenos Aires.
// Los textos vienen de terceros: solo createElement/textContent, nunca innerHTML.

const TZ = "America/Argentina/Buenos_Aires";
const ICS = "monumental.ics";
const MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"];
const DIAS = ["domingo", "lunes", "martes", "miércoles", "jueves", "viernes", "sábado"];
const TIPOS = { partido: "Partido", recital: "Recital", otro: "Otro" };
const ESTADOS = {
	confirmado: "Confirmado", posible_cambio: "Posible cambio", reprogramado: "Reprogramado",
	suspendido: "Suspendido", cancelado: "Cancelado", finalizado: "Finalizado",
};
const ALERTA = new Set(["cancelado", "suspendido"]);
const AVISO = new Set(["reprogramado", "posible_cambio"]);
const ANCHO = window.matchMedia("(min-width: 64rem)");
const NUEVA = " (se abre en una pestaña nueva)";

const ICONOS = {
	flecha: "m9.5 6 6 6-6 6",
	externo: "M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5",
	ticket: "M4 7a1 1 0 0 1 1-1h14a1 1 0 0 1 1 1v3a2 2 0 0 0 0 4v3a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1v-3a2 2 0 0 0 0-4V7Zm10-1v12",
	calendario: "M7 3v3M17 3v3M4 9h16M5 5h14a1 1 0 0 1 1 1v13a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1Zm7 7v5m-2.5-2.5h5",
	lluvia: "M7 15a4 4 0 0 1-.6-7.96A5.5 5.5 0 0 1 17 8a3.5 3.5 0 0 1 .5 7M9 18l-1 2m5-2-1 2m5-2-1 2",
	info: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18Zm0 8v5m0-8h.01",
	descarga: "M12 4v11m-4.5-4.5L12 15l4.5-4.5M5 20h14",
};

const st = { datos: null, eventos: [], hoy: "", mes: { y: 0, m: 0 }, diaSel: null, disparador: null, vista: "lista", prox: null };

// ---------- utilidades ----------

const $ = (id) => document.getElementById(id);
const limpiar = (h) => h.flat(Infinity).filter((x) => x != null && x !== false && x !== "");

function el(tag, attrs = {}, ...hijos) {
	const n = document.createElement(tag);
	for (const [k, v] of Object.entries(attrs)) {
		if (v == null || v === false) continue;
		if (k === "class") n.className = v;
		else if (k === "on") n.addEventListener("click", v);
		else n.setAttribute(k, v === true ? "" : String(v));
	}
	n.append(...limpiar(hijos));
	return n;
}

function icono(nombre) {
	const ns = "http://www.w3.org/2000/svg";
	const svg = document.createElementNS(ns, "svg");
	for (const [k, v] of [["class", "icono"], ["viewBox", "0 0 24 24"], ["aria-hidden", "true"], ["focusable", "false"]]) svg.setAttribute(k, v);
	const p = document.createElementNS(ns, "path");
	p.setAttribute("d", ICONOS[nombre]);
	svg.append(p);
	return svg;
}

const pad = (n) => String(n).padStart(2, "0");
const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);

function urlSegura(u) {
	if (typeof u !== "string") return null;
	try {
		const url = new URL(u);
		return url.protocol === "https:" || url.protocol === "http:" ? url.href : null;
	} catch { return null; }
}

function partesBA(fecha) {
	const p = {};
	const fmt = new Intl.DateTimeFormat("en-US", { timeZone: TZ, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
	for (const { type, value } of fmt.formatToParts(fecha)) p[type] = value;
	return p;
}

const hoyBA = () => { const p = partesBA(new Date()); return `${p.year}-${p.month}-${p.day}`; };
const ymd = (f) => { const [y, m, d] = f.split("-").map(Number); return { y, m, d }; };
const utc = (f) => { const { y, m, d } = ymd(f); return Date.UTC(y, m - 1, d); };
const diaSemana = (f) => new Date(utc(f)).getUTCDay();
const diasEntre = (a, b) => Math.round((utc(b) - utc(a)) / 864e5);
const nombreMes = (y, m) => `${cap(MESES[m - 1])} de ${y}`;
const horaCorta = (ev) => (ev.hora ? `${ev.hora} h` : "Hora a confirmar");

function fechaLarga(f, conAnio = true) {
	const { y, m, d } = ymd(f);
	return `${cap(DIAS[diaSemana(f)])} ${d} de ${MESES[m - 1]}${conAnio ? ` de ${y}` : ""}`;
}

function instanteLargo(iso) {
	const t = Date.parse(iso);
	if (Number.isNaN(t)) return null;
	const p = partesBA(new Date(t));
	return `${Number(p.day)} de ${MESES[Number(p.month) - 1]} de ${p.year}, ${p.hour}:${p.minute} h`;
}

function cuentaRegresiva(f) {
	const n = diasEntre(st.hoy, f);
	if (n <= 0) return "Hoy";
	if (n === 1) return "Mañana";
	return `Faltan ${n} días`;
}

function normalizar(ev) {
	if (!ev || typeof ev.fecha !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(ev.fecha)) return null;
	return {
		...ev,
		titulo: String(ev.titulo || "Evento sin título"),
		tipo: TIPOS[ev.tipo] ? ev.tipo : "otro",
		estado: ESTADOS[ev.estado] ? ev.estado : "confirmado",
		hora: typeof ev.hora === "string" && /^\d{2}:\d{2}$/.test(ev.hora) ? ev.hora : null,
		participantes: Array.isArray(ev.participantes) ? ev.participantes.map(String) : [],
		fuentes: Array.isArray(ev.fuentes) ? ev.fuentes : [],
		riesgo_climatico: ev.riesgo_climatico ? String(ev.riesgo_climatico) : null,
	};
}

const esPasado = (ev) => ev.fecha < st.hoy;
const enPie = (ev) => !ALERTA.has(ev.estado) && ev.estado !== "finalizado";
const tono = (ev) => (ALERTA.has(ev.estado) ? " etq-alerta" : AVISO.has(ev.estado) ? " etq-aviso" : "");

function etiqueta(ev) {
	if (ev.estado === "confirmado") return null;
	return el("span", { class: `etq${tono(ev)}` }, ESTADOS[ev.estado]);
}

const claseEv = (base, ev) => `${base} tipo-${ev.tipo}${ALERTA.has(ev.estado) ? " tachado" : ""}${esPasado(ev) ? " pasado" : ""}`;
const tipoMarca = (ev) => el("span", { class: `tipo tipo-${ev.tipo}` }, el("span", { class: "punto", "aria-hidden": "true" }), TIPOS[ev.tipo]);

// ---------- Google Calendar del evento ----------

const compacto = (t) => new Date(t).toISOString().replace(/[-:]/g, "").replace(/\.\d{3}/, "");

function enlaceGoogle(ev) {
	let fechas;
	const ini = ev.hora ? Date.parse(ev.inicio) : NaN;
	if (!Number.isNaN(ini)) {
		let fin = Date.parse(ev.fin);
		if (Number.isNaN(fin) || fin <= ini) fin = ini + 3 * 3600e3;
		fechas = `${compacto(ini)}/${compacto(fin)}`;
	} else {
		const s = new Date(utc(ev.fecha) + 864e5);
		fechas = `${ev.fecha.replace(/-/g, "")}/${s.getUTCFullYear()}${pad(s.getUTCMonth() + 1)}${pad(s.getUTCDate())}`;
	}
	const est = st.datos?.estadio || {};
	const lugar = [est.nombre || "Estadio Monumental", est.ciudad || "Buenos Aires"].join(", ");
	const det = [`${TIPOS[ev.tipo]} · ${ESTADOS[ev.estado]}`];
	if (!ev.hora) det.push("Hora a confirmar.");
	const ent = urlSegura(ev.url_entradas);
	if (ent) det.push(`Entradas: ${ent}`);
	for (const f of ev.fuentes) { const u = urlSegura(f?.url); if (u) det.push(`Fuente: ${u}`); }
	det.push("Datos automáticos y no oficiales: verifique en la fuente oficial.");
	const q = encodeURIComponent;
	return `https://calendar.google.com/calendar/render?action=TEMPLATE&text=${q(ev.titulo)}&dates=${fechas}&location=${q(lugar)}&details=${q(det.join("\n"))}`;
}

const enlaceExterno = (href, clase, ico, texto) =>
	el("a", { class: clase, href, target: "_blank", rel: "noopener noreferrer" }, icono(ico), texto, el("span", { class: "vh" }, NUEVA));

// ---------- Muesca de última actualización ----------

// La página se actualiza una vez por semana: recién pasados 9 días falta una corrida.
const HORAS_VIEJO = 9 * 24;

function renderMuesca(iso) {
	const caja = $("muesca");
	const texto = $("muesca-texto");
	const t = Date.parse(iso);
	if (Number.isNaN(t)) {
		caja.dataset.tono = "viejo";
		texto.textContent = "Sin datos";
		caja.setAttribute("aria-label", "No se pudieron cargar los datos");
		return;
	}
	const h = Math.max(0, (Date.now() - t) / 36e5);
	// Días de calendario en Buenos Aires, no bloques de 24 h: «ayer» es el día anterior.
	const p = partesBA(new Date(t));
	const dias = Math.max(0, diasEntre(`${p.year}-${p.month}-${p.day}`, hoyBA()));
	let txt;
	let viejo = false;
	if (h < 1) txt = "Actualizado hace minutos";
	else if (dias === 0 || h < 6) txt = `Actualizado hace ${Math.floor(h)} h`;
	else if (h > HORAS_VIEJO) { viejo = true; txt = `Sin actualizar desde hace ${dias} días`; }
	else if (dias === 1) txt = "Actualizado ayer";
	else txt = `Actualizado hace ${dias} días`;
	const completo = `Última actualización: ${instanteLargo(iso)}, hora de Buenos Aires`;
	caja.dataset.tono = viejo ? "viejo" : "ok";
	// role="status": reescribir el mismo texto cada minuto lo volvería a anunciar.
	if (texto.textContent !== txt) texto.textContent = txt;
	caja.title = completo;
	caja.setAttribute("aria-label", `${txt}. ${completo}`);
}

// ---------- Próximo evento ----------

function proximoEvento() {
	const futuros = st.eventos.filter((e) => !esPasado(e));
	return futuros.find(enPie) || futuros[0] || null;
}

function boletoVacio(mensaje, accion) {
	const caja = $("proximo");
	caja.removeAttribute("aria-busy");
	caja.classList.add("vacio");
	$("talon").replaceChildren();
	$("cuenta").textContent = "";
	$("proximo-cuerpo").replaceChildren(el("p", { class: "boleto-vacio" }, mensaje));
	$("proximo-acciones").replaceChildren(...limpiar([accion]));
}

function renderProximo() {
	const ev = st.prox;
	if (!ev) return boletoVacio("No hay eventos anunciados por ahora.");
	const caja = $("proximo");
	caja.removeAttribute("aria-busy");
	caja.className = claseEv("boleto", ev);
	const { y, m, d } = ymd(ev.fecha);
	$("talon").replaceChildren(
		el("span", { class: "talon-mes" }, MESES[m - 1].slice(0, 3)),
		el("span", { class: "talon-dia" }, String(d)),
		el("span", { class: "talon-anio" }, String(y)));
	// Un cancelado o suspendido no lleva cuenta regresiva ni enlace para agendarlo.
	const vigente = enPie(ev);
	$("cuenta").textContent = vigente ? cuentaRegresiva(ev.fecha) : "";

	const titulo = el("h2", { class: "boleto-titulo", title: ev.titulo }, ev.titulo);
	$("proximo-cuerpo").replaceChildren(...limpiar([
		titulo,
		el("p", { class: "boleto-fecha" }, fechaLarga(ev.fecha, false)),
		el("p", { class: "boleto-meta" }, el("span", { class: ev.hora ? "hora" : "hora sin-hora" }, horaCorta(ev)), tipoMarca(ev), etiqueta(ev)),
		ev.riesgo_climatico ? el("p", { class: "boleto-clima" }, icono("lluvia"), ev.riesgo_climatico) : null,
	]));

	const ent = vigente ? urlSegura(ev.url_entradas) : null;
	const ver = el("button", { type: "button", class: `boton ${ent ? "boton-borde" : "boton-oro"}`, on: () => abrirDetalle(ev, ver) }, icono("info"), "Ver detalle");
	$("proximo-acciones").replaceChildren(...limpiar([
		ent ? enlaceExterno(ent, "boton boton-oro", "ticket", "Entradas") : null,
		ver,
		vigente ? enlaceExterno(enlaceGoogle(ev), "boton boton-borde boton-cal", "calendario", "Agregar a mi calendario") : null,
	]));
}

// ---------- Lista ----------

function fila(ev) {
	const { d } = ymd(ev.fecha);
	const b = el("button", { type: "button", class: claseEv("fila", ev) },
		el("span", { class: "fila-fecha", "aria-hidden": "true" },
			el("span", { class: "fila-dia" }, String(d)),
			el("span", { class: "fila-sem" }, DIAS[diaSemana(ev.fecha)].slice(0, 3))),
		el("span", { class: "fila-cuerpo" },
			el("span", { class: "fila-titulo" }, ev.titulo),
			el("span", { class: "fila-meta" },
				el("span", { class: "vh" }, `${fechaLarga(ev.fecha)}. `),
				el("span", {}, horaCorta(ev)), tipoMarca(ev), etiqueta(ev))),
		icono("flecha"));
	b.addEventListener("click", () => abrirDetalle(ev, b));
	return el("li", {}, b);
}

function porMes(eventos) {
	const g = new Map();
	for (const ev of eventos) {
		const k = ev.fecha.slice(0, 7);
		if (!g.has(k)) g.set(k, []);
		g.get(k).push(ev);
	}
	return [...g].map(([k, evs]) => {
		const [y, m] = k.split("-").map(Number);
		return el("section", { class: "grupo" }, el("h3", {}, nombreMes(y, m)), el("ul", { class: "filas" }, evs.map(fila)));
	});
}

function renderLista() {
	const futuros = st.eventos.filter((e) => !esPasado(e) && e !== st.prox);
	const pasados = st.eventos.filter(esPasado).reverse();
	const partes = futuros.length ? porMes(futuros) : [el("p", { class: "nota" }, "No hay más eventos anunciados.")];
	if (pasados.length) partes.push(el("details", { class: "pasados" }, el("summary", {}, `Pasados (${pasados.length})`), porMes(pasados)));
	$("lista").replaceChildren(...partes);
}

// ---------- Calendario ----------

function eventosPorDia() {
	const mapa = new Map();
	for (const ev of st.eventos) {
		if (!mapa.has(ev.fecha)) mapa.set(ev.fecha, []);
		mapa.get(ev.fecha).push(ev);
	}
	return mapa;
}

function irAMes(y, m) {
	if (m < 1) { y -= 1; m = 12; }
	if (m > 12) { y += 1; m = 1; }
	st.mes = { y, m };
	renderCalendario();
}

function chip(ev) {
	const b = el("button", { type: "button", class: claseEv("chip", ev), title: ev.titulo },
		ev.hora ? el("span", { class: "chip-hora" }, ev.hora) : el("span", { class: "chip-hora", "aria-hidden": "true" }, "A confirmar"),
		el("span", { class: "chip-titulo" }, ev.titulo),
		el("span", { class: "vh" }, `. ${fechaLarga(ev.fecha)}. ${TIPOS[ev.tipo]}${ev.hora ? "" : ", hora a confirmar"}. `),
		etiqueta(ev));
	b.addEventListener("click", () => abrirDetalle(ev, b));
	return el("li", {}, b);
}

function renderCalendario() {
	const { y, m } = st.mes;
	$("cal-titulo").textContent = nombreMes(y, m);
	const porDia = eventosPorDia();
	const pref = `${y}-${pad(m)}`;
	const offset = (new Date(Date.UTC(y, m - 1, 1)).getUTCDay() + 6) % 7;
	const nDias = new Date(Date.UTC(y, m, 0)).getUTCDate();
	const total = Math.ceil((offset + nDias) / 7) * 7;
	const celdas = [];
	const conEventos = [];

	for (let i = 0; i < total; i++) {
		const d = i - offset + 1;
		if (d < 1 || d > nDias) { celdas.push(el("li", { class: "dia fuera", "aria-hidden": "true" })); continue; }
		const f = `${pref}-${pad(d)}`;
		const evs = porDia.get(f) || [];
		const esHoy = f === st.hoy;
		let clase = "dia";
		if (esHoy) clase += " hoy";
		if (f < st.hoy) clase += " antes";
		const resumen = `${fechaLarga(f, false)}${esHoy ? ", hoy" : ""}${evs.length ? `, ${evs.length} ${evs.length === 1 ? "evento" : "eventos"}` : ""}`;
		const li = el("li", { class: clase }, el("span", { class: "dia-num", "aria-hidden": "true" }, String(d)), el("span", { class: "vh solo-ancho" }, resumen));
		if (evs.length) {
			li.classList.add("con-eventos");
			conEventos.push(f);
			li.append(el("ul", { class: "chips" }, evs.map(chip)));
			const btn = el("button", { type: "button", class: "dia-btn", "aria-pressed": String(f === st.diaSel), "data-fecha": f },
				el("span", { class: "dia-num", "aria-hidden": "true" }, String(d)),
				el("span", { class: "puntos", "aria-hidden": "true" },
					evs.slice(0, 3).map((ev) => el("span", { class: `punto tipo-${ev.tipo}${ALERTA.has(ev.estado) ? " hueco" : ""}` }))),
				el("span", { class: "vh" }, resumen));
			btn.addEventListener("click", () => elegirDia(f, true));
			li.append(btn);
		}
		celdas.push(li);
	}
	$("cal-dias").replaceChildren(...celdas);

	const aviso = $("mes-vacio");
	if (!conEventos.length && st.eventos.length) {
		const meses = [...new Set(st.eventos.map((e) => e.fecha.slice(0, 7)))].sort();
		const destino = meses.find((k) => k > pref) || meses.filter((k) => k < pref).pop();
		const [dy, dm] = destino.split("-").map(Number);
		aviso.replaceChildren(`Sin eventos en ${MESES[m - 1]}. `,
			el("button", { type: "button", class: "boton-enlace", on: () => {
				irAMes(dy, dm);
				// El aviso se oculta: el foco pasa al primer día con eventos para no perderse.
				const visible = (n) => n && n.getClientRects().length > 0;
				const destinoFoco = [...$("cal-dias").querySelectorAll(".dia-btn, .chip")].find(visible) || $("mes-siguiente");
				destinoFoco.focus();
			} }, `Ir a ${MESES[dm - 1]} de ${dy}`));
		aviso.hidden = false;
	} else aviso.hidden = true;

	if (!conEventos.includes(st.diaSel)) {
		st.diaSel = conEventos.includes(st.hoy) ? st.hoy : conEventos.find((f) => f >= st.hoy) || conEventos[0] || null;
	}
	elegirDia(st.diaSel, false);
}

function elegirDia(f, usuario) {
	st.diaSel = f;
	for (const b of $("cal-dias").querySelectorAll(".dia-btn")) b.setAttribute("aria-pressed", String(b.dataset.fecha === f));
	const caja = $("cal-dia");
	const evs = f ? eventosPorDia().get(f) || [] : [];
	if (!evs.length) { caja.hidden = true; caja.replaceChildren(); return; }
	caja.replaceChildren(el("h4", { tabindex: "-1" }, fechaLarga(f)), el("ul", { class: "filas" }, evs.map(fila)));
	caja.hidden = false;
	if (usuario) caja.querySelector("h4").focus();
}

// ---------- Detalle ----------

function abrirDetalle(ev, disparador) {
	st.disparador = disparador;
	const datos = el("dl", { class: "datos" },
		el("dt", {}, "Fecha"), el("dd", {}, fechaLarga(ev.fecha)),
		el("dt", {}, "Hora"), el("dd", {}, ev.hora ? `${ev.hora} h, hora de Buenos Aires` : "Hora a confirmar"));
	if (ev.participantes.length) datos.append(el("dt", {}, "Participantes"), el("dd", {}, ev.participantes.join(", ")));
	const est = st.datos?.estadio;
	if (est?.nombre) datos.append(el("dt", {}, "Lugar"), el("dd", {}, [est.nombre, est.ciudad].filter(Boolean).join(", ")));

	const ent = enPie(ev) ? urlSegura(ev.url_entradas) : null;
	const fuentes = ev.fuentes.map((f) => ({ nombre: String(f?.nombre || f?.id || "Fuente"), url: urlSegura(f?.url) })).filter((f) => f.url);
	const act = instanteLargo(ev.actualizado_en);

	$("detalle-contenido").replaceChildren(...limpiar([
		el("p", { class: "detalle-etqs" }, tipoMarca(ev), el("span", { class: `etq${tono(ev)}` }, ESTADOS[ev.estado])),
		el("h2", { id: "detalle-titulo", class: ALERTA.has(ev.estado) ? "tachado-titulo" : null }, ev.titulo),
		datos,
		ev.riesgo_climatico ? el("p", { class: "riesgo" }, icono("lluvia"), el("span", {}, el("strong", {}, "Riesgo climático. "), ev.riesgo_climatico)) : null,
		el("div", { class: "detalle-acciones" },
			ent ? enlaceExterno(ent, "boton boton-oro", "ticket", "Comprar entradas") : null,
			enlaceExterno(enlaceGoogle(ev), "boton boton-borde", "calendario", "Agregar a Google Calendar")),
		fuentes.length ? el("ul", { class: "fuentes", "aria-label": "Fuentes" }, fuentes.map((f) => el("li", {},
			el("a", { href: f.url, target: "_blank", rel: "noopener noreferrer" }, f.nombre, icono("externo"), el("span", { class: "vh" }, NUEVA))))) : null,
		el("p", { class: "detalle-pie" },
			act ? `Actualizado el ${act}.` : "",
			ev.confianza === "secundaria" ? " Fuente secundaria: confírmelo en la fuente oficial." : ""),
	]));
	const dlg = $("detalle");
	if (typeof dlg.showModal === "function") dlg.showModal();
	else dlg.setAttribute("open", "");
	$("detalle-cerrar").focus();
}

function prepararDetalle() {
	const dlg = $("detalle");
	$("detalle-cerrar").addEventListener("click", () => dlg.close());
	dlg.addEventListener("click", (e) => { if (e.target === dlg) dlg.close(); });
	dlg.addEventListener("close", () => {
		const d = st.disparador;
		st.disparador = null;
		if (d && d.isConnected) d.focus();
	});
}

// ---------- Pestañas (solo en pantallas angostas) ----------

function aplicarVista() {
	const ancho = ANCHO.matches;
	for (const [v, tab, panel] of [["lista", "tab-lista", "panel-lista"], ["cal", "tab-cal", "panel-cal"]]) {
		const activa = v === st.vista;
		$(tab).setAttribute("aria-selected", String(activa));
		$(tab).tabIndex = activa ? 0 : -1;
		$(panel).hidden = !ancho && !activa;
		if (ancho) $(panel).removeAttribute("role"); else $(panel).setAttribute("role", "tabpanel");
	}
}

function prepararPestanas() {
	const tabs = [$("tab-lista"), $("tab-cal")];
	const poner = (i) => { st.vista = i === 0 ? "lista" : "cal"; aplicarVista(); };
	tabs.forEach((t, i) => {
		t.addEventListener("click", () => poner(i));
		t.addEventListener("keydown", (e) => {
			let j = null;
			if (e.key === "ArrowRight" || e.key === "ArrowLeft") j = 1 - i;
			if (e.key === "Home") j = 0;
			if (e.key === "End") j = 1;
			if (j == null) return;
			e.preventDefault();
			tabs[j].focus();
			poner(j);
		});
	});
	ANCHO.addEventListener("change", aplicarVista);
	aplicarVista();
}

// ---------- Carga ----------

function agendaVacia() {
	$("agenda").hidden = true;
}

async function cargar() {
	st.hoy = hoyBA();
	let datos;
	try {
		const r = await fetch("eventos.json", { cache: "no-cache" });
		if (!r.ok) throw new Error(String(r.status));
		datos = await r.json();
		if (!datos || !Array.isArray(datos.eventos)) throw new Error("formato");
	} catch {
		renderMuesca(null);
		boletoVacio("No se pudieron cargar los eventos.",
			el("a", { class: "boton boton-borde", href: ICS, download: true }, icono("descarga"), "Descargar el .ics"));
		agendaVacia();
		return;
	}
	st.datos = datos;
	st.eventos = datos.eventos.map(normalizar).filter(Boolean)
		.sort((a, b) => (a.fecha + (a.hora || "")).localeCompare(b.fecha + (b.hora || "")));
	dibujar();
}

function dibujar() {
	st.prox = proximoEvento();
	renderMuesca(st.datos.generado_en);
	renderProximo();
	if (!st.eventos.length) return agendaVacia();
	const ref = ymd(st.prox ? st.prox.fecha : st.hoy);
	irAMes(ref.y, ref.m);
	renderLista();
}

// Una pestaña restaurada horas después no debe seguir diciendo «hace minutos» ni «Hoy».
function refrescar() {
	if (!st.datos) return;
	const hoy = hoyBA();
	if (hoy !== st.hoy && !$("detalle").open) { st.hoy = hoy; dibujar(); return; }
	renderMuesca(st.datos.generado_en);
	const c = st.prox && enPie(st.prox) ? cuentaRegresiva(st.prox.fecha) : "";
	if ($("cuenta").textContent !== c) $("cuenta").textContent = c;
}

prepararPestanas();
prepararDetalle();
$("mes-anterior").addEventListener("click", () => irAMes(st.mes.y, st.mes.m - 1));
$("mes-siguiente").addEventListener("click", () => irAMes(st.mes.y, st.mes.m + 1));
$("mes-hoy").addEventListener("click", () => { const h = ymd(hoyBA()); irAMes(h.y, h.m); });
setInterval(refrescar, 60000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) refrescar(); });
cargar();
