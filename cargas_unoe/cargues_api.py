"""Envía a SIESA (entregas EPP) los registros pendientes de registro_produccion (endpoint /cargar-siesa).

Estados de registro_produccion.registro_siesa:
    0 = pendiente, 1 = enviado, 3 = rechazado por SIESA o sin respuesta,
    4 = rechazado al ajustar el componente (ver cambio_cant_op).
"""
import logging
import os
import sys
from datetime import datetime

# Permite ejecutar este archivo directamente (python cargas_unoe/cargues_api.py)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pandas as pd
import requests
from sqlalchemy import text

import config
from connekta import HEADERS, cantidad_siesa
from db import bloqueo, engine
from cambio_lotes_impre import cambiar_lotes, crear_lote, lote_bodega
from cambio_cant_op import ERROR_CANTIDAD_COMPONENTE, cambiar_componente
from eliminar_comp import componente, tpk

PENDIENTE, ENVIADO, CON_ERROR = 0, 1, 3


def _leer_pendientes():
    with engine.connect() as conn:
        df = pd.read_sql(text("""
            SELECT
                rp.Id id,
                rp.numero_op Docto,
                rp.fecha Fecha,
                rp.produccion Cantidad,
                m.nombre Maquina,
                pp.nombre_operario operario,
                cc.centro 'Centro de Trabajo',
                cc.tipo_inv tipo_inv,
                cc.und und,
                rp.lote,
                rp.kg_lote
            FROM registro_produccion rp
                LEFT JOIN maquinas m ON rp.maquina = m.Id
                LEFT JOIN personal_planta pp ON rp.operario = pp.Id
                LEFT JOIN centro_costos cc ON m.centro_costos_id = cc.Id
            WHERE registro_siesa = 0
                  AND rp.fecha >= DATEADD(MONTH, -2, CAST(GETDATE() AS DATE));
        """), conn)
        df["lote"] = df["lote"].astype(str).str.strip()

        df_op = pd.read_sql(text("SELECT * FROM op_numeros"), conn)
        df_op["und_medida"] = df_op["und_medida"].astype(str).str.strip()
    return df, df_op


def _marcar(id_registro, estado, detalle=None):
    """Guarda el resultado de un registro apenas SIESA responde (una transacción por registro).

    Así, si el proceso falla más adelante, lo ya enviado queda marcado y no se reenvía duplicado.
    """
    with engine.begin() as conn:
        if detalle is None:
            conn.execute(text("UPDATE registro_produccion SET registro_siesa = :estado WHERE id = :id"),
                         {"estado": estado, "id": id_registro})
        else:
            conn.execute(text("UPDATE registro_produccion SET registro_siesa = :estado, resultado_siesa = :detalle "
                              "WHERE id = :id"),
                         {"estado": estado, "detalle": detalle, "id": id_registro})


def _anotar(id_registro, observacion):
    """Deja el motivo en resultado_siesa sin cambiar el estado: el registro sigue pendiente y se reintenta."""
    try:
        with engine.begin() as conn:
            conn.execute(text("UPDATE registro_produccion SET resultado_siesa = :obs "
                              "WHERE id = :id AND registro_siesa = 0"),
                         {"obs": observacion[:500], "id": id_registro})
    except Exception:
        logging.exception("No se pudo anotar la observación del registro %s", id_registro)


def _texto(valor):
    return "" if pd.isna(valor) else str(valor).strip()


def bodega_entrega(rowid_bodega_op):
    """Código de la bodega donde se entrega la producción: la de la línea de la OP.

    Si la OP no trae bodega, la bodega no está en config.BODEGAS o ENTREGA_EN_BODEGA_OP=0, se usa planta (026).
    """
    if not config.ENTREGA_EN_BODEGA_OP:
        return config.BODEGA_PLANTA
    try:
        codigo = config.BODEGAS.get(int(rowid_bodega_op))
    except (TypeError, ValueError):
        codigo = None
    if codigo is None:
        logging.warning("Bodega de la OP desconocida (%s); se entrega en %s", rowid_bodega_op, config.BODEGA_PLANTA)
        return config.BODEGA_PLANTA
    return codigo


def _detalle_error(response):
    try:
        return str(response.json()["detalle"][0]["f_detalle"])
    except Exception:
        return f"HTTP {response.status_code}: {response.text[:200]}"


def enviar_datos_a_siesa():
    with bloqueo("cargar-siesa") as adquirido:
        if not adquirido:
            logging.warning("cargar-siesa ya se está ejecutando; se omite esta llamada.")
            return
        try:
            _enviar_pendientes()
        except Exception:
            logging.exception("Error general al enviar registros a SIESA.")


def _enviar_pendientes():
    df, df_op = _leer_pendientes()
    if df.empty:
        logging.info("No hay registros pendientes.")
        return

    logging.info("Registros pendientes para SIESA: %s", len(df))
    corregir_componentes = False

    for _, row in df.iterrows():
        # 1. Preparar el registro (y, si es rollo impreso en KG, cambiar el lote en la OP y trasladar el rollo)
        es_rollo = False
        try:
            filtro = (
                (df_op["docto"] == row["Docto"]) &
                (df_op["tipo_inv"] == row["tipo_inv"]) &
                (df_op["und_medida"] == row["und"])
            )
            if df_op.loc[filtro].empty:
                logging.info("Registro %s: Docto %s no está en op_numeros", row["id"], row["Docto"])
                _anotar(row["id"], f"Pendiente: la OP {row['Docto']} no está en op_numeros "
                                   f"para {row['tipo_inv']} / {row['und']}")
                continue

            op = df_op.loc[filtro].iloc[0]
            item, lote, ext1, ext2 = op["id_item"], op["lote"], op["ext1"], op["ext2"]
            cantidad_carga = row["Cantidad"]

            es_rollo = op["tipo_inv"] == "IN1410K.ex" and op["und_medida"] == "KG"
            if es_rollo:
                lote_rollo = row["lote"]
                cambiar_lotes(lote_rollo, ext1, ext2, op["cantidad"], row["Docto"], item)
                lote = lote_rollo  # Lote registrado en producción
                cantidad_carga = row["kg_lote"]  # Kilos a cargar
                item_compo = componente(row["Docto"], item)
                bodega_comp = lote_bodega(lote_rollo)
                tpk(cantidad_carga, lote_rollo, item_compo, bodega_comp, config.BODEGA_CONSUMO_ROLLOS)
                crear_lote(lote_rollo, item, ext1, ext2)

            fecha = row["Fecha"].strftime('%Y%m%d') if isinstance(row["Fecha"], datetime) else row["Fecha"]
            payload = {
                "Documentos": [
                    {
                        "f350_id_tipo_docto": "EPP",
                        "f350_consec_docto": 1,
                        "f350_fecha": str(fecha),
                        "f350_notas": f"{_texto(row['operario'])} {_texto(row['Maquina'])}".strip()
                    }
                ],
                "Movimientos": [
                    {
                        "f470_id_tipo_docto": "EPP",
                        "f470_consec_docto": 1,
                        "f470_nro_registro": 1,
                        "f850_consec_docto": int(row["Docto"]),
                        "f470_id_item": int(item),
                        "f470_referencia_item": "",
                        "f470_codigo_barras": "",
                        "f470_id_ext1_detalle": str(ext1),
                        "f470_id_ext2_detalle": str(ext2),
                        "f470_id_bodega": bodega_entrega(op["bodega"]),
                        "f470_id_lote": str(lote),
                        "f470_cant_base_entrega": cantidad_siesa(cantidad_carga)
                    }
                ]
            }
        except Exception as e:
            logging.warning("Registro %s (Docto %s): no se pudo preparar: %s", row["id"], row["Docto"], e,
                            exc_info=True)
            _anotar(row["id"], f"Pendiente, no se pudo preparar: {type(e).__name__}: {e}")
            continue

        # 2. Enviar la entrega a SIESA
        try:
            response = requests.post(config.API_CARGUES_SIESA, json=payload, headers=HEADERS,
                                     timeout=config.TIMEOUT_SIESA)
        except requests.RequestException as e:
            # No se sabe si SIESA alcanzó a registrarla: se marca con error para revisarla y no reenviarla a ciegas.
            logging.error("Registro %s: sin respuesta de SIESA: %s", row["id"], e)
            _marcar(row["id"], CON_ERROR,
                    f"Sin respuesta de SIESA ({type(e).__name__}). Verificar en SIESA antes de reenviar.")
            continue

        # 3. Guardar el resultado
        if response.status_code == 200:
            try:
                _marcar(row["id"], ENVIADO)
                logging.info("Registro %s enviado a SIESA (bodega %s).", row["id"],
                             payload["Movimientos"][0]["f470_id_bodega"])
            except Exception:
                logging.critical("ATENCIÓN: SIESA recibió el registro %s pero no se pudo marcar como enviado. "
                                 "Márquelo con registro_siesa = 1 para no duplicarlo.", row["id"], exc_info=True)
        else:
            if es_rollo:
                # Reversa del traslado: el rollo vuelve a la bodega de planta
                tpk(cantidad_carga, lote_rollo, item_compo, config.BODEGA_CONSUMO_ROLLOS, config.BODEGA_PLANTA)
            detalle = _detalle_error(response)
            _marcar(row["id"], CON_ERROR, detalle)
            logging.error("Registro %s rechazado por SIESA: %s", row["id"], detalle)
            if detalle == ERROR_CANTIDAD_COMPONENTE:
                corregir_componentes = True

    # 4. Ajustar componentes una sola vez, con todos los rechazos ya guardados
    if corregir_componentes:
        cambiar_componente()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    enviar_datos_a_siesa()
