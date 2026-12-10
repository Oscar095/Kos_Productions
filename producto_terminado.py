"""Cargue de producto terminado (EPT) con pistola lectora de códigos de barras.

La pantalla es la pestaña "Producto terminado" del panel (/panel/#pt); este módulo es su API (/pt/api).
Migrado de Proyecto-Banda (app Flask "CargasPTKOS", commit c50ff1e): lee el código SIESA de la etiqueta igual,
usa el mismo conector de entregas (API_CARGUES_SIESA, documento EPT) y la misma tabla cargas_pt. Por eso las
dos apps pueden funcionar en paralelo mientras se cambian las estaciones de la pistola.

Cambios frente a la app anterior:
- El EPT sale con la fecha de hoy en Colombia (antes, después de las 19:00 salía con la del día siguiente).
- Doble lectura: si la misma OP y cantidad se cargó hace menos de 2 minutos, se pide confirmación (el sufijo
  al azar del código impedía detectarla). También se pide si la cantidad supera lo pendiente de la OP.
- Un cargue con error se reintenta desde su fila, sin volver a leer la etiqueta.
- La lista muestra todos los cargues, aunque la OP ya no esté en op_numeros.
- Se quitó la generación de rótulos en PDF (no funcionaba en la app anterior).

Estados de cargas_pt (los mismos de la app anterior): 0 = enviando, 1 = cargado, 2 = error.
`fecha` se guarda en UTC, como en la app anterior; al reintentar pasa a ser la hora del último intento.
"""
import json
import logging
import re
import secrets
from datetime import datetime, timedelta, timezone

import requests
from fastapi import APIRouter, BackgroundTasks, Header, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import text

import config
from connekta import HEADERS, detalle_error, fecha_siesa
from db import engine

ENVIANDO, CARGADO, ERROR = 0, 1, 2
NOMBRES_ESTADO = {ENVIANDO: "Enviando", CARGADO: "Cargado", ERROR: "Error"}
ESTADOS_OP = {1: "Aprobada", 2: "Comprometida", 3: "Cumplida"}

TIPO_INV_PT = "IN1430K.ex"
BODEGAS_PT = ("018", "020")       # internacionales, nacionales
BODEGA_PT_DEFECTO = "020"
SUFIJO_APP = "KP"                 # fin de codigo_raw en los cargues de esta app (la anterior pone 4 dígitos al azar)
LARGO_CODIGO_RAW = 50             # cargas_pt.codigo_raw es nvarchar(50)
SEGUNDOS_DUPLICADO = 120          # misma OP y cantidad dentro de esta ventana = posible doble lectura
MINUTOS_SIN_RESPUESTA = 10        # un envío que sigue en 0 después de esto se cortó (reinicio de la app)
HORA_COLOMBIA = timezone(timedelta(hours=-5))

router = APIRouter(tags=["Producto terminado"])


# ---------------------------------------------------------------- utilidades

def _texto(valor):
    if valor is None or (isinstance(valor, float) and valor != valor):  # None o NaN
        return ""
    return str(valor).strip()


def _miles(valor):
    return f"{int(round(valor)):,}".replace(",", ".")


def leer_codigo_siesa(codigo):
    """(OP, unidades por caja) del código SIESA de la etiqueta.

    Mismas posiciones que la app anterior: la OP son los caracteres 11 a 15 y las unidades por caja los
    4 que empiezan 8 caracteres antes del final.
    """
    codigo = (codigo or "").strip()
    op = codigo[:15][-5:].strip()
    por_caja = codigo[-8:][:4].strip()
    valido = (len(codigo) >= 15 and re.fullmatch(r"[0-9]+", op) and re.fullmatch(r"[0-9]+", por_caja)
              and int(op) > 0 and int(por_caja) > 0)
    if not valido:
        raise ValueError("El código leído no tiene el formato de la etiqueta SIESA (la OP en las posiciones "
                         "11 a 15 y las unidades por caja al final). Vuelva a leer la etiqueta.")
    return int(op), int(por_caja)


def bodega_pt(rowid_bodega):
    """018 si la OP es de internacionales; cualquier otra bodega va a 020 (igual que la app anterior)."""
    try:
        codigo = config.BODEGAS.get(int(rowid_bodega))
    except (TypeError, ValueError):
        codigo = None
    return codigo if codigo in BODEGAS_PT else BODEGA_PT_DEFECTO


def codigo_barras_item(valor):
    """Código de barras del ítem como texto, sin el '.0' que queda si llegó como número."""
    return re.sub(r"\.0+$", "", _texto(valor))


def armar_codigo_raw(op, cod_barras, bodega, lote, cantidad):
    """Mismo formato de la app anterior ("OP código bodega lote cantidad sufijo"); '-' marca un dato vacío."""
    partes = [op, cod_barras or "-", bodega, lote or "-", cantidad, SUFIJO_APP]
    return " ".join(str(p) for p in partes)[:LARGO_CODIGO_RAW]


def datos_codigo_raw(valor):
    """(código de barras, bodega, lote) guardados en codigo_raw, de esta app o de la anterior."""
    partes = (valor or "").split()
    if len(partes) < 4:
        raise ValueError(f"El cargue no tiene los datos de la entrega (codigo_raw = {valor!r}).")

    def limpio(dato):
        return "" if dato in ("-", "None", "nan") else dato

    return limpio(partes[1]), partes[2], limpio(partes[3])


def armar_payload(*, op, cod_barras, bodega, lote, cantidad, notas, fecha=None):
    """Entrega de producto terminado (EPT) para el conector de entregas: el mismo payload de la app anterior."""
    return {
        "Documentos": [
            {
                "f350_id_tipo_docto": "EPT",
                "f350_consec_docto": 1,
                "f350_fecha": fecha_siesa(fecha),  # hoy en Colombia, no la fecha UTC del servidor
                "f350_notas": notas,
            }
        ],
        "Movimientos": [
            {
                "f470_id_tipo_docto": "EPT",
                "f470_consec_docto": 1,
                "f470_nro_registro": 1,
                "f850_consec_docto": int(op),
                "f470_id_item": "",
                "f470_referencia_item": "",
                "f470_codigo_barras": str(cod_barras),
                "f470_id_ext1_detalle": "",
                "f470_id_ext2_detalle": "",
                "f470_id_bodega": str(bodega),
                "f470_id_lote": str(lote),
                "f470_cant_base_entrega": int(cantidad),
            }
        ],
    }


def pendiente_op(datos):
    """Unidades que le faltan a la OP: ordenadas - completadas (última sincronización) - cargadas desde entonces."""
    if datos.get("cantidad") is None:
        return None
    faltan = float(datos["cantidad"]) - float(datos.get("completada") or 0) - float(datos.get("cargado_despues") or 0)
    return max(0, int(round(faltan)))


def resumen_op(op, por_caja, datos):
    return {
        "op": op,
        "por_caja": por_caja,
        "item": _texto(datos.get("item")),
        "marca": _texto(datos.get("marca")),
        "bodega": bodega_pt(datos.get("bodega")),
        "lote": _texto(datos.get("lote")),
        "cod_barras": codigo_barras_item(datos.get("cod_barras")),
        "cantidad_op": None if datos.get("cantidad") is None else int(round(float(datos["cantidad"]))),
        "pendiente": pendiente_op(datos),
        "estado_op": ESTADOS_OP.get(datos.get("estados")),
    }


def aviso_supera_pendiente(op, cantidad, pendiente):
    if pendiente is None or cantidad <= pendiente:
        return None
    return {"tipo": "supera_pendiente",
            "mensaje": f"La cantidad ({_miles(cantidad)}) supera lo pendiente de la OP {op} "
                       f"({_miles(pendiente)} unidades según SIESA y los cargues de hoy)."}


# ---------------------------------------------------------------- base de datos y envío

def datos_op(op):
    """Producto terminado de la OP en op_numeros (o None si no está), con lo cargado desde la última sincronización."""
    with engine.connect() as conn:
        fila = conn.execute(text("""
            SELECT TOP 1 o.docto, CAST(o.item AS nvarchar(200)) item, CAST(o.marca AS nvarchar(200)) marca,
                   CAST(o.cod_barras AS nvarchar(50)) cod_barras, o.bodega, CAST(o.lote AS nvarchar(50)) lote,
                   o.cantidad, o.cant_consumida completada, o.estados,
                   (SELECT ISNULL(SUM(c.cantidad), 0) FROM cargas_pt c
                     WHERE c.documento = o.docto AND c.estado IN (0, 1) AND c.fecha >= o.created_at) cargado_despues
            FROM op_numeros o
            WHERE o.docto = :op AND CAST(o.tipo_inv AS nvarchar(50)) = :tipo
            ORDER BY o.Id"""), {"op": op, "tipo": TIPO_INV_PT}).mappings().first()
    return dict(fila) if fila else None


def registrar_carga(*, op, cod_barras, bodega, lote, cantidad, avisos, confirmar):
    """Guarda el cargue en estado 0 y devuelve (id, []). Sin confirmar y con avisos no guarda nada: (None, avisos).

    La búsqueda de la doble lectura y la inserción van en una sola transacción con bloqueo, para que dos
    lecturas casi simultáneas no pasen ambas el control.
    """
    avisos = list(avisos)
    with engine.begin() as conn:
        if not confirmar:
            previo = conn.execute(text("""
                SELECT TOP 1 DATEDIFF(SECOND, fecha, GETUTCDATE()) segundos
                FROM cargas_pt WITH (UPDLOCK, HOLDLOCK)
                WHERE documento = :op AND cantidad = :cantidad AND estado IN (0, 1)
                      AND fecha >= DATEADD(SECOND, :ventana, GETUTCDATE())
                ORDER BY fecha DESC"""), {"op": op, "cantidad": cantidad, "ventana": -SEGUNDOS_DUPLICADO}).first()
            if previo is not None:
                avisos.append({"tipo": "duplicado",
                               "mensaje": f"Hace {max(0, previo.segundos)} segundos ya se cargaron "
                                          f"{_miles(cantidad)} unidades de la OP {op}. ¿Es otra estiba?"})
            if avisos:
                return None, avisos
        nuevo = conn.execute(text("""
            INSERT INTO cargas_pt (codigo_raw, codigo_barras, fecha, documento, estado, cantidad)
            OUTPUT INSERTED.Id
            VALUES (:codigo_raw, :cod_barras, GETUTCDATE(), :op, 0, :cantidad)"""), {
            "codigo_raw": armar_codigo_raw(op, cod_barras, bodega, lote, cantidad),
            "cod_barras": cod_barras, "op": op, "cantidad": cantidad}).scalar_one()
    return nuevo, []


def _enviar(fila):
    """Arma el EPT de un cargue y lo envía a SIESA. Devuelve (estado, detalle, payload)."""
    try:
        cod_barras_raw, bodega, lote = datos_codigo_raw(fila["codigo_raw"])
        cod_barras = codigo_barras_item(fila["codigo_barras"]) or cod_barras_raw
        payload = armar_payload(op=fila["documento"], cod_barras=cod_barras, bodega=bodega, lote=lote,
                                cantidad=fila["cantidad"], notas=f"Sistema Automatizado - cargue PT {fila['Id']}")
    except (TypeError, ValueError) as e:
        return ERROR, f"No se pudo armar la entrega: {e}", None
    try:
        response = requests.post(config.API_CARGUES_SIESA, json=payload, headers=HEADERS,
                                 timeout=config.TIMEOUT_SIESA)
    except Exception as e:
        logging.error("Cargue PT %s: sin respuesta de SIESA: %s", fila["Id"], e)
        return ERROR, (f"Sin respuesta de SIESA ({type(e).__name__}). Antes de reintentar, verifique en SIESA "
                       f"si la entrega de la OP {fila['documento']} quedó registrada."), payload
    if response.ok:
        logging.info("Cargue PT %s: OP %s, %s unidades en la %s", fila["Id"], fila["documento"],
                     fila["cantidad"], bodega)
        return CARGADO, None, payload
    detalle = detalle_error(response)
    logging.error("Cargue PT %s rechazado por SIESA: %s", fila["Id"], detalle)
    return ERROR, detalle, payload


def enviar_carga(id_carga):
    """Envía a SIESA un cargue en estado 0 y deja el resultado en su fila (1 = cargado, 2 = error)."""
    with engine.connect() as conn:
        fila = conn.execute(text("""
            SELECT Id, documento, cantidad, estado, CAST(codigo_raw AS nvarchar(50)) codigo_raw,
                   CAST(codigo_barras AS nvarchar(50)) codigo_barras
            FROM cargas_pt WHERE Id = :id"""), {"id": id_carga}).mappings().first()
    if fila is None or fila["estado"] != ENVIANDO:
        logging.warning("Cargue PT %s: no está pendiente de envío; no se envía.", id_carga)
        return
    estado, detalle, payload = _enviar(fila)
    with engine.begin() as conn:
        if estado == CARGADO:
            conn.execute(text("UPDATE cargas_pt SET estado = 1, codigo_error = NULL WHERE Id = :id AND estado = 0"),
                         {"id": id_carga})
        else:
            conn.execute(text("UPDATE cargas_pt SET estado = 2, codigo_error = :detalle, payload = :payload "
                              "WHERE Id = :id AND estado = 0"),
                         {"id": id_carga, "detalle": detalle,
                          "payload": json.dumps(payload) if payload else None})


def _carga_json(fila):
    r = dict(fila)
    minutos = r.pop("minutos", None) or 0
    codigo_raw = r.pop("codigo_raw", None) or ""
    r["fecha"] = r["fecha"].replace(tzinfo=timezone.utc).astimezone(HORA_COLOMBIA) if r["fecha"] else None
    r["item"] = _texto(r.get("item"))
    r["marca"] = _texto(r.get("marca"))
    r["error"] = _texto(r.get("error")) or None
    r["sin_respuesta"] = r["estado"] == ENVIANDO and minutos >= MINUTOS_SIN_RESPUESTA
    r["estado_nombre"] = "Sin respuesta" if r["sin_respuesta"] else NOMBRES_ESTADO.get(r["estado"], f"Estado {r['estado']}")
    r["origen"] = "kos" if codigo_raw.endswith(" " + SUFIJO_APP) else "anterior"
    return r


def ultimas_cargas(limite=30):
    with engine.connect() as conn:
        filas = conn.execute(text("""
            SELECT TOP (:limite) c.Id id, c.fecha, c.documento op, c.cantidad, c.estado,
                   CAST(c.codigo_error AS nvarchar(1000)) error, CAST(c.codigo_raw AS nvarchar(50)) codigo_raw,
                   DATEDIFF(MINUTE, c.fecha, GETUTCDATE()) minutos, o.item, o.marca
            FROM cargas_pt c
                OUTER APPLY (SELECT TOP 1 CAST(x.item AS nvarchar(200)) item, CAST(x.marca AS nvarchar(200)) marca
                             FROM op_numeros x
                             WHERE x.docto = c.documento AND CAST(x.tipo_inv AS nvarchar(50)) = :tipo) o
            ORDER BY c.fecha DESC, c.Id DESC"""), {"limite": limite, "tipo": TIPO_INV_PT}).mappings().all()
    return [_carga_json(f) for f in filas]


# ---------------------------------------------------------------- endpoints (bajo /pt/api)

class NuevaCarga(BaseModel):
    codigo: str = Field(min_length=1, max_length=120, description="Código SIESA leído de la etiqueta")
    cajas: int = Field(ge=1, le=9999, description="Número de cajas")
    confirmar: bool = Field(False, description="Cargar aunque haya avisos (doble lectura o supera lo pendiente)")


class Reintento(BaseModel):
    confirmar: bool = Field(False, description="Reintentar aunque haya avisos")


def _op_del_codigo(codigo):
    try:
        op, por_caja = leer_codigo_siesa(codigo)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    datos = datos_op(op)
    if datos is None:
        raise HTTPException(status_code=404, detail=(
            f"La OP {op} no está en las OP sincronizadas con producto terminado ({TIPO_INV_PT}). "
            "Si es nueva, espere la próxima actualización de OPs."))
    return op, por_caja, datos


@router.get("/acceso")
def acceso(x_api_key: str | None = Header(default=None)):
    """Qué abre la clave de este navegador (si llegó aquí, ya sirve para producto terminado).

    panel: también abre el resto del panel (es la API_KEY general, o no hay API_KEY configurada).
    registrar: hay alguna clave configurada en Azure; sin ella no se pueden registrar cargues.
    """
    panel = not config.API_KEY or secrets.compare_digest((x_api_key or "").encode(), config.API_KEY.encode())
    return {"panel": bool(panel), "registrar": bool(config.API_KEY or config.PT_API_KEY)}


@router.get("/codigo")
def consultar_codigo(valor: str = Query(..., min_length=1, max_length=120, description="Código SIESA leído")):
    """Lo que se cargaría con este código: OP, ítem, unidades por caja, bodega y pendiente."""
    op, por_caja, datos = _op_del_codigo(valor)
    return resumen_op(op, por_caja, datos)


@router.post("/cargas", status_code=202)
def crear_carga(cuerpo: NuevaCarga, background_tasks: BackgroundTasks):
    """Registra el cargue y lo envía a SIESA en segundo plano. 409 con avisos si hay que confirmar."""
    op, por_caja, datos = _op_del_codigo(cuerpo.codigo)
    resumen = resumen_op(op, por_caja, datos)
    if not resumen["cod_barras"]:
        # Sin item ni referencia en el payload, SIESA identifica el producto solo por el código de barras
        raise HTTPException(status_code=422, detail=f"La OP {op} no tiene código de barras del ítem en SIESA.")
    cantidad = por_caja * cuerpo.cajas
    avisos = [a for a in [aviso_supera_pendiente(op, cantidad, resumen["pendiente"])] if a]
    id_carga, avisos = registrar_carga(op=op, cod_barras=resumen["cod_barras"], bodega=resumen["bodega"],
                                       lote=resumen["lote"], cantidad=cantidad, avisos=avisos,
                                       confirmar=cuerpo.confirmar)
    if id_carga is None:
        raise HTTPException(status_code=409, detail={"mensaje": "Revise antes de cargar.", "avisos": avisos})
    background_tasks.add_task(enviar_carga, id_carga)
    logging.info("Cargue PT %s registrado: OP %s, %s cajas x %s = %s%s", id_carga, op, cuerpo.cajas, por_caja,
                 cantidad, " (confirmado con avisos)" if cuerpo.confirmar else "")
    return {**resumen, "id": id_carga, "cajas": cuerpo.cajas, "cantidad": cantidad}


@router.get("/cargas")
def listar_cargas(limite: int = Query(30, ge=1, le=200)):
    """Últimos cargues de producto terminado, de esta app y de la anterior."""
    return {"generado": datetime.now(HORA_COLOMBIA), "cargas": ultimas_cargas(limite)}


@router.post("/cargas/{id_carga}/reintentar", status_code=202)
def reintentar_carga(id_carga: int, background_tasks: BackgroundTasks, cuerpo: Reintento | None = None):
    """Vuelve a enviar un cargue con error (o uno que quedó sin respuesta). 409 con avisos si hay que confirmar."""
    confirmar = bool(cuerpo and cuerpo.confirmar)
    with engine.begin() as conn:
        fila = conn.execute(text("""
            SELECT Id, documento, cantidad, estado, fecha, DATEDIFF(MINUTE, fecha, GETUTCDATE()) minutos
            FROM cargas_pt WITH (UPDLOCK, ROWLOCK) WHERE Id = :id"""), {"id": id_carga}).mappings().first()
        if fila is None:
            raise HTTPException(status_code=404, detail="Cargue no encontrado")
        if fila["estado"] == CARGADO:
            raise HTTPException(status_code=409, detail="Este cargue ya quedó en SIESA.")
        sin_respuesta = fila["estado"] == ENVIANDO
        if sin_respuesta and fila["minutos"] < MINUTOS_SIN_RESPUESTA:
            raise HTTPException(status_code=409, detail="Este cargue se está enviando. Espere el resultado.")
        if fila["estado"] not in (ENVIANDO, ERROR):
            raise HTTPException(status_code=409, detail=f"Estado {fila['estado']}: no se puede reintentar.")

        avisos = []
        if not confirmar:
            if sin_respuesta:
                avisos.append({"tipo": "sin_respuesta",
                               "mensaje": "No se sabe si esta entrega quedó en SIESA: la app se reinició mientras "
                                          "se enviaba. Verifique en SIESA antes de reintentar."})
            posterior = conn.execute(text("""
                SELECT TOP 1 DATEDIFF(MINUTE, :fecha, fecha) minutos FROM cargas_pt
                WHERE documento = :op AND cantidad = :cantidad AND estado IN (0, 1) AND Id <> :id AND fecha >= :fecha
                ORDER BY fecha"""), {"fecha": fila["fecha"], "op": fila["documento"], "cantidad": fila["cantidad"],
                                     "id": id_carga}).first()
            if posterior is not None:
                cuando = f" ({posterior.minutos} min después)" if posterior.minutos >= 1 else ""
                avisos.append({"tipo": "ya_cargado",
                               "mensaje": f"Después de este cargue ya se cargaron {_miles(fila['cantidad'] or 0)} "
                                          f"unidades de la OP {fila['documento']}{cuando}. "
                                          "Si se reintenta, quedarían cargadas dos veces."})
            if avisos:
                raise HTTPException(status_code=409, detail={"mensaje": "Revise antes de reintentar.", "avisos": avisos})

        conn.execute(text("UPDATE cargas_pt SET estado = 0, codigo_error = NULL, fecha = GETUTCDATE() "
                          "WHERE Id = :id AND estado = :estado"), {"id": id_carga, "estado": fila["estado"]})
    background_tasks.add_task(enviar_carga, id_carga)
    logging.info("Cargue PT %s: reintento%s", id_carga, " (confirmado con avisos)" if confirmar else "")
    return {"id": id_carga, "estado": ENVIANDO}
