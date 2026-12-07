"""Configuración central del proyecto.

Todo se lee de variables de entorno: en Azure desde App Settings y en local desde el archivo .env.
"""
import os

from dotenv import load_dotenv

load_dotenv()


def _env(nombre, defecto=None):
    valor = os.getenv(nombre)
    if valor is None or valor.strip() == "":
        return defecto
    return valor.strip()


# --- Azure SQL ---
SQL_SERVER = _env("SQL_SERVER", "myappskos.database.windows.net")
SQL_DATABASE = _env("SQL_DATABASE", "kos_apps")
SQL_USER = _env("SQL_USER", "kos")
# TEMPORAL: este valor por defecto se elimina en cuanto SQL_PASSWORD quede configurada en Azure (App Settings).
SQL_PASSWORD = _env("SQL_PASSWORD", "Ol38569824*")
SQL_DRIVER = _env("SQL_DRIVER", "ODBC Driver 18 for SQL Server")

# --- SIESA Connekta ---
CONNI_KEY = _env("CONNI_KEY")
CONNI_TOKEN = _env("CONNI_TOKEN")

# Consultas (GET)
API_OP_NUMEROS = _env("API_OP_NUMEROS")
API_EXISTENCIAS = _env("API_EXISTENCIAS")
API_EXISTENCIAS_019 = _env("API_EXISTENCIAS_019")
API_COMPONENTES_OP = _env("API_COMPONENTES_OP")

# Conectores de importación (POST)
API_CARGUES_SIESA = _env("API_CARGUES_SIESA")
API_CAMBIAR_LOTES = _env("API_CAMBIAR_LOTES")
API_TPK = _env("API_TPK")
CREAR_LOTES = _env("CREAR_LOTES")

# Segundos máximos de espera por cada respuesta de SIESA
TIMEOUT_SIESA = int(_env("TIMEOUT_SIESA", "120"))

# --- Seguridad de los endpoints ---
# Si está definida, cada llamada debe enviar la cabecera X-API-Key con este valor.
API_KEY = _env("API_KEY")

# --- Bodegas SIESA: rowid (f150_rowid) -> código (f150_id) ---
BODEGAS = {
    1: "019", 2: "020", 3: "022", 4: "023", 5: "026", 6: "027", 7: "030", 8: "086",
    9: "053", 10: "058", 11: "065", 12: "054", 13: "066", 14: "069", 15: "041",
    16: "021", 17: "018", 18: "017", 19: "070", 20: "015", 21: "031", 22: "016",
    23: "032", 24: "024", 25: "055", 26: "025",
}
BODEGA_PLANTA = "026"            # Entregas de producción (EPP) y reversa de traslados
BODEGA_CONSUMO_ROLLOS = "029"    # Bodega a la que se trasladan los rollos impresos para consumirlos en la OP
