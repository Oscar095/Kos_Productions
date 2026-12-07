"""Sincroniza op_numeros y existencias desde SIESA Connekta (endpoint /actualizar-consultas)."""
import logging

import pandas as pd

import config
from connekta import consultar_paginado, consultar_sin_paginacion
from db import bloqueo, columnas_tabla, engine, recargar_tabla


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


def actualizar_op_numeros():
    df_op = consultar_sin_paginacion(config.API_OP_NUMEROS)
    df_op = preparar_op_numeros(df_op, columnas_tabla("op_numeros"))
    with engine.begin() as conn:
        recargar_tabla(conn, "op_numeros", df_op)
    logging.info("op_numeros recargada: %s filas", len(df_op))


def actualizar_existencias():
    df_existencias = consultar_paginado(config.API_EXISTENCIAS)
    df_existencias = df_existencias.drop(columns=["LineaRegistro"], errors="ignore")
    with engine.begin() as conn:
        recargar_tabla(conn, "existencias", df_existencias)
    logging.info("existencias recargada: %s filas", len(df_existencias))


def main():
    with bloqueo("actualizar-consultas") as adquirido:
        if not adquirido:
            logging.warning("actualizar-consultas ya se está ejecutando; se omite esta llamada.")
            return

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

        logging.info("actualizar-consultas terminó correctamente.")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    main()
