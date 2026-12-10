/* Panel SIESA · Kos Productions
   Sin dependencias: consume la API de esta misma app (manufacturakos). Los datos de la base
   se insertan siempre como texto (textContent), nunca como HTML. */
"use strict";

const CLAVE_API = "kos_panel_api_key";
const CLAVE_USUARIO = "kos_panel_usuario";
const ZONA = "America/Bogota";

const fmtNum = new Intl.NumberFormat("es-CO", { maximumFractionDigits: 2 });
const fmtFechaHora = new Intl.DateTimeFormat("es-CO", {
  timeZone: ZONA, day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", hour12: false,
});
const fmtHora = new Intl.DateTimeFormat("es-CO", { timeZone: ZONA, hour: "2-digit", minute: "2-digit", hour12: false });
const fmtDia = new Intl.DateTimeFormat("es-CO", { timeZone: "UTC", day: "numeric", month: "short" });
const fmtDiaLargo = new Intl.DateTimeFormat("es-CO", { timeZone: "UTC", weekday: "short", day: "numeric", month: "short" });

const ESTADOS = {
  0: { nombre: "Pendiente", clase: "alerta", simbolo: "…" },
  1: { nombre: "Enviado", clase: "bien", simbolo: "✓" },
  3: { nombre: "Con error", clase: "critico", simbolo: "✕" },
  4: { nombre: "Requiere revisión", clase: "serio", simbolo: "!" },
};

const PROCESOS = [
  {
    id: "actualizar-consultas", ruta: "/actualizar-consultas", titulo: "Actualizar OPs y existencias",
    tablas: [["op_numeros", "OPs"], ["existencias", "Existencias"]],
  },
  {
    id: "actualizar-bodega019", ruta: "/actualizar-bodega019", titulo: "Actualizar rollos (bodega 019)",
    tablas: [["existencias_lote_019", "Rollos"]],
  },
  {
    id: "cargar-siesa", ruta: "/cargar-siesa", titulo: "Enviar pendientes a SIESA", tablas: [],
    confirmar: "Se envían a SIESA todos los registros en cola y se reintentan los retenidos.",
  },
];
const MINUTOS_DESACTUALIZADA = 90;

const estado = {
  vista: null,
  resumen: null,
  problemas: null,
  cargues: null,
  seleccion: new Set(),
  filtroPendiente: null,
  lanzados: {},       // procesos lanzados desde el panel: {id: {inicio, visto}}
  sondeo: null,
  soloPt: false,      // la clave de este navegador es de estación (PT_API_KEY): solo la pestaña de producto terminado
  pt: {
    op: null,         // OP leída: {codigo, op, por_caja, item, marca, bodega, pendiente, ...}
    consulta: 0,      // descarta respuestas viejas de /pt/api/codigo
    enCurso: null,    // consulta en vuelo: {codigo, promesa}
    enviando: false,
    resaltar: null,   // cargue recién creado (se resalta una vez)
    temporizador: null,
    registrar: null,  // false si Azure no tiene clave configurada (no se pueden registrar cargues)
  },
};

// ================================================================ utilidades

const $ = (id) => document.getElementById(id);

function el(etiqueta, props, ...hijos) {
  const nodo = document.createElement(etiqueta);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k === "class") nodo.className = v;
    else if (k === "text") nodo.textContent = v;
    else if (k === "dataset") Object.assign(nodo.dataset, v);
    else if (k === "style") nodo.style.cssText = v;
    else if (k.startsWith("on")) nodo.addEventListener(k.slice(2), v);
    else nodo.setAttribute(k, v === true ? "" : v);
  }
  for (const h of hijos.flat()) {
    if (h == null || h === false) continue;
    nodo.append(h instanceof Node ? h : document.createTextNode(String(h)));
  }
  return nodo;
}

function svgEl(etiqueta, atributos) {
  const nodo = document.createElementNS("http://www.w3.org/2000/svg", etiqueta);
  for (const [k, v] of Object.entries(atributos || {})) nodo.setAttribute(k, v);
  return nodo;
}

const num = (v) => (v == null || v === "" ? "—" : fmtNum.format(Number(v)));
const fechaHora = (iso) => (iso ? fmtFechaHora.format(new Date(iso)) : "—");
const diaCorto = (iso) => fmtDia.format(new Date(iso + "T00:00:00Z"));
const diaLargo = (iso) => fmtDiaLargo.format(new Date(iso + "T00:00:00Z"));
const hoyBogota = () => new Intl.DateTimeFormat("en-CA", { timeZone: ZONA }).format(new Date());

function sumarDias(isoDia, dias) {
  const d = new Date(isoDia + "T00:00:00Z");
  d.setUTCDate(d.getUTCDate() + dias);
  return d.toISOString().slice(0, 10);
}

function hace(iso) {
  if (!iso) return { texto: "sin datos", minutos: Infinity };
  const minutos = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 60000));
  let texto;
  if (minutos < 1) texto = "hace un momento";
  else if (minutos < 60) texto = `hace ${minutos} min`;
  else if (minutos < 48 * 60) texto = `hace ${Math.floor(minutos / 60)} h ${minutos % 60 ? (minutos % 60) + " min" : ""}`.trim();
  else texto = `hace ${Math.floor(minutos / 1440)} días`;
  return { texto, minutos };
}

function iconoEstado(clase, simbolo) {
  return el("span", { class: `icono-estado ${clase}`, "aria-hidden": "true", text: simbolo });
}

function insigniaEstado(codigo) {
  const e = ESTADOS[codigo] || { nombre: `Estado ${codigo}`, clase: "neutro", simbolo: "?" };
  return el("span", { class: "estado" }, iconoEstado(e.clase, e.simbolo), e.nombre);
}

function aviso(texto, error = false) {
  const nodo = el("div", { class: `aviso${error ? " error" : ""}`, role: error ? "alert" : "status", text: texto });
  $("avisos").append(nodo);
  setTimeout(() => nodo.remove(), error ? 9000 : 5000);
}

// ================================================================ API

class NoAutorizado extends Error {}

// 409 con avisos (doble lectura, supera lo pendiente...): hay que confirmar para seguir
class ConAvisos extends Error {
  constructor(detalle) {
    super(detalle.mensaje || "Revise antes de continuar.");
    this.avisos = detalle.avisos || [];
  }
}

function textoDetalle(detalle, status) {
  if (typeof detalle === "string") return detalle;
  if (Array.isArray(detalle)) return "Revise los datos: " + detalle.map((e) => e.msg).join("; ");
  if (detalle && detalle.mensaje) return detalle.mensaje;
  return `Error ${status} del servidor.`;
}

async function api(ruta, opciones = {}) {
  const cabeceras = { Accept: "application/json" };
  if (opciones.body) cabeceras["Content-Type"] = "application/json";
  const clave = localStorage.getItem(CLAVE_API);
  if (clave) cabeceras["X-API-Key"] = clave;

  let r;
  try {
    r = await fetch(ruta, { ...opciones, headers: cabeceras, cache: "no-store" });
  } catch {
    throw new Error("Sin conexión con el servidor. Revise la red e intente de nuevo.");
  }
  if (r.status === 401) {
    abrirConfig("La clave no es válida o falta. Escríbela para continuar.");
    throw new NoAutorizado("Clave no válida");
  }
  let cuerpo = null;
  try { cuerpo = await r.json(); } catch { /* sin cuerpo JSON */ }
  if (r.status === 409 && cuerpo && cuerpo.detail && Array.isArray(cuerpo.detail.avisos)) throw new ConAvisos(cuerpo.detail);
  if (!r.ok) throw new Error(textoDetalle(cuerpo && cuerpo.detail, r.status));
  return cuerpo;
}

function avisarError(e) {
  if (e instanceof NoAutorizado) return;
  console.error(e);
  aviso(`No se pudo completar: ${e.message}`, true);
}

// ================================================================ navegación

const VISTAS = ["resumen", "problemas", "cargues", "pt"];

function irAVista() {
  const pedida = location.hash.slice(1);
  let vista = VISTAS.includes(pedida) ? pedida : "resumen";
  if (estado.soloPt) vista = "pt";       // clave de estación: solo producto terminado
  mostrarVista(vista);
}

function mostrarVista(vista) {
  if (vista !== "pt") clearTimeout(estado.pt.temporizador);
  estado.vista = vista;
  for (const v of VISTAS) $(`vista-${v}`).hidden = v !== vista;
  for (const a of document.querySelectorAll(".pestanas a")) {
    if (a.dataset.vista === vista) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  }
  cargarVista();
}

async function cargarVista() {
  const contenedor = $(`vista-${estado.vista}`);
  contenedor.classList.add("cargando");
  $("btn-refrescar").classList.add("girando");
  try {
    if (estado.vista === "resumen") await cargarResumen();
    else if (estado.vista === "problemas") await cargarProblemas();
    else if (estado.vista === "pt") await cargarPt();
    else await cargarCargues();
    $("actualizado").textContent = `Actualizado ${fmtHora.format(new Date())}`;
  } catch (e) {
    avisarError(e);
  } finally {
    contenedor.classList.remove("cargando");
    $("btn-refrescar").classList.remove("girando");
  }
}

function actualizarContador(ind) {
  const total = (ind.con_error || 0) + (ind.requieren_revision || 0) + (ind.retenidos || 0);
  const c = $("contador-problemas");
  c.hidden = total === 0;
  c.textContent = fmtNum.format(total);
  c.setAttribute("aria-label", `${total} problemas abiertos`);
}

// ================================================================ resumen

async function cargarResumen() {
  const datos = await api("/resumen?dias=14");
  estado.resumen = datos;
  pintarIndicadores(datos.indicadores);
  pintarTipos(datos.problemas_por_tipo, datos.ventana_problemas_dias);
  pintarProcesos(datos.procesos_en_curso, datos.tablas, datos.indicadores);
  pintarDias(datos.por_dia);
  actualizarContador(datos.indicadores);
  if (Object.values(datos.procesos_en_curso).some(Boolean)) iniciarSondeo();
}

function pintarIndicadores(ind) {
  const tarjetas = [
    {
      etiqueta: "Enviados hoy", valor: ind.enviados_hoy, icono: ["bien", "✓"],
      nota: `de ${fmtNum.format(ind.registrados_hoy)} registrados hoy (EPP, sin Formación)`,
      ir: () => { estado.filtroPendiente = { cargues: { dia: hoyBogota(), documento: "EPP" } }; location.hash = "#cargues"; },
    },
    {
      etiqueta: "En cola", valor: ind.en_cola, icono: ["neutro", "→"],
      nota: "salen en el próximo envío",
      ir: () => { location.hash = "#resumen"; document.getElementById("procesos").scrollIntoView({ behavior: "smooth" }); },
    },
    {
      etiqueta: "Retenidos", valor: ind.retenidos, icono: ["alerta", "…"],
      nota: "pendientes con motivo; se reintentan solos",
      ir: () => irAProblemas({ estado: "0" }),
    },
    {
      etiqueta: "Con error", valor: ind.con_error, icono: ["critico", "✕"],
      nota: "SIESA los rechazó; no se reintentan solos",
      ir: () => irAProblemas({ estado: "3" }),
    },
    {
      etiqueta: "Requieren revisión", valor: ind.requieren_revision, icono: ["serio", "!"],
      nota: "la corrección automática no aplica",
      ir: () => irAProblemas({ estado: "4" }),
    },
  ];
  $("indicadores").replaceChildren(...tarjetas.map((t) => el("button", { type: "button", class: "indicador", onclick: t.ir },
    el("span", { class: "etiqueta" }, iconoEstado(...t.icono), t.etiqueta),
    el("span", { class: "valor", text: fmtNum.format(t.valor || 0) }),
    el("span", { class: "nota", text: t.nota }),
  )));
}

function irAProblemas(filtro) {
  estado.filtroPendiente = { problemas: filtro };
  if (location.hash === "#problemas") cargarVista();
  else location.hash = "#problemas";
}

// ---------------------------------------------------------------- gráfico: problemas por tipo (barras ordenadas)

function pintarTipos(tipos, ventana) {
  $("sub-tipos").textContent = `Registros que no han salido a SIESA · últimos ${ventana} días`;
  const grafico = $("grafico-tipos");
  if (!tipos.length) {
    grafico.replaceChildren(el("p", { class: "vacio", text: "Sin problemas abiertos. Todo se envió a SIESA." }));
    $("tabla-tipos").replaceChildren();
    return;
  }
  const maximo = Math.max(...tipos.map((t) => t.registros));
  const filas = [];
  for (const t of tipos) {
    const proporcion = t.registros / maximo;
    const fila = el("div", {
      class: "fila-barra", tabindex: "0", role: "button",
      "aria-label": `${t.tipo_nombre}: ${t.registros} registros. Ver en Problemas`,
      onclick: () => irAProblemas({ tipo: t.tipo }),
      onkeydown: (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); irAProblemas({ tipo: t.tipo }); } },
    },
    el("div", { class: "barra-dato", style: `width: calc((100% - 56px) * ${proporcion.toFixed(4)})` }),
    el("span", { class: "cifra", text: fmtNum.format(t.registros) }));
    const contenido = () => [
      el("div", { class: "t-titulo", text: t.tipo_nombre }),
      el("div", { class: "t-fila" }, el("b", { text: fmtNum.format(t.registros) }), "registros"),
      t.se_reintenta_solo ? el("div", { class: "t-fila" }, el("b", { text: fmtNum.format(t.se_reintenta_solo) }), "se reintentan solos") : null,
      el("div", { class: "t-nota", text: t.que_hacer }),
    ];
    conTooltip(fila, contenido);
    filas.push(el("div", { class: "nombre", text: t.tipo_nombre }), fila);
  }
  grafico.replaceChildren(el("div", { class: "barras" }, filas));

  $("tabla-tipos").replaceChildren(tablaSimple(
    ["Tipo de problema", "Registros", "Se reintentan solos", "Qué hacer"],
    tipos.map((t) => [t.tipo_nombre, num(t.registros), num(t.se_reintenta_solo), t.que_hacer]),
    [false, true, true, false],
  ));
}

// ---------------------------------------------------------------- gráfico: registros por día (columnas apiladas)

const SERIES_DIA = [
  { clave: "enviados", nombre: "Enviados", clase: "s-enviados", color: "var(--serie-1)" },
  { clave: "con_problema", nombre: "Con problema", clase: "s-problema", color: "var(--serie-2)" },
  { clave: "pendientes", nombre: "Pendientes", clase: "s-pendientes", color: "var(--serie-3)" },
];

function ticksLimpios(maximo, cantidad = 4) {
  if (maximo <= 0) return [0, 1];
  const paso0 = maximo / cantidad;
  const magnitud = 10 ** Math.floor(Math.log10(paso0));
  const paso = Math.max(1, [1, 2, 5, 10].map((m) => m * magnitud).find((s) => s >= paso0));
  const tope = Math.ceil(maximo / paso) * paso;
  const ticks = [];
  for (let v = 0; v <= tope + 1e-9; v += paso) ticks.push(v);
  return ticks;
}

function caminoColumna(x, y, ancho, alto, radio) {
  // Esquinas superiores redondeadas, base recta
  const r = Math.min(radio, alto, ancho / 2);
  return `M${x},${y + alto}V${y + r}Q${x},${y} ${x + r},${y}H${x + ancho - r}Q${x + ancho},${y} ${x + ancho},${y + r}V${y + alto}Z`;
}

function pintarDias(serie) {
  $("leyenda-dias").replaceChildren(...SERIES_DIA.map((s) =>
    el("span", {}, el("i", { style: `background:${s.color}` }), s.nombre)));

  const contenedor = $("grafico-dias");
  const ancho = Math.max(320, contenedor.clientWidth || 600);
  const alto = 230;
  const m = { arriba: 10, derecha: 6, abajo: 26, izquierda: 40 };
  const anchoPlot = ancho - m.izquierda - m.derecha;
  const altoPlot = alto - m.arriba - m.abajo;
  const totales = serie.map((d) => SERIES_DIA.reduce((s, x) => s + (d[x.clave] || 0), 0));
  const ticks = ticksLimpios(Math.max(...totales, 1));
  const escala = altoPlot / ticks[ticks.length - 1];
  const banda = anchoPlot / serie.length;
  const anchoBarra = Math.min(24, banda * 0.62);
  const base = m.arriba + altoPlot;

  const svg = svgEl("svg", { class: "columnas", viewBox: `0 0 ${ancho} ${alto}`, height: alto, role: "img",
    "aria-label": "Registros por día, apilados por estado. Use Ver tabla para los valores." });

  for (const t of ticks) {
    const y = Math.round(base - t * escala) + 0.5;
    svg.append(svgEl("line", { class: t === 0 ? "linea-base" : "rejilla-linea", x1: m.izquierda, x2: ancho - m.derecha, y1: y, y2: y }));
    const etiqueta = svgEl("text", { x: m.izquierda - 8, y: y + 4, "text-anchor": "end" });
    etiqueta.textContent = fmtNum.format(t);
    svg.append(etiqueta);
  }

  const cadaCuanto = Math.max(1, Math.ceil(44 / banda));
  serie.forEach((d, i) => {
    const xCentro = m.izquierda + banda * i + banda / 2;
    const x = xCentro - anchoBarra / 2;
    // Segmentos de abajo hacia arriba; 2px de separación entre segmentos
    const visibles = SERIES_DIA.filter((s) => (d[s.clave] || 0) > 0);
    let y = base;
    visibles.forEach((s, j) => {
      let h = Math.max(1, d[s.clave] * escala);
      const esUltimo = j === visibles.length - 1;
      const hDibujo = esUltimo ? h : Math.max(1, h - 2);
      const arriba = y - h;
      svg.append(svgEl("path", {
        class: s.clase,
        d: esUltimo ? caminoColumna(x, arriba, anchoBarra, hDibujo, 4)
          : `M${x},${y}V${y - hDibujo}H${x + anchoBarra}V${y}Z`,
      }));
      y = arriba;
    });

    if ((serie.length - 1 - i) % cadaCuanto === 0) {
      const etiqueta = svgEl("text", { x: xCentro, y: alto - 8, "text-anchor": "middle" });
      etiqueta.textContent = diaCorto(d.dia);
      svg.append(etiqueta);
    }

    // Zona de interacción: toda la franja del día
    const resumenTexto = `${diaLargo(d.dia)}: ` + SERIES_DIA.map((s) => `${d[s.clave] || 0} ${s.nombre.toLowerCase()}`).join(", ");
    const zona = svgEl("rect", { class: "zona", x: m.izquierda + banda * i, y: m.arriba, width: banda, height: altoPlot,
      tabindex: "0", "aria-label": resumenTexto });
    conTooltip(zona, () => [
      el("div", { class: "t-titulo", text: diaLargo(d.dia) }),
      ...SERIES_DIA.slice().reverse().map((s) => el("div", { class: "t-fila" },
        el("i", { class: "t-clave", style: `background:${s.color}` }),
        el("b", { text: fmtNum.format(d[s.clave] || 0) }), s.nombre)),
      el("div", { class: "t-nota", text: `Total: ${fmtNum.format(totales[i])}` }),
    ]);
    svg.append(zona);
  });

  contenedor.replaceChildren(svg);

  $("tabla-dias").replaceChildren(tablaSimple(
    ["Día", ...SERIES_DIA.map((s) => s.nombre), "Total"],
    serie.slice().reverse().map((d, i) => [diaLargo(d.dia), ...SERIES_DIA.map((s) => num(d[s.clave])),
      num(totales[serie.length - 1 - i])]),
    [false, true, true, true, true],
  ));
}

function tablaSimple(encabezados, filas, numericas) {
  return el("table", { class: "tabla" },
    el("thead", {}, el("tr", {}, encabezados.map((h, i) => el("th", { class: numericas[i] ? "num" : null, text: h })))),
    el("tbody", {}, filas.map((f) => el("tr", {}, f.map((c, i) => el("td", { class: numericas[i] ? "num" : null, text: c }))))));
}

function conTooltip(nodo, contenido) {
  const tip = $("tooltip");
  const mostrar = (x, y) => {
    tip.replaceChildren(...contenido().filter(Boolean));
    tip.hidden = false;
    const r = tip.getBoundingClientRect();
    const left = Math.min(window.innerWidth - r.width - 8, x + 14);
    const top = y + 14 + r.height > window.innerHeight ? y - r.height - 10 : y + 14;
    tip.style.left = `${Math.max(8, left)}px`;
    tip.style.top = `${Math.max(8, top)}px`;
  };
  const ocultar = () => { tip.hidden = true; };
  nodo.addEventListener("pointermove", (ev) => mostrar(ev.clientX, ev.clientY));
  nodo.addEventListener("pointerleave", ocultar);
  nodo.addEventListener("focus", () => { const r = nodo.getBoundingClientRect(); mostrar(r.left + r.width / 2, r.top + r.height / 2); });
  nodo.addEventListener("blur", ocultar);
}

// ---------------------------------------------------------------- procesos

function pintarProcesos(enCurso, tablas, ind) {
  $("procesos").replaceChildren(...PROCESOS.map((p) => {
    const corriendo = Boolean(enCurso[p.id]) || Boolean(estado.lanzados[p.id]);
    let detalle;
    if (p.tablas.length) {
      detalle = p.tablas.flatMap(([tabla, nombre], i) => {
        const t = tablas[tabla] || {};
        const cuando = hace(t.ultima_carga);
        const vieja = cuando.minutos > MINUTOS_DESACTUALIZADA;
        return [
          i ? " · " : null,
          `${nombre}: `,
          el("span", { class: vieja ? "viejo" : null, title: t.ultima_carga ? fechaHora(t.ultima_carga) : null,
            text: vieja ? `${cuando.texto} (desactualizada)` : cuando.texto }),
          ` (${fmtNum.format(t.filas || 0)} filas)`,
        ];
      });
    } else {
      detalle = [`En cola: ${fmtNum.format(ind.en_cola || 0)} · Retenidos: ${fmtNum.format(ind.retenidos || 0)}`];
    }
    return el("li", {},
      el("div", { class: "info" }, el("div", { class: "titulo", text: p.titulo }), el("div", { class: "detalle" }, detalle)),
      corriendo ? el("span", { class: "chip activo", text: "En curso" }) : null,
      el("button", { type: "button", class: "boton secundario", disabled: corriendo, onclick: () => lanzarProceso(p) },
        corriendo ? "Ejecutando…" : "Ejecutar"));
  }));
}

async function lanzarProceso(p) {
  if (p.confirmar) {
    const ok = await confirmar(p.titulo, p.confirmar, "Enviar ahora");
    if (!ok) return;
  }
  try {
    await api(p.ruta, { method: "POST" });
    seguirProceso(p.id);
    aviso(`${p.titulo}: iniciado.`);
  } catch (e) {
    avisarError(e);
  }
}

function seguirProceso(id) {
  estado.lanzados[id] = { inicio: Date.now(), visto: false };
  if (estado.resumen) pintarProcesos(estado.resumen.procesos_en_curso, estado.resumen.tablas, estado.resumen.indicadores);
  iniciarSondeo();
}

function iniciarSondeo() {
  if (estado.sondeo) return;
  estado.sondeo = setInterval(sondear, 3000);
}

async function sondear() {
  let datos;
  try {
    datos = await api("/procesos");
  } catch (e) {
    clearInterval(estado.sondeo); estado.sondeo = null;
    return avisarError(e);
  }
  const terminados = [];
  for (const [id, info] of Object.entries(estado.lanzados)) {
    const corre = datos.procesos_en_curso[id];
    if (corre) info.visto = true;
    // Terminó si ya se vio corriendo y paró, o si nunca se vio (fue muy rápido o lo omitió el bloqueo)
    if (!corre && (info.visto || Date.now() - info.inicio > 15000)) terminados.push(id);
  }
  for (const id of terminados) delete estado.lanzados[id];

  if (estado.resumen) {
    estado.resumen.procesos_en_curso = datos.procesos_en_curso;
    estado.resumen.tablas = datos.tablas;
    if (estado.vista === "resumen") pintarProcesos(datos.procesos_en_curso, datos.tablas, estado.resumen.indicadores);
  }
  const algoCorre = Object.values(datos.procesos_en_curso).some(Boolean) || Object.keys(estado.lanzados).length;
  if (terminados.length) {
    const nombres = terminados.map((id) => PROCESOS.find((p) => p.id === id)?.titulo || id);
    aviso(`Terminó: ${nombres.join(", ")}.`);
    cargarVista();
  }
  if (!algoCorre) {
    clearInterval(estado.sondeo);
    estado.sondeo = null;
    if (!terminados.length) cargarVista();
  }
}

// ================================================================ problemas

async function cargarProblemas() {
  const filtro = estado.filtroPendiente?.problemas;
  estado.filtroPendiente = null;
  if (filtro) {
    $("f-prob-estado").value = filtro.estado || "";
    $("f-prob-tipo").dataset.pedido = filtro.tipo || "";
    $("f-prob-tipo").value = filtro.tipo || "";
    $("f-prob-texto").value = "";
  }
  const datos = await api(`/problemas?dias=${encodeURIComponent($("f-prob-dias").value)}`);
  estado.problemas = datos;

  // Opciones de tipo: solo los presentes, con su cantidad
  const conteo = new Map();
  for (const r of datos.registros) conteo.set(r.tipo, (conteo.get(r.tipo) || 0) + 1);
  const selector = $("f-prob-tipo");
  const elegido = selector.dataset.pedido || selector.value;
  delete selector.dataset.pedido;
  selector.replaceChildren(el("option", { value: "", text: "Todos" }),
    ...datos.tipos.filter((t) => conteo.has(t.tipo))
      .map((t) => el("option", { value: t.tipo, text: `${t.tipo_nombre} (${conteo.get(t.tipo)})` })));
  selector.value = conteo.has(elegido) ? elegido : "";

  const ind = { retenidos: 0, con_error: 0, requieren_revision: 0 };
  for (const r of datos.registros) {
    if (r.estado === 0) ind.retenidos++;
    else if (r.estado === 3) ind.con_error++;
    else if (r.estado === 4) ind.requieren_revision++;
  }
  if (Number($("f-prob-dias").value) === 60) actualizarContador(ind); // misma ventana que el resumen

  estado.seleccion.clear();
  pintarProblemas();
}

function textoBuscable(r) {
  return [r.id, r.docto, r.lote, r.maquina, r.operario, r.tipo_inv, r.producto, r.resultado].join(" ").toLowerCase();
}

function problemasFiltrados() {
  if (!estado.problemas) return [];
  const est = $("f-prob-estado").value;
  const tipo = $("f-prob-tipo").value;
  const texto = $("f-prob-texto").value.trim().toLowerCase();
  return estado.problemas.registros.filter((r) =>
    (est === "" || String(r.estado) === est) &&
    (tipo === "" || r.tipo === tipo) &&
    (!texto || textoBuscable(r).includes(texto)));
}

function pintarProblemas() {
  const filas = problemasFiltrados();
  const visibles = new Set(filas.map((r) => r.id));
  for (const id of [...estado.seleccion]) if (!visibles.has(id)) estado.seleccion.delete(id);

  const total = estado.problemas.total;
  $("resumen-problemas").textContent = filas.length === total
    ? `${fmtNum.format(total)} registros sin enviar en los últimos ${$("f-prob-dias").value} días. Clic en una fila para ver el detalle y el historial.`
    : `${fmtNum.format(filas.length)} de ${fmtNum.format(total)} registros con estos filtros.`;

  $("tabla-problemas").tBodies[0].replaceChildren(...filas.map((r) => {
    const marcado = estado.seleccion.has(r.id);
    const check = el("input", { type: "checkbox", "aria-label": `Seleccionar registro ${r.id}`, checked: marcado,
      onclick: (ev) => ev.stopPropagation(),
      onchange: (ev) => { ev.target.checked ? estado.seleccion.add(r.id) : estado.seleccion.delete(r.id); actualizarSeleccion(); } });
    return el("tr", { class: marcado ? "seleccionada" : null, dataset: { id: r.id }, onclick: () => abrirDetalle(r.id) },
      el("td", { class: "col-check" }, check),
      el("td", { class: "num", text: r.id }),
      el("td", { text: fechaHora(r.fecha), style: "white-space:nowrap" }),
      el("td", { text: r.docto }),
      el("td", {}, el("div", { text: r.maquina || "—" }), el("div", { class: "apagado", text: r.operario || "" })),
      el("td", { class: "num", text: num(r.cantidad) }),
      el("td", { class: "num", text: num(r.kg_lote) }),
      el("td", { text: r.lote || "—" }),
      el("td", {}, insigniaEstado(r.estado)),
      el("td", {},
        el("div", { class: "tipo", text: r.tipo_nombre }),
        el("div", { class: "mensaje", title: r.resultado || "", text: r.resultado || "" }),
        r.estado === 0 ? el("div", { class: "solo", text: "Se reintenta solo cada hora" }) : null));
  }));
  $("vacio-problemas").hidden = filas.length > 0;
  actualizarSeleccion();
}

function seleccionados() {
  const porId = new Map((estado.problemas?.registros || []).map((r) => [r.id, r]));
  return [...estado.seleccion].map((id) => porId.get(id)).filter(Boolean);
}

function actualizarSeleccion() {
  const sel = seleccionados();
  const reintentables = sel.filter((r) => r.estado === 3 || r.estado === 4);
  $("barra-seleccion").hidden = sel.length === 0;
  $("texto-seleccion").textContent = `${sel.length} seleccionado${sel.length === 1 ? "" : "s"}`;
  $("btn-reintentar").textContent = `Reintentar (${reintentables.length})`;
  $("btn-reintentar").disabled = reintentables.length === 0;
  $("btn-marcar-enviado").textContent = `Marcar como enviado (${sel.length})`;

  const visibles = problemasFiltrados();
  const todos = $("check-todos");
  todos.checked = visibles.length > 0 && visibles.every((r) => estado.seleccion.has(r.id));
  todos.indeterminate = !todos.checked && visibles.some((r) => estado.seleccion.has(r.id));
  for (const tr of $("tabla-problemas").tBodies[0].rows) {
    tr.classList.toggle("seleccionada", estado.seleccion.has(Number(tr.dataset.id)));
  }
}

// ---------------------------------------------------------------- acciones sobre registros

const TEXTOS_ACCION = {
  reintentar: {
    titulo: (n) => `Reintentar ${n} registro${n === 1 ? "" : "s"}`,
    texto: "Vuelven a pendiente y se envían a SIESA de inmediato. Corrige antes la causa en SIESA (OP, lote, existencias); si no, el envío volverá a fallar.",
    boton: "Reintentar",
  },
  marcar_enviado: {
    titulo: (n) => `Marcar ${n} registro${n === 1 ? "" : "s"} como enviado${n === 1 ? "" : "s"}`,
    texto: "Hazlo solo si verificaste en SIESA que la entrega ya está registrada: estos registros no se volverán a enviar.",
    boton: "Marcar como enviado",
    peligro: true,
  },
};

async function ejecutarAccion(accion, ids) {
  if (!ids.length) return false;
  const t = TEXTOS_ACCION[accion];
  const usuario = (localStorage.getItem(CLAVE_USUARIO) || "").trim();
  const firma = usuario ? `Quedará en el historial a nombre de ${usuario}.` : "Tip: escribe tu nombre en el botón de la llave para que quede en el historial.";
  const ok = await confirmar(t.titulo(ids.length), `${t.texto} ${firma}`, t.boton, t.peligro);
  if (!ok) return false;
  try {
    const r = await api("/registros/acciones", {
      method: "POST",
      body: JSON.stringify({ accion, ids, usuario: usuario || null, enviar_ahora: accion === "reintentar" }),
    });
    const omitidos = r.omitidos.length ? ` ${r.omitidos.length} omitido(s) porque su estado no lo permite.` : "";
    aviso(`${r.actualizados.length} registro(s) actualizados.${omitidos}${r.envio_iniciado ? " Envío a SIESA iniciado." : ""}`);
    if (r.envio_iniciado) seguirProceso("cargar-siesa");
    return true;
  } catch (e) {
    avisarError(e);
    return false;
  }
}

function confirmar(titulo, texto, boton, peligro = false) {
  const dialogo = $("dialogo-confirmar");
  $("confirmar-titulo").textContent = titulo;
  $("confirmar-texto").textContent = texto;
  const si = $("confirmar-si");
  si.textContent = boton;
  si.classList.toggle("peligro", peligro);
  dialogo.returnValue = "";
  dialogo.showModal();
  return new Promise((resolver) => dialogo.addEventListener("close", () => resolver(dialogo.returnValue === "si"), { once: true }));
}

// ================================================================ detalle (cajón)

let focoAnterior = null;

async function abrirDetalle(id) {
  focoAnterior = document.activeElement;
  $("cajon-titulo").textContent = `Registro ${id}`;
  $("cajon-cuerpo").replaceChildren(el("p", { class: "sub", text: "Cargando…" }));
  $("cajon").hidden = false;
  document.querySelector(".cajon-cabeza [data-cerrar-cajon]").focus();
  try {
    pintarDetalle(await api(`/registros/${encodeURIComponent(id)}`));
  } catch (e) {
    $("cajon-cuerpo").replaceChildren(el("p", { class: "sub", text: "No se pudo cargar el registro." }));
    avisarError(e);
  }
}

function cerrarDetalle() {
  $("cajon").hidden = true;
  $("tooltip").hidden = true;
  if (focoAnterior && document.contains(focoAnterior)) focoAnterior.focus();
}

function pintarDetalle(r) {
  const partes = [];
  partes.push(el("div", {}, insigniaEstado(r.estado)));

  if (r.tipo) {
    partes.push(el("div", { class: "caja-problema" },
      el("h3", { text: r.tipo_nombre }),
      el("p", { text: r.que_hacer }),
      r.resultado ? el("p", { class: "siesa", text: r.resultado }) : null,
      r.estado === 0 ? el("p", { class: "sub", text: "Sigue pendiente: el envío automático lo reintenta cada hora." }) : null));
  }

  const botones = [];
  if (r.estado === 3 || r.estado === 4) {
    botones.push(el("button", { type: "button", class: "boton", onclick: async () => {
      if (await ejecutarAccion("reintentar", [r.id])) { cerrarDetalle(); cargarVista(); }
    } }, "Reintentar"));
  }
  if ([0, 3, 4].includes(r.estado)) {
    botones.push(el("button", { type: "button", class: "boton secundario", onclick: async () => {
      if (await ejecutarAccion("marcar_enviado", [r.id])) { cerrarDetalle(); cargarVista(); }
    } }, "Marcar como enviado"));
  }
  if (botones.length) partes.push(el("div", { class: "botones-cajon" }, botones));

  const datos = [
    ["Fecha de producción", fechaHora(r.fecha)],
    ["OP", r.docto],
    ["Máquina", r.maquina || "—"],
    ["Operario", r.operario || "—"],
    ["Tipo de inventario", [r.tipo_inv, r.und].filter(Boolean).join(" · ") || "—"],
    ["Cantidad", num(r.cantidad)],
    ["Kg del lote", num(r.kg_lote)],
    ["Lote", r.lote || "—"],
  ];
  partes.push(el("dl", { class: "datos" }, datos.flatMap(([k, v]) => [el("dt", { text: k }), el("dd", { text: v })])));

  partes.push(el("h3", { class: "seccion", text: "Historial" }));
  if (r.historial.length) {
    partes.push(el("ol", { class: "historial" }, r.historial.map((h) => el("li", { class: `e${h.estado}` },
      el("div", { class: "cuando", text: `${fechaHora(h.fecha)} · ${h.origen}` }),
      el("div", { class: "que", text: [h.estado_nombre, h.bodega ? `bodega ${h.bodega}` : null,
        h.cantidad != null ? `cantidad ${num(h.cantidad)}` : null].filter(Boolean).join(" · ") }),
      h.detalle ? el("div", { class: "det", text: h.detalle }) : null))));
  } else {
    partes.push(el("p", { class: "sub", text: "Sin historial. El historial se guarda desde la versión del panel; los envíos anteriores no lo tienen." }));
  }
  $("cajon-cuerpo").replaceChildren(...partes);
}

// ================================================================ cargues realizados

async function cargarCargues() {
  const pedido = estado.filtroPendiente?.cargues;
  estado.filtroPendiente = null;
  const hoy = hoyBogota();
  if (pedido) {
    $("f-car-desde").value = pedido.dia;
    $("f-car-hasta").value = pedido.dia;
    $("f-car-documento").value = pedido.documento || "";
  }
  if (!$("f-car-hasta").value) $("f-car-hasta").value = hoy;
  if (!$("f-car-desde").value) $("f-car-desde").value = sumarDias($("f-car-hasta").value, -6);

  const params = new URLSearchParams({ desde: $("f-car-desde").value, hasta: $("f-car-hasta").value });
  estado.cargues = await api(`/cargues?${params}`);
  pintarCargues();
}

function carguesFiltrados() {
  if (!estado.cargues) return [];
  const documento = $("f-car-documento").value;
  const texto = $("f-car-texto").value.trim().toLowerCase();
  return estado.cargues.registros.filter((r) =>
    (!documento || r.documento === documento) && (!texto || textoBuscable(r).includes(texto)));
}

function envioTexto(r) {
  if (r.manual) return "Marcado a mano";
  return r.fecha_envio ? fechaHora(r.fecha_envio) : "—";
}

function pintarCargues() {
  const filas = carguesFiltrados();
  const c = estado.cargues;
  const epp = filas.filter((r) => r.documento === "EPP").length;
  const ept = filas.length - epp;
  let resumen = `${fmtNum.format(filas.length)} cargues enviados a SIESA entre ${diaCorto(c.desde)} y ${diaCorto(c.hasta)}: ` +
    `${fmtNum.format(epp)} EPP de producción (por fecha de producción) y ${fmtNum.format(ept)} EPT de producto terminado (por fecha de cargue).`;
  if (filas.length !== c.total) resumen += ` ${fmtNum.format(c.total)} sin filtros.`;
  if (filas.some((r) => r.documento === "EPP" && !r.fecha_envio && !r.manual)) {
    resumen += " Los EPP anteriores al historial (10-dic) no tienen hora de envío ni bodega.";
  }
  $("resumen-cargues").textContent = resumen;

  $("tabla-cargues").tBodies[0].replaceChildren(...filas.map((r) => {
    const esEpp = r.documento === "EPP";
    return el("tr", esEpp ? { onclick: () => abrirDetalle(r.id) } : { class: "sin-detalle" },
      el("td", {}, el("span", { class: "doc", text: r.documento })),
      el("td", { class: "num", text: r.id }),
      el("td", { text: fechaHora(r.fecha), style: "white-space:nowrap" }),
      el("td", { text: r.docto }),
      el("td", {}, el("div", { text: r.producto || "—" }),
        el("div", { class: "apagado", text: [r.tipo_inv, r.und].filter(Boolean).join(" · ") })),
      el("td", {}, esEpp
        ? [el("div", { text: r.maquina || "—" }), el("div", { class: "apagado", text: r.operario || "" })]
        : el("span", { class: "apagado", text: "Pistola de PT" })),
      el("td", { class: "num", text: num(r.cantidad) }),
      el("td", { class: "num", text: num(r.kg_lote) }),
      el("td", { text: r.lote || "—" }),
      el("td", { class: r.fecha_envio ? null : "apagado", text: envioTexto(r), style: "white-space:nowrap" }),
      el("td", { class: r.bodega ? null : "apagado", text: r.bodega || "—" }));
  }));
  $("vacio-cargues").hidden = filas.length > 0;
}

function exportarCargues() {
  const filas = carguesFiltrados();
  if (!filas.length) return aviso("No hay filas para exportar.");
  const columnas = [
    ["Documento", (r) => r.documento], ["Id", (r) => r.id], ["Fecha", (r) => fechaHora(r.fecha)], ["OP", (r) => r.docto],
    ["Producto", (r) => r.producto], ["Máquina", (r) => r.maquina], ["Operario", (r) => r.operario],
    ["Tipo inventario", (r) => r.tipo_inv], ["Unidad", (r) => r.und], ["Cantidad", (r) => r.cantidad],
    ["Kg lote", (r) => r.kg_lote], ["Lote", (r) => r.lote],
    ["Enviado a SIESA", (r) => (r.manual ? "Marcado a mano" : r.fecha_envio ? fechaHora(r.fecha_envio) : "")],
    ["Bodega", (r) => r.bodega],
  ];
  const celda = (v) => {
    let s = v == null ? "" : String(v);
    if (/^[=+\-@]/.test(s)) s = "'" + s; // evita fórmulas al abrir en Excel
    return /[";\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  };
  const csv = [columnas.map(([n]) => n), ...filas.map((r) => columnas.map(([, f]) => f(r)))]
    .map((fila) => fila.map(celda).join(";")).join("\r\n");
  const enlace = el("a", {
    href: URL.createObjectURL(new Blob(["﻿" + csv], { type: "text/csv;charset=utf-8" })),
    download: `cargues_siesa_${estado.cargues.desde}_${estado.cargues.hasta}.csv`,
  });
  document.body.append(enlace);
  enlace.click();
  setTimeout(() => { URL.revokeObjectURL(enlace.href); enlace.remove(); }, 1000);
}

// ================================================================ producto terminado (pistola)
// Leer la etiqueta (la pistola termina con Enter), escribir el número de cajas y Enter. Migrado de Proyecto-Banda.

const PT_LIMITE = 30;
const PT_SONDEO_RAPIDO_MS = 4000;    // mientras haya cargues enviándose
const PT_SONDEO_LENTO_MS = 20000;
const PT_ESTADOS = {
  0: ["girando", ""],
  1: ["bien", "✓"],
  2: ["critico", "✕"],
};
const fmtClaveDia = new Intl.DateTimeFormat("en-CA", { timeZone: ZONA });

function ptCuando(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  return fmtClaveDia.format(d) === hoyBogota() ? fmtHora.format(d) : fechaHora(iso);
}

function ptMensaje(texto, tipo = "bien") {
  const m = $("pt-mensaje");
  m.className = `mensaje-pt ${tipo}`;
  m.setAttribute("role", tipo === "critico" ? "alert" : "status");
  const icono = tipo === "neutro" ? null : iconoEstado(...PT_ESTADOS[tipo === "critico" ? 2 : 1]);
  m.replaceChildren(...[icono, el("span", { text: texto })].filter(Boolean));
  m.hidden = false;
}

function ptConfirmarAvisos(titulo, avisos, textoSi) {
  const dialogo = $("dialogo-avisos");
  $("avisos-titulo").textContent = titulo;
  $("avisos-lista").replaceChildren(...avisos.map((a) => el("li", { text: a.mensaje })));
  $("avisos-si").textContent = textoSi;
  dialogo.returnValue = "";
  dialogo.showModal();
  return new Promise((resolver) =>
    dialogo.addEventListener("close", () => resolver(dialogo.returnValue === "si"), { once: true }));
}

function ptConsultarCodigo() {
  const pt = estado.pt;
  const codigo = $("pt-codigo").value.trim();
  if (!codigo) {
    pt.op = null;
    ptPintarOp();
    return Promise.resolve(null);
  }
  if (pt.op && pt.op.codigo === codigo) return Promise.resolve(pt.op);
  if (pt.enCurso && pt.enCurso.codigo === codigo) return pt.enCurso.promesa;   // misma lectura en vuelo

  const n = ++pt.consulta;
  pt.op = null;
  ptPintarOp({ buscando: true });
  const promesa = (async () => {
    try {
      const d = await api(`/pt/api/codigo?valor=${encodeURIComponent(codigo)}`);
      if (n !== pt.consulta) return null;          // llegó otra lectura mientras tanto
      pt.op = { ...d, codigo };
      ptPintarOp();
      return pt.op;
    } catch (e) {
      if (n !== pt.consulta) return null;
      pt.op = null;
      ptPintarOp({ error: e.message });
      return null;
    } finally {
      if (pt.enCurso && pt.enCurso.promesa === promesa) pt.enCurso = null;
    }
  })();
  pt.enCurso = { codigo, promesa };
  return promesa;
}

function ptPintarOp({ buscando = false, error = null } = {}) {
  const caja = $("pt-op");
  const op = estado.pt.op;
  caja.className = "op-pt";
  caja.replaceChildren();
  if (buscando) {
    caja.classList.add("buscando");
    caja.append("Buscando la OP…");
  } else if (error) {
    caja.classList.add("error");
    caja.append(el("span", { class: "estado" }, iconoEstado(...PT_ESTADOS[2]), el("span", { text: error })));
  } else if (op) {
    caja.append(
      el("div", { class: "op-titulo" }, `OP ${op.op} · ${op.item || "Ítem sin nombre"}${op.marca ? " — " + op.marca : ""}`),
      el("div", { class: "op-datos" },
        el("span", {}, el("b", { text: num(op.por_caja) }), " por caja"),
        el("span", {}, "Bodega ", el("b", { text: op.bodega })),
        op.pendiente != null
          ? el("span", {}, "Pendiente ", el("b", { text: num(op.pendiente) }), op.cantidad_op != null ? ` de ${num(op.cantidad_op)}` : "")
          : null,
        op.estado_op ? el("span", { text: `OP ${op.estado_op.toLowerCase()}` }) : null,
        op.lote ? el("span", {}, "Lote ", el("b", { text: op.lote })) : null));
  }
  caja.hidden = !(buscando || error || op);
  ptActualizarTotal();
}

function ptCajas() {
  const v = Number($("pt-cajas").value);
  return Number.isInteger(v) && v >= 1 && v <= 9999 ? v : null;
}

function ptActualizarTotal() {
  const op = estado.pt.op;
  const n = ptCajas();
  const total = $("pt-total");
  total.replaceChildren();
  if (op && n) total.append(`${num(n)} × ${num(op.por_caja)} = `, el("b", { text: num(n * op.por_caja) }), " unidades");
}

function ptOlvidarOp() {
  estado.pt.op = null;
  estado.pt.enCurso = null;
  estado.pt.consulta++;
  ptPintarOp();
}

function ptLimpiar() {
  $("pt-codigo").value = "";
  $("pt-cajas").value = "";
  ptOlvidarOp();
  $("pt-codigo").focus();
}

async function ptCargar() {
  const pt = estado.pt;
  if (pt.enviando) return;           // un doble Enter no registra dos veces
  pt.enviando = true;
  const boton = $("pt-cargar");
  boton.disabled = true;
  try {
    const op = await ptConsultarCodigo();
    if (!op) {
      $("pt-codigo").focus();
      $("pt-codigo").select();
      return;
    }
    const n = ptCajas();
    if (!n) {
      ptMensaje("Escriba el número de cajas (entre 1 y 9.999).", "critico");
      $("pt-cajas").focus();
      return;
    }

    boton.textContent = "Registrando…";
    let confirmar = false;
    for (;;) {
      try {
        const d = await api("/pt/api/cargas", {
          method: "POST", body: JSON.stringify({ codigo: op.codigo, cajas: n, confirmar }),
        });
        pt.resaltar = d.id;
        ptMensaje(`Cargue registrado: OP ${d.op}, ${num(d.cantidad)} unidades (${num(d.cajas)} cajas). ` +
                  "Se está enviando a SIESA; el resultado aparece en la lista.");
        ptLimpiar();
        ptCargarLista();
        return;
      } catch (e) {
        if (!(e instanceof ConAvisos) || confirmar) throw e;
        if (await ptConfirmarAvisos("Revise antes de cargar", e.avisos, "Cargar de todas formas")) {
          confirmar = true;
          continue;
        }
        ptMensaje("No se registró el cargue.", "neutro");
        $("pt-codigo").focus();
        $("pt-codigo").select();
        return;
      }
    }
  } catch (e) {
    if (!(e instanceof NoAutorizado)) ptMensaje(e.message, "critico");
  } finally {
    pt.enviando = false;
    boton.disabled = false;
    boton.textContent = "Generar cargue";
  }
}

async function ptReintentar(carga, boton) {
  boton.disabled = true;
  let confirmar = false;
  try {
    for (;;) {
      try {
        await api(`/pt/api/cargas/${carga.id}/reintentar`, { method: "POST", body: JSON.stringify({ confirmar }) });
        ptMensaje(`Reintentando el cargue de la OP ${carga.op} (${num(carga.cantidad)} unidades).`);
        break;
      } catch (e) {
        if (!(e instanceof ConAvisos) || confirmar) throw e;
        if (!(await ptConfirmarAvisos(`Reintentar el cargue de la OP ${carga.op}`, e.avisos, "Reintentar de todas formas"))) break;
        confirmar = true;
      }
    }
  } catch (e) {
    if (!(e instanceof NoAutorizado)) ptMensaje(e.message, "critico");
  } finally {
    $("pt-codigo").focus();   // que la próxima lectura de la pistola no caiga en el botón
    ptCargarLista();
  }
}

function ptFila(c) {
  const icono = c.sin_respuesta ? ["serio", "!"] : (PT_ESTADOS[c.estado] || ["serio", "?"]);
  const reintentable = c.estado === 2 || c.sin_respuesta;
  const clases = [c.estado === 2 ? "con-error" : "", c.id === estado.pt.resaltar ? "nuevo" : ""].join(" ").trim();
  const detalle = c.error || (c.sin_respuesta ? "La app se reinició mientras se enviaba. Verifique en SIESA." : "");
  return el("tr", { class: clases || null },
    el("td", { text: ptCuando(c.fecha), style: "white-space:nowrap" }),
    el("td", { text: String(c.op) }),
    el("td", {},
      c.item || el("span", { class: "apagado", text: "OP fuera de la lista sincronizada" }),
      c.marca ? el("div", { class: "apagado", text: c.marca }) : null),
    el("td", { class: "num", text: num(c.cantidad) }),
    el("td", {}, el("span", { class: "estado" }, iconoEstado(...icono), c.estado_nombre)),
    el("td", { class: "detalle", text: detalle }),
    el("td", {}, reintentable
      ? el("button", { type: "button", class: "boton-texto", text: "Reintentar",
                       onclick: (ev) => ptReintentar(c, ev.currentTarget) })
      : null));
}

async function ptCargarLista() {
  const pt = estado.pt;
  clearTimeout(pt.temporizador);
  let rapido = false;
  try {
    const d = await api(`/pt/api/cargas?limite=${PT_LIMITE}`);
    $("pt-tabla").tBodies[0].replaceChildren(...d.cargas.map(ptFila));
    $("pt-vacio").hidden = d.cargas.length > 0;
    if (d.cargas.some((c) => c.id === pt.resaltar)) pt.resaltar = null;   // se resalta una sola vez
    rapido = d.cargas.some((c) => c.estado === 0 && !c.sin_respuesta);
    $("actualizado").textContent = `Actualizado ${fmtHora.format(new Date())}`;
  } catch (e) {
    if (!(e instanceof NoAutorizado)) $("actualizado").textContent = "Sin conexión con el servidor";
  } finally {
    clearTimeout(pt.temporizador);
    if (estado.vista === "pt" && document.visibilityState === "visible") {
      pt.temporizador = setTimeout(ptCargarLista, rapido ? PT_SONDEO_RAPIDO_MS : PT_SONDEO_LENTO_MS);
    }
  }
}

async function cargarPt() {
  $("pt-bloqueado").hidden = estado.pt.registrar !== false;
  await ptCargarLista();
  if (!document.querySelector("dialog[open]")) $("pt-codigo").focus();
}

// Qué abre la clave de este navegador: con la de estación (PT_API_KEY) solo se ve la pestaña de producto terminado
async function detectarAlcance() {
  try {
    const a = await api("/pt/api/acceso");
    estado.soloPt = !a.panel;
    estado.pt.registrar = a.registrar;
  } catch (e) {
    if (!(e instanceof NoAutorizado)) console.error(e);
  }
  for (const a of document.querySelectorAll(".pestanas a")) a.hidden = estado.soloPt && a.dataset.vista !== "pt";
}

// ================================================================ configuración (clave y usuario)

function abrirConfig(mensaje) {
  const dialogo = $("dialogo-config");
  if (dialogo.open) return;
  if (mensaje) $("config-mensaje").textContent = mensaje;
  $("config-clave").value = localStorage.getItem(CLAVE_API) || "";
  $("config-usuario").value = localStorage.getItem(CLAVE_USUARIO) || "";
  dialogo.returnValue = "";
  dialogo.showModal();
}

$("dialogo-config").addEventListener("close", () => {
  if ($("dialogo-config").returnValue !== "guardar") return;
  const clave = $("config-clave").value.trim();
  const usuario = $("config-usuario").value.trim();
  clave ? localStorage.setItem(CLAVE_API, clave) : localStorage.removeItem(CLAVE_API);
  usuario ? localStorage.setItem(CLAVE_USUARIO, usuario) : localStorage.removeItem(CLAVE_USUARIO);
  ptOlvidarOp();
  detectarAlcance().then(irAVista);
});

// ================================================================ eventos

window.addEventListener("hashchange", irAVista);
$("btn-refrescar").addEventListener("click", cargarVista);
$("btn-config").addEventListener("click", () => abrirConfig());

for (const boton of document.querySelectorAll("[data-alternar-tabla]")) {
  boton.addEventListener("click", () => {
    const nombre = boton.dataset.alternarTabla;
    const tabla = $(`tabla-${nombre}`);
    tabla.hidden = !tabla.hidden;
    $(`grafico-${nombre}`).hidden = !tabla.hidden;
    if (nombre === "dias") $("leyenda-dias").hidden = !tabla.hidden;
    boton.textContent = tabla.hidden ? "Ver tabla" : "Ver gráfico";
  });
}

$("f-prob-dias").addEventListener("change", cargarVista);
for (const id of ["f-prob-estado", "f-prob-tipo"]) $(id).addEventListener("change", pintarProblemas);
$("f-prob-texto").addEventListener("input", pintarProblemas);
$("check-todos").addEventListener("change", (ev) => {
  for (const r of problemasFiltrados()) ev.target.checked ? estado.seleccion.add(r.id) : estado.seleccion.delete(r.id);
  pintarProblemas();
});
$("btn-limpiar-seleccion").addEventListener("click", () => { estado.seleccion.clear(); pintarProblemas(); });
$("btn-reintentar").addEventListener("click", async () => {
  const ids = seleccionados().filter((r) => r.estado === 3 || r.estado === 4).map((r) => r.id);
  if (await ejecutarAccion("reintentar", ids)) cargarVista();
});
$("btn-marcar-enviado").addEventListener("click", async () => {
  if (await ejecutarAccion("marcar_enviado", seleccionados().map((r) => r.id))) cargarVista();
});

for (const id of ["f-car-desde", "f-car-hasta"]) $(id).addEventListener("change", cargarVista);
$("f-car-documento").addEventListener("change", pintarCargues);
$("f-car-texto").addEventListener("input", pintarCargues);

// Producto terminado: la pistola termina con Enter; el foco pasa de inmediato a las cajas para que lo que el
// operario escriba antes de que responda el servidor no caiga en el código. La OP se busca mientras tanto.
$("pt-codigo").addEventListener("keydown", (ev) => {
  if (ev.key !== "Enter") return;
  ev.preventDefault();
  if (!$("pt-codigo").value.trim()) return;
  $("pt-cajas").focus();
  $("pt-cajas").select();
  ptConsultarCodigo().then((op) => {
    if (!op && estado.pt.op === null && !estado.pt.enCurso && !$("pt-cajas").value) {
      $("pt-codigo").focus();
      $("pt-codigo").select();
    }
  });
});
$("pt-codigo").addEventListener("input", () => {
  $("pt-mensaje").hidden = true;
  const codigo = $("pt-codigo").value.trim();
  const vigente = (estado.pt.op && estado.pt.op.codigo) || (estado.pt.enCurso && estado.pt.enCurso.codigo);
  if (vigente && vigente !== codigo) ptOlvidarOp();
});
$("pt-codigo").addEventListener("change", ptConsultarCodigo);
$("pt-cajas").addEventListener("input", ptActualizarTotal);
$("pt-form").addEventListener("submit", (ev) => {
  ev.preventDefault();
  ptCargar();
});

// En producto terminado, si el foco quedó fuera de los campos, lo que lea la pistola va al código SIESA
document.addEventListener("keydown", (ev) => {
  if (estado.vista !== "pt" || document.querySelector("dialog[open]") || !$("cajon").hidden) return;
  const t = ev.target;
  if (t instanceof HTMLInputElement || t instanceof HTMLTextAreaElement || t instanceof HTMLSelectElement) return;
  if (ev.key.length === 1 && !ev.ctrlKey && !ev.metaKey && !ev.altKey) $("pt-codigo").focus();
});

document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible" && estado.vista === "pt") ptCargarLista();
});
$("btn-exportar").addEventListener("click", exportarCargues);

for (const n of document.querySelectorAll("[data-cerrar-cajon]")) n.addEventListener("click", cerrarDetalle);
document.addEventListener("keydown", (ev) => { if (ev.key === "Escape" && !$("cajon").hidden) cerrarDetalle(); });

// Redibuja el gráfico diario al cambiar el ancho
let anchoPrevio = 0;
new ResizeObserver((entradas) => {
  const ancho = Math.round(entradas[0].contentRect.width);
  if (ancho && ancho !== anchoPrevio && estado.resumen && estado.vista === "resumen") {
    anchoPrevio = ancho;
    pintarDias(estado.resumen.por_dia);
  }
}).observe($("grafico-dias"));

// Refresco automático del resumen cada minuto (si la pestaña está visible y no hay diálogos abiertos)
setInterval(() => {
  if (document.visibilityState === "visible" && estado.vista === "resumen" && $("cajon").hidden &&
      !document.querySelector("dialog[open]")) cargarVista();
}, 60000);

detectarAlcance().then(irAVista);
