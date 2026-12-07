"""API de Kos Productions: sincroniza tablas desde SIESA Connekta y envía la producción a SIESA."""
import logging
import os
import secrets
import sys
from datetime import timedelta, timezone

# Logs a la consola: así se ven en el Log Stream de Azure
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                    stream=sys.stdout)

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query
from sqlalchemy import text

# Agregar cargas_unoe al path para resolver imports relativos del script
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "cargas_unoe"))

import config
import consulta_sql_bodega019 as bodega019
import consultas_sql_excel as consultas
from cargas_unoe.cargues_api import enviar_datos_a_siesa
from db import en_curso, engine

HORA_COLOMBIA = timezone(timedelta(hours=-5))
PROCESOS = ("cargar-siesa", "actualizar-consultas", "actualizar-bodega019")


def verificar_api_key(x_api_key: str | None = Header(default=None)):
    """Si API_KEY está configurada, exige la cabecera X-API-Key con ese valor."""
    if config.API_KEY and not secrets.compare_digest((x_api_key or "").encode(), config.API_KEY.encode()):
        raise HTTPException(status_code=401, detail="Falta la cabecera X-API-Key o no es válida")


if not config.API_KEY:
    logging.warning("API_KEY no está configurada: los endpoints no exigen autenticación.")

app = FastAPI(title="Kos Productions API", dependencies=[Depends(verificar_api_key)])


@app.post("/cargar-siesa", status_code=202)
def cargar_siesa(background_tasks: BackgroundTasks):
    """Envía registros de producción pendientes a SIESA."""
    background_tasks.add_task(enviar_datos_a_siesa)
    return {"status": "accepted", "message": "Proceso iniciado en background"}


@app.post("/actualizar-consultas", status_code=202)
def actualizar_consultas(background_tasks: BackgroundTasks):
    """Sincroniza op_numeros y existencias desde la API SIESA Connekta."""
    background_tasks.add_task(consultas.main)
    return {"status": "accepted", "message": "Proceso iniciado en background"}


@app.post("/actualizar-bodega019", status_code=202)
def actualizar_bodega019(background_tasks: BackgroundTasks):
    """Sincroniza existencias_lote_019 (bodega 019) desde la API SIESA Connekta."""
    background_tasks.add_task(bodega019.main)
    return {"status": "accepted", "message": "Proceso iniciado en background"}


@app.get("/estado")
def estado():
    """Última carga de cada tabla, procesos en curso y resumen de envíos a SIESA (últimos 2 meses)."""
    with engine.connect() as conn:
        tablas = {}
        for tabla in ("op_numeros", "existencias", "existencias_lote_019"):
            filas, ultima = conn.execute(text(f"SELECT COUNT(*), MAX(created_at) FROM {tabla}")).one()
            tablas[tabla] = {
                "filas": filas,
                # created_at se guarda en UTC (GETDATE de Azure SQL)
                "ultima_carga": ultima.replace(tzinfo=timezone.utc).astimezone(HORA_COLOMBIA) if ultima else None,
            }

        por_estado = conn.execute(text("""
            SELECT registro_siesa, COUNT(*) FROM registro_produccion
            WHERE fecha >= DATEADD(MONTH, -2, CAST(GETDATE() AS DATE))
            GROUP BY registro_siesa""")).all()

        errores = conn.execute(text("""
            SELECT TOP 5 CAST(resultado_siesa AS nvarchar(500)) resultado, COUNT(*) registros
            FROM registro_produccion
            WHERE fecha >= DATEADD(MONTH, -2, CAST(GETDATE() AS DATE)) AND registro_siesa IN (3, 4)
            GROUP BY CAST(resultado_siesa AS nvarchar(500))
            ORDER BY registros DESC""")).all()

    nombres = {0: "pendientes", 1: "enviados", 3: "con_error", 4: "con_error_al_ajustar_componente"}
    return {
        "tablas": tablas,
        "procesos_en_curso": {p: en_curso(p) for p in PROCESOS},
        "registro_produccion_ultimos_2_meses": {nombres.get(e, f"estado_{e}"): n for e, n in por_estado},
        "errores_siesa_mas_frecuentes": [{"resultado": r, "registros": n} for r, n in errores],
    }


@app.get("/errores-siesa")
def errores_siesa(dias: int = Query(60, ge=1, le=365, description="Días hacia atrás a revisar")):
    """Registros de producción que SIESA rechazó (estado 3 o 4), para revisarlos o reprocesarlos."""
    with engine.connect() as conn:
        filas = conn.execute(text("""
            SELECT rp.Id id, rp.numero_op docto, rp.fecha, rp.produccion, rp.kg_lote,
                   CAST(rp.lote AS nvarchar(100)) lote, CAST(m.nombre AS nvarchar(200)) maquina,
                   CAST(pp.nombre_operario AS nvarchar(200)) operario, rp.registro_siesa,
                   CAST(rp.resultado_siesa AS nvarchar(1000)) resultado_siesa
            FROM registro_produccion rp
                LEFT JOIN maquinas m ON rp.maquina = m.Id
                LEFT JOIN personal_planta pp ON rp.operario = pp.Id
            WHERE rp.registro_siesa IN (3, 4)
                  AND rp.fecha >= DATEADD(DAY, :desde, CAST(GETDATE() AS DATE))
            ORDER BY rp.fecha DESC"""), {"desde": -dias}).mappings().all()
    return {"total": len(filas), "registros": [dict(f) for f in filas]}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
