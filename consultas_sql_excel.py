import requests
import pandas as pd
from sqlalchemy import create_engine, text, inspect
import urllib
from dotenv import load_dotenv
import os
import pyodbc
import logging
from datetime import datetime

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

# Cargar variables del archivo .env
load_dotenv()

CONNI_KEY = os.getenv("CONNI_KEY")
CONNI_TOKEN = os.getenv("CONNI_TOKEN")
API_OP_NUMEROS = os.getenv("API_OP_NUMEROS")
API_EXISTENCIAS = os.getenv("API_EXISTENCIAS")

params = urllib.parse.quote_plus(
    "DRIVER=ODBC Driver 17 for SQL Server;"
    "SERVER=myappskos.database.windows.net;"
    "DATABASE=kos_apps;"
    "UID=kos;"
    "PWD=Ol38569824*;"
    "TrustServerCertificate=yes;"
    "Encrypt=yes;"
)

engine_str = f"mssql+pyodbc:///?odbc_connect={params}"
engine = create_engine(engine_str)

headers = {
        "ConniKey": CONNI_KEY,
        "ConniToken": CONNI_TOKEN
    }

def fetch_data(base_url):
    """Recorre todas las páginas del API y devuelve un DataFrame completo."""
    all_data = []
    page = 1
    tamPage = 100

    while True:
        # paginated_url = base_url.split("numPag=")[0] + f"numPag={page}|tamPag=100"
        # resp = requests.get(paginated_url, headers=headers, timeout=30)
        # resp.raise_for_status()

        API_URL_BASE = base_url.split("?")[0]
        API_QUERY_PARAMS = base_url.split("?")[1]

        query_params = API_QUERY_PARAMS.replace("numPag=1", f"numPag={page}")
        url = f"{API_URL_BASE}?{query_params}"

        print(f"Consultando página {page}...")

        response = requests.get(url, headers=headers, timeout=30)

        data = response.json()

        # Extrae los datos
        page_data=data["detalle"]["Datos"]

        all_data.extend(page_data)

        total_paginas= data['detalle']['total_páginas']
        pagina= data['detalle']['página_actual']
        
        if not page_data:
            break  # Si no hay datos, termina el bucle
        
        if len(page_data) < tamPage:
            print(f"Última página ({page}) con {len(page_data)} registros.")
            break  # Ya no hay más páginas

        if pagina==total_paginas :
            break

        page += 1
        
    df=pd.DataFrame(all_data)    
    print(f"Total registros descargados: {len(df)}")
    return df


def fetch_data_sin_paginacion(base_url):
    """Consulta Connekta sin paginación.

    Obligatorio cuando la consulta tiene varias sentencias: Connekta responde 400
    ("La paginación solo se permite en una consulta a la vez") si se envía paginacion=.
    """
    url = base_url.strip().split("&paginacion=")[0]
    response = requests.get(url, headers=headers, timeout=180)
    data = response.json()

    if response.status_code != 200 or data.get("codigo") != 0:
        raise RuntimeError(f"Connekta respondió {response.status_code}: {data.get('detalle')}")

    detalle = data["detalle"]
    filas = detalle["Datos"] if "Datos" in detalle else detalle["Table"]

    df = pd.DataFrame(filas)
    print(f"Total registros descargados: {len(df)}")
    return df


def parse_siesa_date(series):
    """Convierte fechas de Connekta en formato ISO (2026-04-17T00:00:00) o dd/mm/aaaa (17/04/2026)."""
    iso = pd.to_datetime(series, format="%Y-%m-%dT%H:%M:%S", errors="coerce")
    dmy = pd.to_datetime(series, format="%d/%m/%Y", errors="coerce")
    return iso.fillna(dmy)


# Nombres de la consulta Connekta 'koscolombia_op_numeros' -> columnas de la tabla op_numeros.
# Las columnas que ya vienen con el nombre de la tabla se dejan igual.
MAPEO_OP_NUMEROS = {
    "OP_Numero": "docto",
    "Desc_item": "item",
    "Desc_normal_detalle_ext1": "marca",
    "Id_tipo_inv_serv": "tipo_inv",
    "Cant_ordenada": "cantidad",
    "Cant_completa": "cant_consumida",
    "Fecha_terminacion": "f851_fecha_terminacion",
    "Estado": "estados",
    "Id_extension1": "ext1",
    "Id_extension2": "ext2",
    "rowid_bodega": "bodega",
    "id_barras_principal": "cod_barras",
}

ESTADOS_OP = {"Aprobado": 1, "Comprometido": 2, "Cumplido": 3}

# Sin estas columnas no se puede cargar la tabla ni enviar producción a SIESA (/cargar-siesa)
COLUMNAS_OBLIGATORIAS_OP = ["docto", "id_item", "item", "tipo_inv", "und_medida",
                            "ext1", "ext2", "lote", "bodega", "cantidad"]


def columnas_tabla(nombre):
    return [c["name"] for c in inspect(engine).get_columns(nombre)]


def preparar_op_numeros(df, cols_tabla):
    df = df.drop(columns=["LineaRegistro"], errors="ignore")

    # Renombrar nombres nuevos de Connekta (solo si la columna destino no viene ya en la consulta)
    df = df.rename(columns={k: v for k, v in MAPEO_OP_NUMEROS.items()
                            if k in df.columns and v not in df.columns})

    # Emparejar con la tabla sin importar mayúsculas (p. ej. 'Lote' -> 'lote')
    por_minuscula = {c.lower(): c for c in cols_tabla}
    df = df.rename(columns={c: por_minuscula[c.lower()] for c in df.columns
                            if c.lower() in por_minuscula and por_minuscula[c.lower()] not in df.columns})

    faltantes = [c for c in COLUMNAS_OBLIGATORIAS_OP if c not in df.columns]
    if faltantes:
        raise ValueError(
            f"La consulta Connekta de op_numeros no trae las columnas {faltantes}. "
            "No se modificó la tabla op_numeros."
        )

    # 'OPK-00018325' -> 18325
    if not pd.api.types.is_numeric_dtype(df["docto"]):
        df["docto"] = pd.to_numeric(df["docto"].astype(str).str.replace(r"\D", "", regex=True),
                                    errors="coerce").astype("Int64")

    # 'Aprobado' -> 1, 'Comprometido' -> 2, 'Cumplido' -> 3
    if "estados" in df.columns and not pd.api.types.is_numeric_dtype(df["estados"]):
        texto = df["estados"].astype(str).str.strip()
        desconocidos = sorted(set(texto[~texto.isin(ESTADOS_OP.keys())]))
        if desconocidos:
            logging.warning("Estados de OP sin código (quedan en NULL): %s", desconocidos)
        df["estados"] = texto.map(ESTADOS_OP).astype("Int64")

    if "f851_fecha_terminacion" in df.columns:
        df["f851_fecha_terminacion"] = parse_siesa_date(df["f851_fecha_terminacion"])

    # Solo columnas que existen en la tabla (Id y created_at los asigna SQL Server)
    return df[[c for c in df.columns if c in cols_tabla and c not in ("Id", "created_at")]]


def recargar_tabla(conn, nombre, df):
    """Borra y recarga la tabla dentro de la transacción de `conn`.
    Si algo falla, la transacción se revierte y la tabla conserva los datos anteriores."""
    conn.execute(text(f"DELETE FROM {nombre}"))
    conn.execute(text(f"DBCC CHECKIDENT ('{nombre}', RESEED, 0)"))
    df.to_sql(nombre, con=conn, if_exists="append", index=False, chunksize=500)


def actualizar_op_numeros():
    df_op = fetch_data_sin_paginacion(API_OP_NUMEROS)
    df_op = preparar_op_numeros(df_op, columnas_tabla("op_numeros"))
    with engine.begin() as conn:
        recargar_tabla(conn, "op_numeros", df_op)
    logging.info("op_numeros recargada: %s filas", len(df_op))


def actualizar_existencias():
    df_existencias = fetch_data(API_EXISTENCIAS)
    df_existencias = df_existencias.drop(columns=["LineaRegistro"], errors="ignore")
    with engine.begin() as conn:
        recargar_tabla(conn, "existencias", df_existencias)
    logging.info("existencias recargada: %s filas", len(df_existencias))


def main():
    # Cada tabla se actualiza por separado: si una falla, la otra igual se carga.
    errores = []
    for nombre, actualizar in (("op_numeros", actualizar_op_numeros),
                               ("existencias", actualizar_existencias)):
        try:
            actualizar()
        except Exception as e:
            logging.error("Error actualizando %s: %s", nombre, e, exc_info=True)
            errores.append(f"{nombre}: {e}")

    if errores:
        raise RuntimeError("actualizar-consultas terminó con errores -> " + " | ".join(errores))

    logging.info("Datos cargados correctamente en Azure SQL: %s", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))


if __name__ == "__main__":
    main()
