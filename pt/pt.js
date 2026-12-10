/* Cargue de producto terminado · Kos Productions
   Pantalla de las estaciones con pistola lectora: leer la etiqueta (la pistola termina con Enter), escribir el
   número de cajas y Enter. Sin dependencias: consume /pt/api de esta misma app. Los datos de la base se
   insertan siempre como texto (textContent), nunca como HTML. */
"use strict";

const CLAVE_API = "kos_pt_api_key";
const ZONA = "America/Bogota";
const LIMITE = 30;
const SONDEO_RAPIDO_MS = 4000;    // mientras haya cargues enviándose
const SONDEO_LENTO_MS = 20000;

const fmtNum = new Intl.NumberFormat("es-CO", { maximumFractionDigits: 0 });
const fmtHora = new Intl.DateTimeFormat("es-CO", { timeZone: ZONA, hour: "2-digit", minute: "2-digit", hour12: false });
const fmtDia = new Intl.DateTimeFormat("es-CO", { timeZone: ZONA, day: "2-digit", month: "short" });
const fmtDiaClave = new Intl.DateTimeFormat("en-CA", { timeZone: ZONA });

const ESTADOS = {
  0: { clase: "girando", simbolo: "" },
  1: { clase: "bien", simbolo: "✓" },
  2: { clase: "critico", simbolo: "✕" },
};
const SIN_RESPUESTA = { clase: "serio", simbolo: "!" };

const estado = {
  op: null,            // OP leída: {codigo, op, por_caja, item, marca, bodega, pendiente, ...}
  consulta: 0,         // descarta respuestas viejas de /codigo
  enCurso: null,       // consulta de /codigo en vuelo: {codigo, promesa}
  enviando: false,
  resaltar: null,      // id del cargue recién creado (se resalta una vez en la lista)
  temporizador: null,
};

// ================================================================ utilidades

const $ = (id) => document.getElementById(id);

function el(etiqueta, props, ...hijos) {
  const nodo = document.createElement(etiqueta);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k === "class") nodo.className = v;
    else if (k === "text") nodo.textContent = v;
    else if (k.startsWith("on")) nodo.addEventListener(k.slice(2), v);
    else nodo.setAttribute(k, v === true ? "" : v);
  }
  for (const h of hijos.flat()) {
    if (h == null || h === false) continue;
    nodo.append(h instanceof Node ? h : document.createTextNode(String(h)));
  }
  return nodo;
}

const num = (v) => (v == null || v === "" ? "—" : fmtNum.format(Number(v)));

function cuando(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  const hoy = fmtDiaClave.format(new Date()) === fmtDiaClave.format(d);
  return hoy ? fmtHora.format(d) : `${fmtDia.format(d)} ${fmtHora.format(d)}`;
}

function iconoEstado(e) {
  return el("span", { class: `icono-estado ${e.clase}`, "aria-hidden": "true", text: e.simbolo });
}

function mensaje(texto, tipo = "bien") {
  const m = $("mensaje");
  m.className = `mensaje ${tipo}`;
  m.setAttribute("role", tipo === "critico" ? "alert" : "status");
  m.replaceChildren(tipo === "neutro" ? "" : iconoEstado(ESTADOS[tipo === "critico" ? 2 : 1]), el("span", { text: texto }));
  m.hidden = false;
}

// ================================================================ API

class NoAutorizado extends Error {}
class ConAvisos extends Error {
  constructor(detalle) {
    super(detalle.mensaje || "Revise antes de continuar.");
    this.avisos = detalle.avisos || [];
  }
}

function textoError(cuerpo, status) {
  const d = cuerpo && cuerpo.detail;
  if (typeof d === "string") return d;
  if (Array.isArray(d)) return "Revise los datos: " + d.map((e) => e.msg).join("; ");
  if (d && d.mensaje) return d.mensaje;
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
    abrirConfig("Falta la clave de la estación o no es válida. Escríbala para continuar.");
    throw new NoAutorizado("Falta la clave de la estación.");
  }
  let cuerpo = null;
  try { cuerpo = await r.json(); } catch { /* sin cuerpo JSON */ }
  if (r.status === 409 && cuerpo && cuerpo.detail && Array.isArray(cuerpo.detail.avisos)) throw new ConAvisos(cuerpo.detail);
  if (!r.ok) throw new Error(textoError(cuerpo, r.status));
  return cuerpo;
}

function confirmarAvisos(titulo, avisos, textoSi) {
  const dialogo = $("dialogo-avisos");
  $("avisos-titulo").textContent = titulo;
  $("avisos-lista").replaceChildren(...avisos.map((a) => el("li", { text: a.mensaje })));
  $("avisos-si").textContent = textoSi;
  dialogo.returnValue = "";
  dialogo.showModal();
  return new Promise((resolver) =>
    dialogo.addEventListener("close", () => resolver(dialogo.returnValue === "si"), { once: true }));
}

// ================================================================ OP leída y total

function consultarCodigo() {
  const codigo = $("codigo").value.trim();
  if (!codigo) {
    estado.op = null;
    pintarOp();
    return Promise.resolve(null);
  }
  if (estado.op && estado.op.codigo === codigo) return Promise.resolve(estado.op);
  if (estado.enCurso && estado.enCurso.codigo === codigo) return estado.enCurso.promesa;   // misma lectura en vuelo

  const n = ++estado.consulta;
  estado.op = null;
  pintarOp({ buscando: true });
  const promesa = (async () => {
    try {
      const d = await api(`/pt/api/codigo?valor=${encodeURIComponent(codigo)}`);
      if (n !== estado.consulta) return null;          // llegó otra lectura mientras tanto
      estado.op = { ...d, codigo };
      pintarOp();
      return estado.op;
    } catch (e) {
      if (n !== estado.consulta) return null;
      estado.op = null;
      pintarOp({ error: e.message });
      return null;
    } finally {
      if (estado.enCurso && estado.enCurso.promesa === promesa) estado.enCurso = null;
    }
  })();
  estado.enCurso = { codigo, promesa };
  return promesa;
}

function pintarOp({ buscando = false, error = null } = {}) {
  const caja = $("op");
  caja.className = "op";
  caja.replaceChildren();
  const op = estado.op;
  if (buscando) {
    caja.classList.add("buscando");
    caja.append("Buscando la OP…");
  } else if (error) {
    caja.classList.add("error");
    caja.append(el("span", { class: "estado" }, iconoEstado(ESTADOS[2]), el("span", { text: error })));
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
  actualizarTotal();
}

function cajas() {
  const v = Number($("cajas").value);
  return Number.isInteger(v) && v >= 1 && v <= 9999 ? v : null;
}

function actualizarTotal() {
  const op = estado.op;
  const n = cajas();
  const total = $("total");
  total.replaceChildren();
  if (op && n) total.append(`${num(n)} × ${num(op.por_caja)} = `, el("b", { text: num(n * op.por_caja) }), " unidades");
}

function olvidarOp() {
  estado.op = null;
  estado.enCurso = null;
  estado.consulta++;
  pintarOp();
}

function limpiarFormulario() {
  $("codigo").value = "";
  $("cajas").value = "";
  olvidarOp();
  $("codigo").focus();
}

// ================================================================ cargue

async function cargar() {
  if (estado.enviando) return;     // un doble Enter no registra dos veces
  estado.enviando = true;
  const boton = $("btn-cargar");
  boton.disabled = true;
  try {
    const op = await consultarCodigo();
    if (!op) {
      $("codigo").focus();
      $("codigo").select();
      return;
    }
    const n = cajas();
    if (!n) {
      mensaje("Escriba el número de cajas (entre 1 y 9.999).", "critico");
      $("cajas").focus();
      return;
    }

    boton.textContent = "Registrando…";
    let confirmar = false;
    for (;;) {
      try {
        const d = await api("/pt/api/cargas", {
          method: "POST", body: JSON.stringify({ codigo: op.codigo, cajas: n, confirmar }),
        });
        estado.resaltar = d.id;
        mensaje(`Cargue registrado: OP ${d.op}, ${num(d.cantidad)} unidades (${num(d.cajas)} cajas). ` +
                "Se está enviando a SIESA; el resultado aparece en la lista.");
        limpiarFormulario();
        cargarLista();
        return;
      } catch (e) {
        if (!(e instanceof ConAvisos) || confirmar) throw e;
        if (await confirmarAvisos("Revise antes de cargar", e.avisos, "Cargar de todas formas")) {
          confirmar = true;
          continue;
        }
        mensaje("No se registró el cargue.", "neutro");
        $("codigo").focus();
        $("codigo").select();
        return;
      }
    }
  } catch (e) {
    if (!(e instanceof NoAutorizado)) mensaje(e.message, "critico");
  } finally {
    estado.enviando = false;
    boton.disabled = false;
    boton.textContent = "Generar cargue";
  }
}

async function reintentar(carga, boton) {
  boton.disabled = true;
  let confirmar = false;
  try {
    for (;;) {
      try {
        await api(`/pt/api/cargas/${carga.id}/reintentar`, { method: "POST", body: JSON.stringify({ confirmar }) });
        mensaje(`Reintentando el cargue de la OP ${carga.op} (${num(carga.cantidad)} unidades).`);
        break;
      } catch (e) {
        if (!(e instanceof ConAvisos) || confirmar) throw e;
        if (!(await confirmarAvisos(`Reintentar el cargue de la OP ${carga.op}`, e.avisos, "Reintentar de todas formas"))) break;
        confirmar = true;
      }
    }
  } catch (e) {
    if (!(e instanceof NoAutorizado)) mensaje(e.message, "critico");
  } finally {
    $("codigo").focus();   // que la próxima lectura de la pistola no caiga en el botón
    cargarLista();
  }
}

// ================================================================ lista

function filaCarga(c) {
  const e = c.sin_respuesta ? SIN_RESPUESTA : (ESTADOS[c.estado] || { clase: "serio", simbolo: "?" });
  const reintentable = c.estado === 2 || c.sin_respuesta;
  const clases = [c.estado === 2 ? "con-error" : "", c.id === estado.resaltar ? "nuevo" : ""].join(" ").trim();
  const detalle = c.error || (c.sin_respuesta ? "La app se reinició mientras se enviaba. Verifique en SIESA." : "");
  return el("tr", { class: clases || null },
    el("td", { text: cuando(c.fecha) }),
    el("td", { text: String(c.op) }),
    el("td", {},
      c.item || el("span", { class: "apagado", text: "OP fuera de la lista sincronizada" }),
      c.marca ? el("div", { class: "apagado", text: c.marca }) : null),
    el("td", { class: "num", text: num(c.cantidad) }),
    el("td", {}, el("span", { class: "estado" }, iconoEstado(e), c.estado_nombre)),
    el("td", { class: "detalle", text: detalle }),
    el("td", {}, reintentable
      ? el("button", { type: "button", class: "boton-texto", text: "Reintentar",
                       onclick: (ev) => reintentar(c, ev.currentTarget) })
      : null));
}

function pintarLista(cargas) {
  $("cuerpo-lista").replaceChildren(...cargas.map(filaCarga));
  $("lista-vacia").hidden = cargas.length > 0;
  if (cargas.some((c) => c.id === estado.resaltar)) estado.resaltar = null;   // se resalta una sola vez
}

async function cargarLista() {
  clearTimeout(estado.temporizador);
  let rapido = false;
  try {
    const d = await api(`/pt/api/cargas?limite=${LIMITE}`);
    pintarLista(d.cargas);
    rapido = d.cargas.some((c) => c.estado === 0 && !c.sin_respuesta);
    $("actualizado").textContent = `Actualizado ${fmtHora.format(new Date())}`;
  } catch (e) {
    if (!(e instanceof NoAutorizado)) $("actualizado").textContent = "Sin conexión con el servidor";
  } finally {
    clearTimeout(estado.temporizador);
    if (document.visibilityState === "visible") {
      estado.temporizador = setTimeout(cargarLista, rapido ? SONDEO_RAPIDO_MS : SONDEO_LENTO_MS);
    }
  }
}

// ================================================================ clave de la estación

function abrirConfig(texto) {
  const dialogo = $("dialogo-config");
  if (dialogo.open) return;
  if (texto) $("config-mensaje").textContent = texto;
  $("config-clave").value = localStorage.getItem(CLAVE_API) || "";
  dialogo.returnValue = "";
  dialogo.showModal();
}

$("dialogo-config").addEventListener("close", () => {
  if ($("dialogo-config").returnValue === "guardar") {
    const clave = $("config-clave").value.trim();
    clave ? localStorage.setItem(CLAVE_API, clave) : localStorage.removeItem(CLAVE_API);
    estado.op = null;
    cargarLista();
    if ($("codigo").value.trim()) consultarCodigo();
  }
  $("codigo").focus();
});

// ================================================================ eventos

$("codigo").addEventListener("keydown", (ev) => {
  if (ev.key !== "Enter") return;
  ev.preventDefault();                    // la pistola termina con Enter: pasar a las cajas, no enviar
  if (!$("codigo").value.trim()) return;
  // El foco pasa de inmediato a las cajas: si el operario escribe antes de que responda el servidor,
  // los dígitos no deben caer en el código. La OP se busca mientras tanto.
  $("cajas").focus();
  $("cajas").select();
  consultarCodigo().then((op) => {
    if (!op && estado.op === null && !estado.enCurso && !$("cajas").value) {
      $("codigo").focus();
      $("codigo").select();
    }
  });
});
$("codigo").addEventListener("input", () => {
  $("mensaje").hidden = true;
  const codigo = $("codigo").value.trim();
  const vigente = (estado.op && estado.op.codigo) || (estado.enCurso && estado.enCurso.codigo);
  if (vigente && vigente !== codigo) olvidarOp();
});
$("codigo").addEventListener("change", consultarCodigo);
$("cajas").addEventListener("input", actualizarTotal);
$("form-cargue").addEventListener("submit", (ev) => {
  ev.preventDefault();
  cargar();
});
$("btn-config").addEventListener("click", () => abrirConfig());

// Si el foco quedó fuera de los campos, lo que lea la pistola va al código SIESA
document.addEventListener("keydown", (ev) => {
  if (document.querySelector("dialog[open]")) return;
  const t = ev.target;
  if (t instanceof HTMLInputElement || t instanceof HTMLTextAreaElement || t instanceof HTMLSelectElement) return;
  if (ev.key.length === 1 && !ev.ctrlKey && !ev.metaKey && !ev.altKey) $("codigo").focus();
});

document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") cargarLista();
});

cargarLista();
$("codigo").focus();
