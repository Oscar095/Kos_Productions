"""Pruebas sin conexión a SIESA ni a la base de datos.

Ejecutar desde la raíz del proyecto:  python -m unittest discover -s tests -v
"""
import os
import sys
import unittest

import pandas as pd

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)
sys.path.insert(0, os.path.join(RAIZ, "cargas_unoe"))

import config  # noqa: E402
import cargues_api  # noqa: E402
from connekta import cantidad_siesa  # noqa: E402
from consultas_sql_excel import parse_siesa_date, preparar_op_numeros  # noqa: E402

COLUMNAS_TABLA = ["Id", "created_at", "id_item", "item", "marca", "docto", "tipo_inv", "ext1", "ext2", "bodega",
                  "und_medida", "lote", "cantidad", "cod_barras", "cant_consumida", "f851_fecha_terminacion",
                  "estados", "ruta_op"]


def fila_connekta(**cambios):
    """Una fila con el formato actual de la consulta Connekta 'koscolombia_op_numeros'."""
    fila = {
        "OP_Numero": "OPK-00018325", "Id_item": 9350, "und_medida": "UND", "Desc_item": "VASO 9 OZ",
        "Desc_normal_detalle_ext1": "LINEA BASE DP", "Id_extension1": "K837", "Id_extension2": "K016",
        "Estado": "Aprobado", "lote": "202612070000001", "rowid_bodega": 5, "id_barras_principal": "2600000984",
        "Id_tipo_inv_serv": "IN1430K.ex", "Cant_planeada": 150000.0, "Cant_ordenada": 150000.0,
        "Cant_completa": 0.0, "Cant_pendiente": 150000.0, "Clase_OP": "PKS - POSTDEDUCCION KOS",
        "Fecha_docto": "07/12/2026", "Fecha_cumplida": None, "Fecha_terminacion": "30/12/2026",
        "ruta_op": "TROQUELADORA ANILLOS", "Pedidos_relacionados": None, "Clientes": None,
    }
    fila.update(cambios)
    return fila


class PrepararOpNumeros(unittest.TestCase):

    def test_formato_actual_de_connekta(self):
        df = preparar_op_numeros(pd.DataFrame([fila_connekta()]), COLUMNAS_TABLA)
        fila = df.iloc[0]
        self.assertEqual(fila["docto"], 18325)
        self.assertEqual(fila["id_item"], 9350)
        self.assertEqual(fila["ext1"], "K837")
        self.assertEqual(fila["bodega"], 5)
        self.assertEqual(fila["cod_barras"], "2600000984")
        self.assertEqual(fila["estados"], 1)
        self.assertEqual(fila["cantidad"], 150000.0)
        self.assertEqual(fila["f851_fecha_terminacion"], pd.Timestamp("2026-12-30"))
        # Columnas de Connekta que la tabla no tiene se descartan; Id y created_at los pone SQL Server
        self.assertNotIn("Clientes", df.columns)
        self.assertNotIn("Id", df.columns)

    def test_estados(self):
        filas = [fila_connekta(Estado=e) for e in ("Aprobado", "Comprometido", "Cumplido", "Anulado")]
        df = preparar_op_numeros(pd.DataFrame(filas), COLUMNAS_TABLA)
        self.assertEqual(df["estados"].tolist()[:3], [1, 2, 3])
        self.assertTrue(pd.isna(df["estados"].iloc[3]))  # Estado desconocido -> NULL

    def test_decimales_no_se_pierden(self):
        df = preparar_op_numeros(pd.DataFrame([fila_connekta(Cant_ordenada=2105.4)]), COLUMNAS_TABLA)
        self.assertAlmostEqual(df["cantidad"].iloc[0], 2105.4)

    def test_faltan_columnas_obligatorias(self):
        fila = fila_connekta()
        del fila["Id_item"], fila["lote"]
        with self.assertRaises(ValueError) as error:
            preparar_op_numeros(pd.DataFrame([fila]), COLUMNAS_TABLA)
        self.assertIn("id_item", str(error.exception))
        self.assertIn("lote", str(error.exception))

    def test_formato_anterior_sigue_funcionando(self):
        fila = {"LineaRegistro": 1, "id_item": 1, "item": "X", "marca": "M", "docto": 18000,
                "tipo_inv": "IN1430K.ex", "ext1": "K1", "ext2": "9999", "bodega": 2, "und_medida": "UND",
                "lote": "L", "cantidad": 10, "cod_barras": "1", "cant_consumida": 0,
                "f851_fecha_terminacion": "2026-04-17T00:00:00", "estados": 1, "ruta_op": "R"}
        df = preparar_op_numeros(pd.DataFrame([fila]), COLUMNAS_TABLA)
        self.assertEqual(df["docto"].iloc[0], 18000)
        self.assertEqual(df["estados"].iloc[0], 1)
        self.assertEqual(df["f851_fecha_terminacion"].iloc[0], pd.Timestamp("2026-04-17"))
        self.assertNotIn("LineaRegistro", df.columns)


class Utilidades(unittest.TestCase):

    def test_cantidad_siesa_no_trunca(self):
        self.assertEqual(cantidad_siesa(12.75), 12.75)
        self.assertEqual(cantidad_siesa(2105.4), 2105.4)
        self.assertEqual(cantidad_siesa(1500.0), 1500)
        self.assertIsInstance(cantidad_siesa(1500.0), int)

    def test_fechas_iso_y_dd_mm_aaaa(self):
        fechas = parse_siesa_date(pd.Series(["2026-04-17T00:00:00", "30/12/2026", None]))
        self.assertEqual(fechas.iloc[0], pd.Timestamp("2026-04-17"))
        self.assertEqual(fechas.iloc[1], pd.Timestamp("2026-12-30"))
        self.assertTrue(pd.isna(fechas.iloc[2]))


class BodegaEntrega(unittest.TestCase):

    def tearDown(self):
        config.ENTREGA_EN_BODEGA_OP = True

    def test_usa_la_bodega_de_la_op(self):
        self.assertEqual(cargues_api.bodega_entrega(2), "020")    # PT KOS
        self.assertEqual(cargues_api.bodega_entrega(5), "026")    # Planta
        self.assertEqual(cargues_api.bodega_entrega(17), "018")   # Exportaciones
        self.assertEqual(cargues_api.bodega_entrega(26), "025")   # KOS Express
        self.assertEqual(cargues_api.bodega_entrega(2.0), "020")  # pandas puede traerla como float

    def test_bodega_desconocida_o_vacia_va_a_planta(self):
        self.assertEqual(cargues_api.bodega_entrega(99), "026")
        self.assertEqual(cargues_api.bodega_entrega(None), "026")
        self.assertEqual(cargues_api.bodega_entrega(float("nan")), "026")

    def test_interruptor_para_volver_a_planta(self):
        config.ENTREGA_EN_BODEGA_OP = False
        self.assertEqual(cargues_api.bodega_entrega(2), "026")


if __name__ == "__main__":
    unittest.main()
