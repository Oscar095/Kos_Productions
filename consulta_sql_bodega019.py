"""Sincroniza existencias_lote_019 (inventario de rollos por lote) desde SIESA Connekta."""
import logging

import config
from connekta import consultar_paginado
from db import bloqueo, engine, recargar_tabla


def main():
    with bloqueo("actualizar-bodega019") as adquirido:
        if not adquirido:
            logging.warning("actualizar-bodega019 ya se está ejecutando; se omite esta llamada.")
            return

        df = consultar_paginado(config.API_EXISTENCIAS_019)
        df = df.drop(columns=["LineaRegistro"], errors="ignore")
        with engine.begin() as conn:
            recargar_tabla(conn, "existencias_lote_019", df)
        logging.info("existencias_lote_019 recargada: %s filas", len(df))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    main()
