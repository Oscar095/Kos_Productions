"""Conexión única a Azure SQL y utilidades de base de datos."""
import logging
import urllib.parse
from contextlib import contextmanager

from sqlalchemy import create_engine, inspect, text

import config


def _llave(valor):
    """Protege un valor dentro de la cadena ODBC (por si trae ';' o '}')."""
    return "{" + str(valor).replace("}", "}}") + "}"


_odbc = urllib.parse.quote_plus(
    f"DRIVER={_llave(config.SQL_DRIVER)};"
    f"SERVER={config.SQL_SERVER};"
    f"DATABASE={config.SQL_DATABASE};"
    f"UID={config.SQL_USER};"
    f"PWD={_llave(config.SQL_PASSWORD)};"
    "TrustServerCertificate=yes;"
    "Encrypt=yes;"
)

engine = create_engine(f"mssql+pyodbc:///?odbc_connect={_odbc}", pool_pre_ping=True)

_PREFIJO_BLOQUEO = "kos_productions:"


@contextmanager
def bloqueo(nombre):
    """Impide que un mismo proceso corra dos veces a la vez, aunque Azure tenga varios workers o instancias.

        with bloqueo("cargar-siesa") as adquirido:
            if not adquirido:
                return  # ya hay otra ejecución en curso
    """
    recurso = _PREFIJO_BLOQUEO + nombre
    conn = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
    adquirido = False
    try:
        resultado = conn.execute(text(
            "SET NOCOUNT ON; DECLARE @r int; "
            "EXEC @r = sp_getapplock @Resource = :recurso, @LockMode = 'Exclusive', "
            "@LockOwner = 'Session', @LockTimeout = 0; "
            "SELECT @r"
        ), {"recurso": recurso}).scalar()
        adquirido = resultado is not None and resultado >= 0
        yield adquirido
    finally:
        try:
            if adquirido:
                conn.execute(text("EXEC sp_releaseapplock @Resource = :recurso, @LockOwner = 'Session'"),
                             {"recurso": recurso})
        except Exception:
            logging.exception("No se pudo liberar el bloqueo %s; se descarta la conexión", nombre)
            conn.invalidate()
        finally:
            conn.close()


def en_curso(nombre):
    """True si el proceso `nombre` se está ejecutando en este momento."""
    with engine.connect() as conn:
        libre = conn.execute(text("SELECT APPLOCK_TEST('public', :recurso, 'Exclusive', 'Session')"),
                             {"recurso": _PREFIJO_BLOQUEO + nombre}).scalar()
    return libre == 0


def columnas_tabla(nombre):
    return [c["name"] for c in inspect(engine).get_columns(nombre)]


def recargar_tabla(conn, nombre, df):
    """Borra y recarga la tabla dentro de la transacción de `conn`.

    Si algo falla, la transacción se revierte y la tabla conserva los datos anteriores.
    Nunca deja la tabla vacía: si la consulta no trae registros, no la toca.
    """
    if df.empty:
        raise RuntimeError(f"La consulta no devolvió registros; no se modificó la tabla {nombre}.")
    conn.execute(text(f"DELETE FROM {nombre}"))
    conn.execute(text(f"DBCC CHECKIDENT ('{nombre}', RESEED, 0)"))
    df.to_sql(nombre, con=conn, if_exists="append", index=False, chunksize=500)
