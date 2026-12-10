"""Traslados TPK de rollos y manejo de componentes de la OP en SIESA."""
import logging

import pandas as pd
import requests

import config
from connekta import HEADERS, detalle_error, fecha_siesa, validar_respuesta


def tpk(cant, lote, item_comp, bodega_comp, bodega_ent, *, fecha):
    """Traslada `cant` kilos del lote desde `bodega_comp` hacia `bodega_ent` (documento TPK).

    `fecha` debe ser la misma de la entrega (fecha de producción): SIESA valida las existencias de la 029
    "a la fecha" del EPP, así que un traslado con fecha posterior no le sirve. Devuelve (ok, detalle_error).
    """
    payload = {
        "Inicial": [
            {
                "F_CIA": "1"
            }
        ],
        "Documentos": [
            {
                "F_CIA": "1",
                "F_CONSEC_AUTO_REG": "1",
                "f350_id_co": "001",
                "f350_id_tipo_docto": "TPK",
                "f350_consec_docto": "1",
                "f350_fecha": fecha_siesa(fecha),
                "f350_id_tercero": "",
                "f350_id_clase_docto": "67",
                "f350_ind_estado": "1",
                "f350_ind_impresion": "0",
                "f350_notas": "",
                "f450_id_concepto": "607",
                "f450_id_bodega_salida": str(bodega_comp),
                "f450_id_bodega_entrada": str(bodega_ent),
                "f450_docto_alterno": "",
                "f350_id_co_base": "001",
                "f350_id_tipo_docto_base": "",
                "f350_consec_docto_base": "",
                "f462_id_vehiculo": "",
                "f462_id_tercero_transp": "",
                "f462_id_sucursal_transp": "",
                "f462_id_tercero_conductor": "",
                "f462_nombre_conductor": "",
                "f462_identif_conductor": "",
                "f462_numero_guia": "",
                "f462_cajas": "",
                "f462_peso": "",
                "f462_volumen": "",
                "f462_valor_seguros": "",
                "f462_notas": ""
            }
        ],
        "Movimientos": [
            {
                "F_CIA": "1",
                "f470_id_co": "001",
                "f470_id_tipo_docto": "TPK",
                "f470_consec_docto": "1",
                "f470_nro_registro": "1",
                "f470_id_bodega": str(bodega_comp),
                "f470_id_ubicacion_aux": "",
                "f470_id_lote": str(lote),
                "f470_id_concepto": "607",
                "f470_id_motivo": "04",
                "f470_id_co_movto": "001",
                "f470_id_ccosto_movto": "",
                "f470_id_proyecto": "",
                "f470_id_unidad_medida": "KG",
                "f470_cant_base": float(cant),
                "f470_cant_2": "",
                "f470_costo_prom_uni": "0",
                "f470_notas": "",
                "f470_desc_varible": "",
                "F_DESC_ITEM": "",
                "F_ID_UM_INVENTARIO": "",
                "f470_id_ubicacion_aux_ent": "",
                "f470_id_lote_ent": str(lote),
                "f470_id_item": int(item_comp),
                "f470_referencia_item": "",
                "f470_codigo_barras": "",
                "f470_id_ext1_detalle": "",
                "f470_id_ext2_detalle": "",
                "f470_id_un_movto": "01"
            }
        ],
        "Final": [
            {
                "F_CIA": "1"
            }
        ]
    }

    try:
        response = requests.post(config.API_TPK, json=payload, headers=HEADERS, timeout=config.TIMEOUT_SIESA)
    except Exception as e:
        logging.error("Excepción en TPK lote %s: %s", lote, e)
        return False, f"sin respuesta de SIESA ({type(e).__name__})"
    if response.status_code == 200:
        logging.info("TPK lote %s: %s kg de %s a %s (fecha %s)", lote, cant, bodega_comp, bodega_ent,
                     payload["Documentos"][0]["f350_fecha"])
        return True, None
    logging.error("Error TPK lote %s: %s - %s", lote, response.status_code, response.text)
    return False, detalle_error(response)


def componente(docto, item):
    """Item componente predeterminado del item padre en la OP."""
    base, params = config.API_COMPONENTES_OP.split("?", 1)
    url = f"{base}?{params.replace('{docto}', str(docto))}"

    detalle = validar_respuesta(requests.get(url, headers=HEADERS, timeout=30))
    df = pd.DataFrame(detalle["Datos"])

    return df.loc[item == df["item_padre"], "item_comp"].values[0]


def eliminar_lote(item_padre, ext1, ext2, docto, item_componente):
    """Elimina de la OP el componente predeterminado (F_ACTUALIZA_REG = 3)."""
    payload = {
        "Movimientos Versión": [
            {
                "F_ACTUALIZA_REG": "3",
                "f850_id_tipo_docto_op": "OPK",
                "f850_consec_docto_op": int(docto),
                "f860_id_item_op": int(item_padre),
                "f860_referencia_item_op": "",
                "f860_codigo_barras_item_op": "",
                "f851_id_ext1_detalle_item_op": str(ext1),
                "f851_id_ext2_detalle_item_op": str(ext2),
                "f860_numero_operacion": "0",
                "f860_id_bodega": config.BODEGA_PLANTA,
                "f860_id_item_comp": int(item_componente),
                "f860_referencia_item_comp": "",
                "f860_codigo_barras_item_comp": "",
                "f851_id_ext1_detalle_item_comp": "",
                "f851_id_ext2_detalle_item_comp": "",
                "f860_cant_requerida_base": "0",
                "f860_cant_requerida_2": "0",
                "f860_notas": ""
            }
        ]
    }

    try:
        response = requests.post(config.API_CAMBIAR_LOTES, json=payload, headers=HEADERS,
                                 timeout=config.TIMEOUT_SIESA)
        if response.status_code == 200:
            logging.info("OP %s: componente anterior %s eliminado", docto, item_componente)
        else:
            logging.error("Error eliminando componente OP %s: %s - %s", docto, response.status_code, response.text)
    except Exception as e:
        logging.error("Excepción eliminando componente OP %s: %s", docto, e)
