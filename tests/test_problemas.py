"""Clasificación de problemas y regla de ajuste automático del componente (sin base de datos ni SIESA).

Ejecutar desde la raíz del proyecto:  python -m unittest discover -s tests -v
"""
import os
import sys
import unittest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)
sys.path.insert(0, os.path.join(RAIZ, "cargas_unoe"))

import problemas  # noqa: E402
from cambio_cant_op import ERROR_CANTIDAD_COMPONENTE, decidir_ajuste, formato_numero  # noqa: E402


class ClasificarProblemas(unittest.TestCase):
    CASOS = {
        "Sin respuesta de SIESA (ReadTimeout). Verificar en SIESA antes de reenviar.": "sin_respuesta",
        "Pendiente: la OP 17842 no está en op_numeros para IN1410K.ex / KG": "op_no_encontrada",
        "Pendiente, no se pudo preparar: KeyError: 'lote'": "no_preparado",
        "Requiere revisión: se reportaron 164.000 y la OP 18192 solo tiene 113.000 pendientes.": "cantidad_supera_op",
        ERROR_CANTIDAD_COMPONENTE: "rechazo_cantidad",
        "Requiere revisión: SIESA rechazó la cantidad (...) y el ajuste automático no la resuelve": "rechazo_cantidad",
        "19689-Existencias a la fecha del item/bodega Item: 0036421 980MM GOBEST Bodega: 029   Disponible":
            "existencias_029",
        "19689-Existencias a la fecha del item/bodega Item: 0026589 805MM MB NATURAL Bodega: 026   Disponibl":
            "existencias",
        "Movto entrega OP: El docto OP debe estar en estado aprobado o comprometido": "op_no_aprobada",
        "El item O.P. debe estar aprobado o comprometido.": "op_no_aprobada",
        "Componentes OP: La orden de producción debe estar en estado aprobado o comprometido.": "op_no_aprobada",
        "Componentes OP: El item componente no existe.": "componente_no_existe",
        "Movto entrega OP: El lote no existe. Item: 0026922  K170 K010 lote: 611D01A164Y": "lote_no_existe",
        "19635-La fecha de creación del lote es posterior a la fecha del movimiento.": "fecha_lote",
        "54989-No existen cantidades por consumir.": "sin_cantidad_op",
        "19601-No existe registro con cantidad a entregar.": "sin_cantidad_op",
        "El componente no puede tener una cantidad requerida menor a la cantidad pendiente.": "sin_cantidad_op",
        "46052-El documento debe tener al menos un movimiento.": "sin_movimiento",
        "31192-La fecha del documento debe estar abierta para el modulo Manufactura.": "periodo_cerrado",
        "30049-El número del documento contable ya existe.": "consecutivo",
        "46122-Existen movimientos posteriores para el item O.P.": "movimientos_posteriores",
        "Movto entrega OP: La bodega de entrega no tiene bodega equivalente.": "bodega_sin_equivalente",
        "Algo que SIESA nunca había dicho": "otro",
        None: "sin_detalle",
        "   ": "sin_detalle",
    }

    def test_casos_conocidos(self):
        for texto, tipo in self.CASOS.items():
            with self.subTest(texto=texto):
                self.assertEqual(problemas.clasificar(texto)["tipo"], tipo)

    def test_todos_los_tipos_tienen_nombre_y_que_hacer(self):
        for texto in self.CASOS:
            r = problemas.clasificar(texto)
            self.assertTrue(r["tipo_nombre"] and r["que_hacer"])
        self.assertEqual(len({t["tipo"] for t in problemas.tipos()}), len(problemas.tipos()))


class DecidirAjuste(unittest.TestCase):
    # OP 18192 (hojilla): 257.000 ordenadas, 113.000 pendientes, polyboard 1.336,4 kg (399,4 pendientes)
    BASE = dict(docto=18192, cantidad_op=257000.0, pendiente_op=113000.0, cant_componente_op_req=1336.4,
                cantidad_pendiente_comp=399.4)

    def test_sin_cambio_y_supera_lo_pendiente(self):
        # Caso real del registro 86382: el ajuste reenviaría la misma cantidad
        nueva, motivo = decidir_ajuste(**self.BASE, cantidad_reporte=164000.0, cantidad_comp_op=5000.0,
                                       ajustes_previos=0)
        self.assertIsNone(nueva)
        self.assertIn("se reportaron 164.000", motivo)
        self.assertIn("113.000 pendientes", motivo)
        self.assertEqual(problemas.clasificar(motivo)["tipo"], "cantidad_supera_op")

    def test_sin_cambio_dentro_de_lo_pendiente(self):
        nueva, motivo = decidir_ajuste(**self.BASE, cantidad_reporte=80000.0, cantidad_comp_op=5000.0,
                                       ajustes_previos=0)
        self.assertIsNone(nueva)
        self.assertIn("el ajuste no cambia nada", motivo)
        self.assertEqual(problemas.clasificar(motivo)["tipo"], "rechazo_cantidad")

    def test_ajusta_cuando_cambia_la_cantidad(self):
        # Requiere más kilos de los que hay en inventario y lo pendiente es menor que el inventario
        nueva, motivo = decidir_ajuste(**self.BASE, cantidad_reporte=100000.0, cantidad_comp_op=450.0,
                                       ajustes_previos=0)
        self.assertIsNone(motivo)
        self.assertAlmostEqual(nueva, 450.0 * 257000 / 100000)

    def test_no_ajusta_dos_veces(self):
        nueva, motivo = decidir_ajuste(**self.BASE, cantidad_reporte=100000.0, cantidad_comp_op=450.0,
                                       ajustes_previos=1)
        self.assertIsNone(nueva)
        self.assertIn("ya se había ajustado", motivo)

    def test_formato_numero(self):
        self.assertEqual(formato_numero(164000), "164.000")
        self.assertEqual(formato_numero(1336.4), "1.336,4")
        self.assertEqual(formato_numero(0.25), "0,25")


if __name__ == "__main__":
    unittest.main()
