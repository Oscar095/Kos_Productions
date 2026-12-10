"""Fechas de documentos SIESA: siempre la fecha de producción u hoy en Colombia, nunca la hora UTC del servidor.

Ejecutar desde la raíz del proyecto:  python -m unittest discover -s tests -v
"""
import os
import sys
import unittest
from datetime import date, datetime, timezone
from unittest import mock

import pandas as pd

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)
sys.path.insert(0, os.path.join(RAIZ, "cargas_unoe"))

import connekta  # noqa: E402
import problemas  # noqa: E402
import cambio_lotes_impre  # noqa: E402
import eliminar_comp  # noqa: E402


def respuesta(status, cuerpo=None):
    r = mock.Mock(status_code=status, text=str(cuerpo))
    r.json.return_value = cuerpo or {}
    return r


class FechaSiesa(unittest.TestCase):
    def test_formatos(self):
        self.assertEqual(connekta.fecha_siesa(date(2026, 12, 9)), "20261209")
        self.assertEqual(connekta.fecha_siesa(pd.Timestamp("2026-12-09 21:10:41")), "20261209")

    def test_hoy_es_colombia_aunque_en_utc_ya_sea_manana(self):
        # 10-dic 01:30 UTC = 9-dic 20:30 en Colombia
        utc = datetime(2026, 12, 10, 1, 30, tzinfo=timezone.utc)
        with mock.patch.object(connekta, "datetime", wraps=datetime) as falso:
            falso.now.side_effect = lambda tz=None: utc.astimezone(tz) if tz else utc.replace(tzinfo=None)
            self.assertEqual(connekta.hoy_colombia(), date(2026, 12, 9))
            self.assertEqual(connekta.fecha_siesa(), "20261209")


class TrasladoYLoteConFechaDeProduccion(unittest.TestCase):
    PRODUCCION = pd.Timestamp("2026-12-09 21:10:41")  # turno de la noche

    def test_tpk_usa_la_fecha_de_produccion(self):
        with mock.patch.object(eliminar_comp.requests, "post", return_value=respuesta(200)) as post:
            ok, detalle = eliminar_comp.tpk(235, "612D01A297S", 36421, "026", "029", fecha=self.PRODUCCION)
        self.assertTrue(ok)
        self.assertIsNone(detalle)
        self.assertEqual(post.call_args.kwargs["json"]["Documentos"][0]["f350_fecha"], "20261209")

    def test_tpk_rechazado_devuelve_el_motivo(self):
        cuerpo = {"detalle": [{"f_detalle": "19689-Existencias insuficientes"}]}
        with mock.patch.object(eliminar_comp.requests, "post", return_value=respuesta(400, cuerpo)):
            ok, detalle = eliminar_comp.tpk(235, "L1", 36421, "026", "029", fecha=self.PRODUCCION)
        self.assertFalse(ok)
        self.assertEqual(detalle, "19689-Existencias insuficientes")
        motivo = f"No se pudo trasladar el rollo L1 de la 026 a la 029: {detalle}"
        self.assertEqual(problemas.clasificar(motivo)["tipo"], "traslado_029")

    def test_tpk_sin_respuesta(self):
        with mock.patch.object(eliminar_comp.requests, "post", side_effect=TimeoutError("lento")):
            ok, detalle = eliminar_comp.tpk(235, "L1", 36421, "026", "029", fecha=self.PRODUCCION)
        self.assertFalse(ok)
        self.assertIn("sin respuesta", detalle)

    def test_lote_se_crea_con_la_fecha_de_produccion(self):
        with mock.patch.object(cambio_lotes_impre.requests, "post", return_value=respuesta(200)) as post:
            cambio_lotes_impre.crear_lote("612D01A297S", 35062, "K1", "K2", fecha=self.PRODUCCION)
        version = post.call_args.kwargs["json"]["Versión"][0]
        self.assertEqual(version["f403_fecha_creacion"], "20261209")


if __name__ == "__main__":
    unittest.main()
