"""Ajusta la cantidad requerida del componente (rollo) en la OP cuando SIESA rechaza la entrega por cantidad.

Se ejecuta desde cargues_api cuando SIESA responde "5-Argument 'Number' is not a valid value.".
Los registros corregidos vuelven a estado 0 para que el siguiente /cargar-siesa los reenvíe.
"""
import logging
import os
import sys

# Permite ejecutar este archivo directamente (python cargas_unoe/cambio_cant_op.py)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pandas as pd
import requests
from sqlalchemy import text

import config
import consulta_sql_bodega019
from connekta import HEADERS, cantidad_siesa
from db import engine
from eliminar_comp import componente
from cambio_lotes_impre import cant_componente_op

ERROR_CANTIDAD_COMPONENTE = "5-Argument 'Number' is not a valid value."


def _marcar(id_registro, estado, detalle=None):
    """Guarda el resultado de un registro apenas se conoce (una transacción por registro)."""
    with engine.begin() as conn:
        if detalle is None:
            conn.execute(text("UPDATE registro_produccion SET registro_siesa = :estado WHERE id = :id"),
                         {"estado": estado, "id": id_registro})
        else:
            conn.execute(text("UPDATE registro_produccion SET registro_siesa = :estado, resultado_siesa = :detalle "
                              "WHERE id = :id"),
                         {"estado": estado, "detalle": detalle, "id": id_registro})


def _leer_registros_con_error():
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
                rp.resultado_siesa
            FROM registro_produccion rp
                LEFT JOIN maquinas m ON rp.maquina = m.Id
                LEFT JOIN personal_planta pp ON rp.operario = pp.Id
                LEFT JOIN centro_costos cc ON m.centro_costos_id = cc.Id
            WHERE registro_siesa = 3
        """), conn)
        df["resultado_siesa"] = df["resultado_siesa"].astype(str).str.strip()

        df_op = pd.read_sql(text("SELECT * FROM op_numeros"), conn)
        df_op["und_medida"] = df_op["und_medida"].astype(str).str.strip()
        df_op["cant_pendiente"] = (df_op["cantidad"] - df_op["cant_consumida"]).where(
            df_op["cant_consumida"] < df_op["cantidad"], 0)
    return df, df_op


def cambiar_componente():
    # Inventario de rollos actualizado antes de calcular (si ya se está actualizando, se usa el actual)
    try:
        consulta_sql_bodega019.main()
    except Exception:
        logging.exception("No se pudo actualizar existencias_lote_019; se usa el inventario actual.")

    try:
        df, df_op = _leer_registros_con_error()
    except Exception:
        logging.exception("Error leyendo registros para ajustar componentes.")
        return

    df = df[df["resultado_siesa"] == ERROR_CANTIDAD_COMPONENTE]
    if df.empty:
        logging.info("No hay registros con error de cantidad de componente.")
        return

    for _, row in df.iterrows():
        try:
            filtro = (
                (df_op["docto"] == row["Docto"]) &
                (df_op["tipo_inv"] == row["tipo_inv"]) &
                (df_op["und_medida"] == row["und"])
            )
            filtro_rollos = (
                (df_op["docto"] == row["Docto"]) &
                (df_op["tipo_inv"] == row["tipo_inv"]) &
                (df_op["und_medida"] == "KG")
            )

            if df_op.loc[filtro_rollos].empty:
                logging.info("Docto %s: no tiene polyboard impreso en la OP", row["Docto"])
                continue
            if df_op.loc[filtro].empty:
                logging.info("Docto %s: no se encontró en op_numeros", row["Docto"])
                continue

            item = df_op.loc[filtro, "id_item"].values[0]
            ext1 = df_op.loc[filtro, "ext1"].values[0]
            ext2 = df_op.loc[filtro, "ext2"].values[0]
            cantidad_op = float(df_op.loc[filtro, "cantidad"].values[0])  # Cantidad original en la OP
            cantidad_reporte = float(row["Cantidad"])  # Cantidad reportada en el registro
            cant_componente_op_req = float(df_op.loc[filtro_rollos, "cantidad"].values[0])
            id_comp = componente(row["Docto"], item)  # Componente predeterminado
            cantidad_comp_op = float(cant_componente_op(ext1, ext2, id_comp))  # Inventario del componente
            cantidad_pendiente_comp = float(df_op.loc[filtro_rollos, "cant_pendiente"].values[0])
            kilos_requeridos = (cant_componente_op_req / cantidad_op) * cantidad_reporte

            logging.info("Docto %s: componente %s, inventario %s kg, OP %s, reporte %s, requeridos %s kg",
                         row["Docto"], id_comp, cantidad_comp_op, cantidad_op, cantidad_reporte, kilos_requeridos)

            if kilos_requeridos > cantidad_comp_op and cantidad_pendiente_comp < cantidad_comp_op:
                nueva_cant_comp = (cantidad_comp_op * cantidad_op) / cantidad_reporte
            else:
                nueva_cant_comp = cant_componente_op_req

            payload = {
                "Movimientos Versión": [
                    {
                        "F_ACTUALIZA_REG": "1",
                        "f850_id_tipo_docto_op": "OPK",
                        "f850_consec_docto_op": int(row["Docto"]),
                        "f860_id_item_op": int(item),
                        "f860_referencia_item_op": "",
                        "f860_codigo_barras_item_op": "",
                        "f851_id_ext1_detalle_item_op": str(ext1),
                        "f851_id_ext2_detalle_item_op": str(ext2),
                        "f860_numero_operacion": 0,
                        "f860_id_bodega": config.BODEGA_PLANTA,
                        "f860_id_item_comp": int(id_comp),
                        "f860_referencia_item_comp": "",
                        "f860_codigo_barras_item_comp": "",
                        "f851_id_ext1_detalle_item_comp": str(ext1),
                        "f851_id_ext2_detalle_item_comp": str(ext2),
                        "f860_cant_requerida_base": cantidad_siesa(nueva_cant_comp),
                        "f860_cant_requerida_2": "0",
                        "f860_notas": "Modificacion Cantidad"
                    }
                ]
            }
        except Exception as e:
            logging.warning("Docto %s: no se pudo calcular el ajuste: %s", row.get("Docto"), e)
            continue

        try:
            response = requests.post(config.API_CAMBIAR_LOTES, json=payload, headers=HEADERS,
                                     timeout=config.TIMEOUT_SIESA)
        except requests.RequestException as e:
            logging.error("Registro %s: sin respuesta de SIESA al ajustar el componente: %s", row["id"], e)
            continue

        if response.status_code == 200:
            _marcar(row["id"], 0)  # Vuelve a pendiente para reenviarlo
            logging.info("Registro %s: componente ajustado, queda pendiente para reenvío.", row["id"])
        else:
            try:
                detalle = response.json().get("detalle", [{}])[0].get("f_detalle") or None
            except Exception:
                detalle = None
            _marcar(row["id"], 4, detalle)
            logging.error("Registro %s: error ajustando componente: %s - %s", row["id"], response.status_code,
                          response.text)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cambiar_componente()
