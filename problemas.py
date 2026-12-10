"""Clasifica el motivo (resultado_siesa) de los registros que no se pudieron enviar a SIESA.

Cada tipo trae una explicación corta y qué hacer, para mostrarlos en el panel.
El orden importa: gana el primer patrón que coincida.
"""
import re

# (clave, patrón, nombre, qué hacer)
_TIPOS = [
    ("sin_respuesta", r"^Sin respuesta de SIESA",
     "Sin respuesta de SIESA",
     "Verificar en SIESA si la entrega quedó registrada: si quedó, marcarlo como enviado; si no, reintentar."),
    ("op_no_encontrada", r"no est[aá] en op_numeros",
     "OP no encontrada",
     "La OP no está aprobada/comprometida en SIESA o el número registrado está mal. "
     "Se reintenta solo cada hora; si la OP ya se cerró, corregir el registro."),
    ("no_preparado", r"^Pendiente, no se pudo preparar",
     "Error al preparar el envío",
     "Falló el cálculo previo al envío (lote, componente o traslado). Se reintenta solo cada hora; "
     "si se repite, revisar el detalle."),
    ("cantidad_supera_op", r"^Requiere revisi[oó]n: se reportaron",
     "Cantidad supera lo pendiente de la OP",
     "Lo reportado es mayor que lo que le queda a la OP. Ajustar la OP en SIESA o corregir el registro "
     "y luego reintentar."),
    ("rechazo_cantidad", r"5-Argument 'Number'|^Requiere revisi[oó]n: SIESA rechaz",
     "Cantidad rechazada por SIESA",
     "SIESA no aceptó la cantidad y el ajuste automático del componente no la resolvió. "
     "Revisar cantidades de la OP y del componente en SIESA y luego reintentar."),
    ("traslado_029", r"^No se pudo trasladar el rollo",
     "No se pudo trasladar el rollo a la 029",
     "SIESA no aceptó el traslado (TPK) del rollo a la 029. Verificar que el lote tenga esos kilos en su bodega "
     "de origen a la fecha de producción, corregir y reintentar."),
    ("existencias_029", r"^19689-.*Bodega:\s*029",
     "Sin existencias del rollo en la 029",
     "El traslado del rollo a la bodega 029 no se hizo o no alcanzó. Verificar que el lote tenga los kilos "
     "en su bodega de origen, corregir el inventario y reintentar."),
    ("existencias", r"^19689-",
     "Sin existencias en la bodega",
     "La bodega no tiene existencias suficientes del ítem a la fecha. Corregir el inventario y reintentar."),
    ("op_no_aprobada", r"aprobad[oa] o comprometid[oa]",
     "OP no aprobada o ya cerrada",
     "La OP no está aprobada ni comprometida en SIESA. Reabrirla/aprobarla o corregir el número y reintentar."),
    ("componente_no_existe", r"item componente no existe",
     "Componente no existe en la OP",
     "El ajuste automático no encontró el componente (polyboard) en la OP. "
     "Revisar la lista de materiales de la OP en SIESA y reintentar."),
    ("lote_no_existe", r"lote no existe",
     "Lote no existe",
     "El lote registrado no existe en SIESA para ese ítem. Crear el lote o corregir el registro y reintentar."),
    ("fecha_lote", r"^19635-",
     "Lote creado después del movimiento",
     "La fecha de creación del lote es posterior a la fecha de producción. Corregir la fecha del lote "
     "o del registro y reintentar."),
    ("sin_cantidad_op", r"^54989-|^19601-|cantidad requerida menor a la cantidad pendiente",
     "La OP no tiene cantidades pendientes",
     "La OP ya no tiene cantidades por entregar o consumir. Revisar la OP en SIESA."),
    ("sin_movimiento", r"^46052-",
     "SIESA descartó la línea de entrega",
     "SIESA rechazó el movimiento sin dar el motivo. Revisar cantidad, lote e ítem del registro frente a la OP "
     "y reintentar."),
    ("periodo_cerrado", r"^31192-",
     "Periodo de manufactura cerrado",
     "La fecha del registro está en un periodo cerrado en SIESA. Abrir el periodo y reintentar."),
    ("consecutivo", r"^30049-",
     "Consecutivo duplicado en SIESA",
     "Choque temporal de consecutivos en SIESA. Reintentar."),
    ("movimientos_posteriores", r"^46122-",
     "Movimientos posteriores en la OP",
     "La OP tiene movimientos con fecha posterior. Revisar en SIESA y reintentar."),
    ("bodega_sin_equivalente", r"bodega equivalente",
     "Bodega de entrega sin equivalente",
     "La bodega de entrega no tiene bodega equivalente en SIESA. Revisar la bodega de la OP."),
]
_COMPILADOS = [(clave, re.compile(patron, re.IGNORECASE), nombre, accion)
               for clave, patron, nombre, accion in _TIPOS]

SIN_DETALLE = ("sin_detalle", "Rechazado sin detalle",
               "SIESA no devolvió el motivo. Revisar el registro y reintentar.")
OTRO = ("otro", "Otro error de SIESA", "Revisar el detalle del error.")


def clasificar(resultado):
    """Devuelve {tipo, nombre, accion} para un texto de resultado_siesa."""
    texto = "" if resultado is None else str(resultado).strip()
    if not texto:
        clave, nombre, accion = SIN_DETALLE
    else:
        for clave, patron, nombre, accion in _COMPILADOS:
            if patron.search(texto):
                break
        else:
            clave, nombre, accion = OTRO
    return {"tipo": clave, "tipo_nombre": nombre, "que_hacer": accion}


def tipos():
    """Lista de tipos conocidos (para los filtros del panel)."""
    return ([{"tipo": c, "tipo_nombre": n} for c, _, n, _ in _TIPOS] +
            [{"tipo": SIN_DETALLE[0], "tipo_nombre": SIN_DETALLE[1]}, {"tipo": OTRO[0], "tipo_nombre": OTRO[1]}])
