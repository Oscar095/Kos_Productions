"""Estados de registro_produccion.registro_siesa y su historial (tabla registro_siesa_log).

Estados:
    0 = pendiente (se envía en el próximo /cargar-siesa; si tiene resultado_siesa, es el motivo por el que no salió)
    1 = enviado a SIESA
    3 = rechazado por SIESA o sin respuesta (no se reintenta solo)
    4 = requiere revisión: la corrección automática no aplica o falló (no se reintenta solo)
"""
import logging
import math

from sqlalchemy import text

from db import engine

PENDIENTE, ENVIADO, CON_ERROR, REQUIERE_REVISION = 0, 1, 3, 4
NOMBRES_ESTADO = {
    PENDIENTE: "Pendiente",
    ENVIADO: "Enviado",
    CON_ERROR: "Con error",
    REQUIERE_REVISION: "Requiere revisión",
}

_LIMITE_DETALLE = 1000


def marcar(id_registro, estado, detalle=None, *, origen, bodega=None, cantidad=None, limpiar_detalle=False,
           nota_historial=None):
    """Cambia el estado de un registro en su propia transacción y lo deja en el historial.

    detalle se guarda en resultado_siesa; con limpiar_detalle=True se borra (p. ej. al enviarse bien).
    nota_historial reemplaza a detalle solo en el historial.
    """
    with engine.begin() as conn:
        if detalle is not None:
            conn.execute(text("UPDATE registro_produccion SET registro_siesa = :estado, resultado_siesa = :detalle "
                              "WHERE Id = :id"),
                         {"estado": estado, "detalle": detalle[:_LIMITE_DETALLE], "id": id_registro})
        elif limpiar_detalle:
            conn.execute(text("UPDATE registro_produccion SET registro_siesa = :estado, resultado_siesa = NULL "
                              "WHERE Id = :id"), {"estado": estado, "id": id_registro})
        else:
            conn.execute(text("UPDATE registro_produccion SET registro_siesa = :estado WHERE Id = :id"),
                         {"estado": estado, "id": id_registro})
    registrar_historial(id_registro, estado, origen, nota_historial or detalle, bodega=bodega, cantidad=cantidad)


def anotar(id_registro, observacion, *, origen):
    """Deja el motivo en resultado_siesa sin cambiar el estado: el registro sigue pendiente y se reintenta.

    Solo escribe (y deja historial) si el motivo cambió, para no repetirlo en cada ejecución.
    """
    observacion = observacion[:500]
    try:
        with engine.begin() as conn:
            cambiadas = conn.execute(text("""
                UPDATE registro_produccion SET resultado_siesa = :obs
                WHERE Id = :id AND registro_siesa = 0
                      AND (resultado_siesa IS NULL OR CAST(resultado_siesa AS nvarchar(1000)) <> :obs)"""),
                                     {"obs": observacion, "id": id_registro}).rowcount
    except Exception:
        logging.exception("No se pudo anotar la observación del registro %s", id_registro)
        return
    if cambiadas:
        registrar_historial(id_registro, PENDIENTE, origen, observacion)


def registrar_historial(id_registro, estado, origen, detalle=None, *, bodega=None, cantidad=None):
    """Agrega una fila a registro_siesa_log. Nunca falla: el historial no debe frenar los envíos."""
    try:
        cantidad = None if cantidad is None or math.isnan(float(cantidad)) else float(cantidad)
        with engine.begin() as conn:
            conn.execute(text("""
                INSERT INTO registro_siesa_log (registro_id, origen, estado, bodega, cantidad, detalle)
                VALUES (:id, :origen, :estado, :bodega, :cantidad, :detalle)"""),
                         {"id": int(id_registro), "origen": origen[:60], "estado": estado,
                          "bodega": bodega, "cantidad": cantidad,
                          "detalle": None if detalle is None else str(detalle)[:_LIMITE_DETALLE]})
    except Exception as e:
        logging.warning("No se pudo guardar el historial del registro %s: %s", id_registro, e)


def contar_en_historial(id_registro, origen, estado):
    """Veces que un registro pasó por (origen, estado). Si no hay historial disponible, devuelve 0."""
    try:
        with engine.connect() as conn:
            return conn.execute(text("SELECT COUNT(*) FROM registro_siesa_log "
                                     "WHERE registro_id = :id AND origen = :origen AND estado = :estado"),
                                {"id": int(id_registro), "origen": origen, "estado": estado}).scalar() or 0
    except Exception as e:
        logging.warning("No se pudo leer el historial del registro %s: %s", id_registro, e)
        return 0
