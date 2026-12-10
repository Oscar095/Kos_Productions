"""API de Kos Productions: sincroniza tablas desde SIESA Connekta, envía la producción a SIESA y sirve el panel."""
import logging
import os
import secrets
import sys
from datetime import date, datetime, timedelta, timezone
from typing import Literal

# Logs a la consola: así se ven en el Log Stream de Azure
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                    stream=sys.stdout)

from fastapi import APIRouter, BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import bindparam, text

# Agregar cargas_unoe al path para resolver imports relativos del script
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "cargas_unoe"))

import config
import consulta_sql_bodega019 as bodega019
import consultas_sql_excel as consultas
import problemas
import producto_terminado
from cargas_unoe.cargues_api import enviar_datos_a_siesa
from db import en_curso, engine
from registros import (CON_ERROR, ENVIADO, NOMBRES_ESTADO, PENDIENTE, REQUIERE_REVISION,
                       registrar_historial)

HORA_COLOMBIA = timezone(timedelta(hours=-5))
PROCESOS = ("cargar-siesa", "actualizar-consultas", "actualizar-bodega019")
VENTANA_PROBLEMAS_DIAS = 60  # Igual que cargar-siesa: solo reintenta registros de los últimos 2 meses
CARPETA_PANEL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "panel")


def verificar_api_key(x_api_key: str | None = Header(default=None)):
    """Si API_KEY está configurada, exige la cabecera X-API-Key con ese valor."""
    if config.API_KEY and not secrets.compare_digest((x_api_key or "").encode(), config.API_KEY.encode()):
        raise HTTPException(status_code=401, detail="Falta la cabecera X-API-Key o no es válida")


def verificar_clave_pt(request: Request, x_api_key: str | None = Header(default=None)):
    """Producto terminado acepta API_KEY o PT_API_KEY (la de las estaciones, que no abre el resto de la API).

    Sin ninguna de las dos configurada solo se puede consultar: registrar cargues crea documentos en SIESA,
    así que exige que la API esté protegida (como las acciones manuales del panel).
    """
    claves = [c for c in (config.API_KEY, config.PT_API_KEY) if c]
    if not claves:
        if request.method != "GET":
            raise HTTPException(status_code=403, detail="Para registrar cargues desde esta pantalla hay que "
                                                        "configurar PT_API_KEY en Azure.")
        return
    recibida = (x_api_key or "").encode()
    if not any(secrets.compare_digest(recibida, c.encode()) for c in claves):
        raise HTTPException(status_code=401, detail="Falta la cabecera X-API-Key o no es válida")


if not config.API_KEY:
    logging.warning("API_KEY no está configurada: los endpoints no exigen autenticación.")

app = FastAPI(title="Kos Productions API")
api = APIRouter(dependencies=[Depends(verificar_api_key)])


# ---------------------------------------------------------------- utilidades

def _hoy_colombia():
    return datetime.now(HORA_COLOMBIA).date()


def _utc_a_colombia(valor):
    """Fechas guardadas en UTC (created_at de tablas sincronizadas, historial)."""
    return valor.replace(tzinfo=timezone.utc).astimezone(HORA_COLOMBIA) if valor else None


def _local_colombia(valor):
    """Fechas que AppSheet ya guarda en hora de Colombia (registro_produccion.fecha)."""
    return valor.replace(tzinfo=HORA_COLOMBIA) if valor else None


def _hay_historial(conn):
    return conn.execute(text("SELECT OBJECT_ID('dbo.registro_siesa_log', 'U')")).scalar() is not None


def _tablas(conn):
    tablas = {}
    for tabla in ("op_numeros", "existencias", "existencias_lote_019"):
        filas, ultima = conn.execute(text(f"SELECT COUNT(*), MAX(created_at) FROM {tabla}")).one()
        tablas[tabla] = {"filas": filas, "ultima_carga": _utc_a_colombia(ultima)}  # created_at = GETDATE() (UTC)
    return tablas


def _select_registros(columnas_extra="", cruce_extra=""):
    return f"""
    SELECT rp.Id id, rp.fecha, rp.numero_op docto, rp.produccion cantidad, rp.kg_lote,
           CAST(rp.lote AS nvarchar(100)) lote, CAST(m.nombre AS nvarchar(200)) maquina,
           CAST(pp.nombre_operario AS nvarchar(200)) operario,
           CAST(cc.tipo_inv AS nvarchar(50)) tipo_inv, CAST(cc.und AS nvarchar(20)) und,
           rp.registro_siesa estado, CAST(rp.resultado_siesa AS nvarchar(1000)) resultado{columnas_extra}
    FROM registro_produccion rp
        LEFT JOIN maquinas m ON rp.maquina = m.Id
        LEFT JOIN personal_planta pp ON rp.operario = pp.Id
        LEFT JOIN centro_costos cc ON m.centro_costos_id = cc.Id{cruce_extra}
    """


# Registros que no salieron: rechazados (3), en revisión (4) o pendientes con un motivo anotado (0)
_ES_PROBLEMA = ("(rp.registro_siesa IN (3, 4) OR "
                "(rp.registro_siesa = 0 AND ISNULL(DATALENGTH(rp.resultado_siesa), 0) > 0))")

_CRUCE_CENTRO = """
        LEFT JOIN maquinas m ON rp.maquina = m.Id
        LEFT JOIN centro_costos cc ON m.centro_costos_id = cc.Id"""

# Formación (IN1430K.ex) no sale por cargar-siesa: AppSheet crea esos registros ya en 1 y su producto terminado
# entra con la pistola como EPT (cargas_pt). No cuentan como enviados.
_SALE_POR_EPP = f"ISNULL(CAST(cc.tipo_inv AS nvarchar(30)), '') <> '{producto_terminado.TIPO_INV_PT}'"
_MARCA_MANUAL = "Marcado como enviado manualmente"


def _registro_json(fila):
    r = dict(fila)
    r["fecha"] = _local_colombia(r["fecha"])
    r["estado_nombre"] = NOMBRES_ESTADO.get(r["estado"], f"Estado {r['estado']}")
    # Un pendiente sin motivo solo está en cola: no es un problema
    es_problema = r["estado"] in (CON_ERROR, REQUIERE_REVISION) or (r["estado"] == PENDIENTE and r["resultado"])
    if es_problema:
        r.update(problemas.clasificar(r["resultado"]))
    return r


# ---------------------------------------------------------------- procesos (los llama n8n y el panel)

@api.post("/cargar-siesa", status_code=202)
def cargar_siesa(background_tasks: BackgroundTasks):
    """Envía registros de producción pendientes a SIESA."""
    background_tasks.add_task(enviar_datos_a_siesa)
    return {"status": "accepted", "message": "Proceso iniciado en background"}


@api.post("/actualizar-consultas", status_code=202)
def actualizar_consultas(background_tasks: BackgroundTasks):
    """Sincroniza op_numeros y existencias desde la API SIESA Connekta."""
    background_tasks.add_task(consultas.main)
    return {"status": "accepted", "message": "Proceso iniciado en background"}


@api.post("/actualizar-bodega019", status_code=202)
def actualizar_bodega019(background_tasks: BackgroundTasks):
    """Sincroniza existencias_lote_019 (bodega 019) desde la API SIESA Connekta."""
    background_tasks.add_task(bodega019.main)
    return {"status": "accepted", "message": "Proceso iniciado en background"}


@api.get("/procesos")
def procesos():
    """Procesos en curso y última carga de cada tabla (consulta liviana para el panel)."""
    with engine.connect() as conn:
        tablas = _tablas(conn)
    return {"procesos_en_curso": {p: en_curso(p) for p in PROCESOS}, "tablas": tablas}


# ---------------------------------------------------------------- consultas

@api.get("/estado")
def estado():
    """Última carga de cada tabla, procesos en curso y resumen de envíos a SIESA (últimos 2 meses)."""
    with engine.connect() as conn:
        tablas = _tablas(conn)
        por_estado = conn.execute(text("""
            SELECT registro_siesa, COUNT(*) FROM registro_produccion
            WHERE fecha >= DATEADD(MONTH, -2, CAST(GETDATE() AS DATE))
            GROUP BY registro_siesa""")).all()

        errores = conn.execute(text("""
            SELECT TOP 5 CAST(resultado_siesa AS nvarchar(500)) resultado, COUNT(*) registros
            FROM registro_produccion
            WHERE fecha >= DATEADD(MONTH, -2, CAST(GETDATE() AS DATE)) AND registro_siesa IN (3, 4)
            GROUP BY CAST(resultado_siesa AS nvarchar(500))
            ORDER BY registros DESC""")).all()

    nombres = {0: "pendientes", 1: "enviados", 3: "con_error", 4: "requieren_revision"}
    return {
        "tablas": tablas,
        "procesos_en_curso": {p: en_curso(p) for p in PROCESOS},
        "registro_produccion_ultimos_2_meses": {nombres.get(e, f"estado_{e}"): n for e, n in por_estado},
        "errores_siesa_mas_frecuentes": [{"resultado": r, "registros": n} for r, n in errores],
    }


@api.get("/resumen")
def resumen(dias: int = Query(14, ge=7, le=90, description="Días del gráfico diario")):
    """Datos del tablero: indicadores, registros por día y problemas abiertos por tipo."""
    hoy = _hoy_colombia()
    desde_grafico = hoy - timedelta(days=dias - 1)
    desde_problemas = hoy - timedelta(days=VENTANA_PROBLEMAS_DIAS)
    with engine.connect() as conn:
        tablas = _tablas(conn)
        c = conn.execute(text(f"""
            SELECT
                SUM(CASE WHEN rp.fecha >= :hoy AND rp.registro_siesa = 1 THEN 1 ELSE 0 END) enviados_hoy,
                SUM(CASE WHEN rp.fecha >= :hoy THEN 1 ELSE 0 END) registrados_hoy,
                SUM(CASE WHEN rp.registro_siesa = 0 AND ISNULL(DATALENGTH(rp.resultado_siesa), 0) = 0
                         THEN 1 ELSE 0 END) en_cola,
                SUM(CASE WHEN rp.registro_siesa = 0 AND ISNULL(DATALENGTH(rp.resultado_siesa), 0) > 0
                         THEN 1 ELSE 0 END) retenidos,
                SUM(CASE WHEN rp.registro_siesa = 3 THEN 1 ELSE 0 END) con_error,
                SUM(CASE WHEN rp.registro_siesa = 4 THEN 1 ELSE 0 END) requieren_revision
            FROM registro_produccion rp{_CRUCE_CENTRO}
            WHERE rp.fecha >= :desde AND {_SALE_POR_EPP}"""), {"hoy": hoy, "desde": desde_problemas}).mappings().one()

        dias_filas = conn.execute(text(f"""
            SELECT CAST(rp.fecha AS date) dia,
                   SUM(CASE WHEN rp.registro_siesa = 1 THEN 1 ELSE 0 END) enviados,
                   SUM(CASE WHEN rp.registro_siesa IN (3, 4) THEN 1 ELSE 0 END) con_problema,
                   SUM(CASE WHEN rp.registro_siesa = 0 THEN 1 ELSE 0 END) pendientes
            FROM registro_produccion rp{_CRUCE_CENTRO}
            WHERE rp.fecha >= :desde AND {_SALE_POR_EPP}
            GROUP BY CAST(rp.fecha AS date)"""), {"desde": desde_grafico}).mappings().all()

        motivos = conn.execute(text(f"""
            SELECT rp.registro_siesa estado, CAST(rp.resultado_siesa AS nvarchar(1000)) resultado, COUNT(*) n
            FROM registro_produccion rp
            WHERE rp.fecha >= :desde AND {_ES_PROBLEMA}
            GROUP BY rp.registro_siesa, CAST(rp.resultado_siesa AS nvarchar(1000))"""),
                               {"desde": desde_problemas}).all()

    por_dia = {f["dia"]: f for f in dias_filas}
    serie = []
    for i in range(dias):
        d = desde_grafico + timedelta(days=i)
        f = por_dia.get(d, {})
        serie.append({"dia": d, "enviados": f.get("enviados", 0), "con_problema": f.get("con_problema", 0),
                      "pendientes": f.get("pendientes", 0)})

    por_tipo = {}
    for estado_registro, resultado, n in motivos:
        tipo = problemas.clasificar(resultado)
        t = por_tipo.setdefault(tipo["tipo"], {**tipo, "registros": 0, "se_reintenta_solo": 0})
        t["registros"] += n
        if estado_registro == PENDIENTE:
            t["se_reintenta_solo"] += n

    return {
        "generado": datetime.now(HORA_COLOMBIA),
        "ventana_problemas_dias": VENTANA_PROBLEMAS_DIAS,
        "tablas": tablas,
        "procesos_en_curso": {p: en_curso(p) for p in PROCESOS},
        "indicadores": {k: v or 0 for k, v in c.items()},
        "por_dia": serie,
        "problemas_por_tipo": sorted(por_tipo.values(), key=lambda t: t["registros"], reverse=True),
    }


@api.get("/problemas")
def listar_problemas(dias: int = Query(VENTANA_PROBLEMAS_DIAS, ge=1, le=365, description="Días hacia atrás")):
    """Registros que no han salido a SIESA, con el tipo de problema y qué hacer."""
    desde = _hoy_colombia() - timedelta(days=dias)
    with engine.connect() as conn:
        filas = conn.execute(text(f"""{_select_registros()}
            WHERE rp.fecha >= :desde AND {_ES_PROBLEMA}
            ORDER BY rp.fecha DESC"""), {"desde": desde}).mappings().all()
    registros = [_registro_json(f) for f in filas]
    return {"total": len(registros), "registros": registros, "tipos": problemas.tipos()}


def _medianoche_utc(dia):
    """00:00 de ese día en Colombia, expresado en UTC (como se guarda cargas_pt.fecha)."""
    return datetime(dia.year, dia.month, dia.day) + timedelta(hours=5)


@api.get("/cargues")
def listar_cargues(desde: date | None = Query(None, description="Fecha inicial (por defecto hace 7 días)"),
                   hasta: date | None = Query(None, description="Fecha final (por defecto hoy)")):
    """Cargues que salieron a SIESA.

    - EPP: registros de producción enviados por cargar-siesa (impresión y troquelado), por fecha de producción.
      Formación no va: su producto terminado entra con la pistola.
    - EPT: cargues de producto terminado con la pistola (cargas_pt), por fecha de cargue.
    """
    hasta = hasta or _hoy_colombia()
    desde = desde or hasta - timedelta(days=6)
    if desde > hasta:
        raise HTTPException(status_code=422, detail="'desde' no puede ser posterior a 'hasta'")
    if (hasta - desde).days > 92:
        raise HTTPException(status_code=422, detail="El rango máximo es de 93 días")

    with engine.connect() as conn:
        con_historial = _hay_historial(conn)
        columnas = ", o.producto"
        cruce = """
        OUTER APPLY (SELECT TOP 1 CAST(x.item AS nvarchar(200)) producto FROM op_numeros x
                     WHERE x.docto = rp.numero_op AND CAST(x.tipo_inv AS nvarchar(50)) = CAST(cc.tipo_inv AS nvarchar(50))
                           AND RTRIM(CAST(x.und_medida AS nvarchar(20))) = RTRIM(CAST(cc.und AS nvarchar(20)))) o"""
        if con_historial:  # Último envío exitoso de cada registro
            columnas += ", h.fecha fecha_envio, h.bodega"
            cruce += """
        OUTER APPLY (SELECT TOP 1 l.fecha, l.bodega FROM registro_siesa_log l
                     WHERE l.registro_id = rp.Id AND l.estado = 1 ORDER BY l.fecha DESC) h"""
        epp = conn.execute(text(f"""{_select_registros(columnas, cruce)}
            WHERE rp.registro_siesa = 1 AND rp.fecha >= :desde AND rp.fecha < :hasta AND {_SALE_POR_EPP}"""),
                           {"desde": desde, "hasta": hasta + timedelta(days=1)}).mappings().all()

        ept = conn.execute(text("""
            SELECT c.Id id, c.fecha, c.documento docto, c.cantidad, CAST(c.codigo_raw AS nvarchar(50)) codigo_raw,
                   o.item, o.marca
            FROM cargas_pt c
                OUTER APPLY (SELECT TOP 1 CAST(x.item AS nvarchar(200)) item, CAST(x.marca AS nvarchar(200)) marca
                             FROM op_numeros x
                             WHERE x.docto = c.documento AND CAST(x.tipo_inv AS nvarchar(50)) = :tipo) o
            WHERE c.estado = 1 AND c.fecha >= :desde AND c.fecha < :hasta"""),
                           {"desde": _medianoche_utc(desde), "hasta": _medianoche_utc(hasta + timedelta(days=1)),
                            "tipo": producto_terminado.TIPO_INV_PT}).mappings().all()

    registros = []
    for f in epp:
        r = _registro_json(f)
        r["documento"] = "EPP"
        r["fecha_envio"] = _utc_a_colombia(r.get("fecha_envio"))
        r["manual"] = (r.get("resultado") or "").startswith(_MARCA_MANUAL)
        registros.append(r)
    for f in ept:
        try:
            _, bodega, lote = producto_terminado.datos_codigo_raw(f["codigo_raw"])
        except ValueError:
            bodega = lote = None
        fecha = _utc_a_colombia(f["fecha"])
        producto = " · ".join(t for t in ((f["item"] or "").strip(), (f["marca"] or "").strip()) if t)
        registros.append({"documento": "EPT", "id": f["id"], "fecha": fecha, "docto": f["docto"],
                          "producto": producto or None, "maquina": None, "operario": None,
                          "tipo_inv": producto_terminado.TIPO_INV_PT, "und": "UND", "cantidad": f["cantidad"],
                          "kg_lote": None, "lote": lote or None, "bodega": bodega, "fecha_envio": fecha,
                          "manual": False})
    registros.sort(key=lambda r: r["fecha"] or datetime.min.replace(tzinfo=HORA_COLOMBIA), reverse=True)
    return {"desde": desde, "hasta": hasta, "total": len(registros), "por_documento": {"EPP": len(epp), "EPT": len(ept)},
            "con_historial": con_historial, "registros": registros}


@api.get("/registros/{id_registro}")
def detalle_registro(id_registro: int):
    """Un registro de producción con su historial de envíos y cambios de estado."""
    with engine.connect() as conn:
        fila = conn.execute(text(f"{_select_registros()} WHERE rp.Id = :id"), {"id": id_registro}).mappings().first()
        if fila is None:
            raise HTTPException(status_code=404, detail="Registro no encontrado")
        historial = []
        if _hay_historial(conn):
            historial = [dict(h) for h in conn.execute(text("""
                SELECT fecha, origen, estado, bodega, cantidad, detalle FROM registro_siesa_log
                WHERE registro_id = :id ORDER BY fecha DESC, Id DESC"""), {"id": id_registro}).mappings().all()]
    for h in historial:
        h["fecha"] = _utc_a_colombia(h["fecha"])
        h["estado_nombre"] = NOMBRES_ESTADO.get(h["estado"], f"Estado {h['estado']}")
    return {**_registro_json(fila), "historial": historial}


@api.get("/errores-siesa")
def errores_siesa(dias: int = Query(60, ge=1, le=365, description="Días hacia atrás a revisar")):
    """Registros de producción que SIESA rechazó (estado 3 o 4), para revisarlos o reprocesarlos."""
    with engine.connect() as conn:
        filas = conn.execute(text("""
            SELECT rp.Id id, rp.numero_op docto, rp.fecha, rp.produccion, rp.kg_lote,
                   CAST(rp.lote AS nvarchar(100)) lote, CAST(m.nombre AS nvarchar(200)) maquina,
                   CAST(pp.nombre_operario AS nvarchar(200)) operario, rp.registro_siesa,
                   CAST(rp.resultado_siesa AS nvarchar(1000)) resultado_siesa
            FROM registro_produccion rp
                LEFT JOIN maquinas m ON rp.maquina = m.Id
                LEFT JOIN personal_planta pp ON rp.operario = pp.Id
            WHERE rp.registro_siesa IN (3, 4)
                  AND rp.fecha >= DATEADD(DAY, :desde, CAST(GETDATE() AS DATE))
            ORDER BY rp.fecha DESC"""), {"desde": -dias}).mappings().all()
    return {"total": len(filas), "registros": [dict(f) for f in filas]}


# ---------------------------------------------------------------- acciones manuales

class AccionRegistros(BaseModel):
    accion: Literal["reintentar", "marcar_enviado"]
    ids: list[int] = Field(min_length=1, max_length=500)
    usuario: str | None = Field(None, max_length=40, description="Quién hace el cambio (queda en el historial)")
    enviar_ahora: bool = Field(False, description="Al reintentar, lanzar /cargar-siesa de inmediato")


# Desde qué estados se permite cada acción
_ESTADOS_ORIGEN = {
    "reintentar": (CON_ERROR, REQUIERE_REVISION),
    "marcar_enviado": (PENDIENTE, CON_ERROR, REQUIERE_REVISION),
}


@api.post("/registros/acciones")
def accion_registros(cuerpo: AccionRegistros, background_tasks: BackgroundTasks):
    """Reintentar (vuelve a pendiente) o marcar como enviado (si ya quedó en SIESA) varios registros."""
    if not config.API_KEY:
        # Cambiar registros a mano exige que la API esté protegida
        raise HTTPException(status_code=403, detail="Las acciones manuales requieren configurar API_KEY en Azure.")
    ids = sorted(set(cuerpo.ids))
    permitidos = _ESTADOS_ORIGEN[cuerpo.accion]
    usuario = (cuerpo.usuario or "").strip()
    origen = f"panel:{usuario}" if usuario else "panel"

    with engine.begin() as conn:
        elegibles = conn.execute(text("""
            SELECT Id, registro_siesa, CAST(resultado_siesa AS nvarchar(1000)) resultado
            FROM registro_produccion WITH (UPDLOCK)
            WHERE Id IN :ids AND registro_siesa IN :permitidos""").bindparams(
            bindparam("ids", expanding=True), bindparam("permitidos", expanding=True)),
            {"ids": ids, "permitidos": list(permitidos)}).all()
        ids_ok = [e.Id for e in elegibles]
        if ids_ok:
            if cuerpo.accion == "reintentar":
                conn.execute(text("UPDATE registro_produccion SET registro_siesa = 0, resultado_siesa = NULL "
                                  "WHERE Id IN :ids").bindparams(bindparam("ids", expanding=True)), {"ids": ids_ok})
            else:
                nota = f"Marcado como enviado manualmente desde el panel{f' por {usuario}' if usuario else ''}."
                conn.execute(text("UPDATE registro_produccion SET registro_siesa = 1, resultado_siesa = :nota "
                                  "WHERE Id IN :ids").bindparams(bindparam("ids", expanding=True)),
                             {"ids": ids_ok, "nota": nota})

    for e in elegibles:
        anterior = f" Motivo anterior: {e.resultado}" if e.resultado else ""
        if cuerpo.accion == "reintentar":
            registrar_historial(e.Id, PENDIENTE, origen, f"Reintento manual.{anterior}")
        else:
            registrar_historial(e.Id, ENVIADO, origen, f"Marcado como enviado manualmente.{anterior}")

    if cuerpo.accion == "reintentar" and cuerpo.enviar_ahora and ids_ok:
        background_tasks.add_task(enviar_datos_a_siesa)

    logging.info("Panel (%s): %s %s registros %s", origen, cuerpo.accion, len(ids_ok), ids_ok)
    return {"accion": cuerpo.accion, "actualizados": ids_ok, "omitidos": [i for i in ids if i not in set(ids_ok)],
            "envio_iniciado": cuerpo.accion == "reintentar" and cuerpo.enviar_ahora and bool(ids_ok)}


app.include_router(api)
# Cargue de producto terminado con pistola (pestaña "Producto terminado" del panel)
app.include_router(producto_terminado.router, prefix="/pt/api", dependencies=[Depends(verificar_clave_pt)])


# ---------------------------------------------------------------- panel web (público; los datos exigen la API key)

class _ArchivosPanel(StaticFiles):
    """Archivos del panel con revalidación en cada carga: tras un despliegue nadie se queda con la versión vieja."""

    async def get_response(self, path, scope):
        respuesta = await super().get_response(path, scope)
        respuesta.headers["Cache-Control"] = "no-cache"
        return respuesta


@app.get("/", include_in_schema=False)
def inicio():
    return RedirectResponse("/panel/")


@app.get("/pt", include_in_schema=False)
@app.get("/pt/", include_in_schema=False)
def inicio_pt():
    """El cargue de producto terminado es una pestaña del panel."""
    return RedirectResponse("/panel/#pt")


app.mount("/panel", _ArchivosPanel(directory=CARPETA_PANEL, html=True), name="panel")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
