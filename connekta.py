"""Cliente de SIESA Connekta: consultas (GET) y utilidades para los conectores de importación (POST)."""
import logging

import pandas as pd
import requests

import config

HEADERS = {"ConniKey": config.CONNI_KEY, "ConniToken": config.CONNI_TOKEN}


def validar_respuesta(response):
    """Devuelve `detalle` de una respuesta exitosa de Connekta o lanza un error con el mensaje de SIESA."""
    try:
        data = response.json()
    except ValueError:
        raise RuntimeError(f"Connekta respondió {response.status_code} sin JSON: {response.text[:300]}")
    if response.status_code != 200 or data.get("codigo") != 0:
        raise RuntimeError(f"Connekta respondió {response.status_code}: {data.get('detalle')}")
    return data["detalle"]


def consultar_paginado(base_url, tam_pagina=100):
    """Recorre todas las páginas de una consulta (la URL trae paginacion=numPag=1|tamPag=100)."""
    base, params = base_url.strip().split("?", 1)
    filas, pagina = [], 1
    while True:
        url = f"{base}?{params.replace('numPag=1', f'numPag={pagina}')}"
        detalle = validar_respuesta(requests.get(url, headers=HEADERS, timeout=60))
        datos = detalle.get("Datos") or []
        filas.extend(datos)

        total, actual = detalle.get("total_páginas"), detalle.get("página_actual")
        if not datos or len(datos) < tam_pagina or (total is not None and actual == total):
            break
        pagina += 1

    logging.info("Connekta: %s registros descargados", len(filas))
    return pd.DataFrame(filas)


def consultar_sin_paginacion(base_url):
    """Consulta sin paginación.

    Obligatorio cuando la consulta tiene varias sentencias: Connekta responde 400
    ("La paginación solo se permite en una consulta a la vez") si se envía paginacion=.
    """
    url = base_url.strip().split("&paginacion=")[0]
    detalle = validar_respuesta(requests.get(url, headers=HEADERS, timeout=180))
    filas = detalle["Datos"] if "Datos" in detalle else detalle["Table"]
    logging.info("Connekta: %s registros descargados", len(filas))
    return pd.DataFrame(filas)


def cantidad_siesa(valor):
    """Cantidad para SIESA sin truncar decimales: 1500.0 -> 1500, 12.75 -> 12.75."""
    numero = round(float(valor), 4)
    return int(numero) if numero.is_integer() else numero
