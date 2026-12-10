"""Cambio del lote de rollo (componente) en la OP y creación de lotes en SIESA."""
import logging

import pandas as pd
import requests
from sqlalchemy import text

import config
from connekta import HEADERS, cantidad_siesa, fecha_siesa
from db import engine
from eliminar_comp import componente, eliminar_lote


def _existencias_019():
    """Inventario de rollos por lote (tabla existencias_lote_019)."""
    with engine.connect() as conn:
        df = pd.read_sql(text("SELECT id_item, lote, bodega, ext1, ext2, existencia FROM existencias_lote_019 ORDER BY Id"),
                         conn)
    df["lote"] = df["lote"].astype(str).str.strip()
    return df


def lote(id_lote):
    """Item del rollo con ese lote."""
    df = _existencias_019()
    return df.loc[df["lote"] == id_lote, "id_item"].values[0]


def lote_bodega(id_lote):
    """Código de la bodega donde está el rollo (por defecto 026 si la bodega no está en la tabla)."""
    df = _existencias_019()
    rowid = df.loc[df["lote"] == id_lote, "bodega"].values[0]
    return config.BODEGAS.get(int(rowid), config.BODEGA_PLANTA)


def cant_componente_op(ext1, ext2, item):
    """Kilos disponibles del componente (item + extensiones) en existencias_lote_019."""
    ext1 = str(ext1).strip()
    ext2 = str(ext2).strip()

    df = _existencias_019()
    df["ext1"] = df["ext1"].astype(str).str.strip()
    df["ext2"] = df["ext2"].astype(str).str.strip()

    filtro = (df["ext1"] == ext1) & (df["ext2"] == ext2) & (df["id_item"] == int(item))
    if df.loc[filtro].empty:
        logging.warning("No hay existencias para ext1=%s, ext2=%s, id_item=%s", ext1, ext2, item)

    return df.loc[filtro, "existencia"].sum()


def crear_lote(lote_com, item_padre, ext1, ext2, *, fecha):
    """Crea el lote del ítem padre con la fecha de producción.

    Con la fecha del servidor (UTC), después de las 19:00 el lote quedaba creado "mañana" y SIESA rechazaba
    la entrega: "La fecha de creación del lote es posterior a la fecha del movimiento".
    """
    payload = {
        "Versión": [
            {
                "f403_id": str(lote_com),
                "f403_id_item": int(item_padre),
                "f403_id_ext1_detalle": str(ext1),
                "f403_id_ext2_detalle": str(ext2),
                "f403_fecha_creacion": fecha_siesa(fecha),
                "f403_fecha_vcto": fecha_siesa(fecha)
            }
        ]
    }

    try:
        response = requests.post(config.CREAR_LOTES, json=payload, headers=HEADERS, timeout=config.TIMEOUT_SIESA)
        if response.status_code == 200:
            logging.info("Lote %s creado para el item padre %s", lote_com, item_padre)
        else:
            logging.error("Error creando lote %s: %s - %s", lote_com, response.status_code, response.text)
    except Exception as e:
        logging.error("Excepción creando lote %s: %s", lote_com, e)


def cambiar_lotes(lote_rollo, ext1, ext2, cant, docto, item_padre):
    """Pone el rollo registrado en producción como componente de la OP y elimina el predeterminado."""
    item = lote(lote_rollo)  # Item del lote registrado en producción
    item_compo_delete = componente(docto, item_padre)  # Componente predeterminado de la OP

    payload = {
        "Movimientos Versión": [
            {
                "F_ACTUALIZA_REG": "0",
                "f850_id_tipo_docto_op": "OPK",
                "f850_consec_docto_op": int(docto),
                "f860_id_item_op": int(item_padre),
                "f860_referencia_item_op": "",
                "f860_codigo_barras_item_op": "",
                "f851_id_ext1_detalle_item_op": str(ext1),
                "f851_id_ext2_detalle_item_op": str(ext2),
                "f860_numero_operacion": "0",
                "f860_id_bodega": config.BODEGA_CONSUMO_ROLLOS,
                "f860_id_item_comp": int(item),
                "f860_referencia_item_comp": "",
                "f860_codigo_barras_item_comp": "",
                "f851_id_ext1_detalle_item_comp": "",
                "f851_id_ext2_detalle_item_comp": "",
                "f860_cant_requerida_base": cantidad_siesa(cant),
                "f860_cant_requerida_2": "0",
                "f860_notas": ""
            }
        ]
    }

    try:
        response = requests.post(config.API_CAMBIAR_LOTES, json=payload, headers=HEADERS,
                                 timeout=config.TIMEOUT_SIESA)
        if response.status_code == 200:
            logging.info("OP %s: lote %s asignado como componente", docto, lote_rollo)
            eliminar_lote(item_padre, ext1, ext2, docto, item_compo_delete)
        else:
            logging.error("Error cambiando lote OP %s: %s - %s", docto, response.status_code, response.text)
    except Exception as e:
        logging.error("Excepción cambiando lote OP %s: %s", docto, e)
