"""Cargue de producto terminado (EPT) migrado de Proyecto-Banda: lectura del código, payload y endpoints.

Ejecutar desde la raíz del proyecto:  python -m unittest discover -s tests -v
No se conecta a la base ni a SIESA: todo lo externo va simulado.
"""
import asyncio
import json
import os
import sys
import unittest
from datetime import date, datetime, timezone
from unittest import mock

import requests
from fastapi import BackgroundTasks, HTTPException

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)
sys.path.insert(0, os.path.join(RAIZ, "cargas_unoe"))

import connekta  # noqa: E402
import producto_terminado as pt  # noqa: E402

# Etiqueta de ejemplo: OP en las posiciones 11 a 15 (18192) y 1000 unidades por caja antes de los 4 finales
CODIGO = "7501000001" + "18192" + "0001" + "1000" + "0001"


def respuesta(status, cuerpo=None):
    r = mock.Mock(status_code=status, ok=200 <= status < 300, text=str(cuerpo))
    r.json.return_value = cuerpo or {}
    return r


def fila_op(**cambios):
    datos = {"docto": 18192, "item": "VASO 16 OZ", "marca": "GENERICO TROPICAL", "cod_barras": "2601524549",
             "bodega": 2, "lote": "202612090000036", "cantidad": 60000, "completada": 10000, "estados": 1,
             "cargado_despues": 0}
    datos.update(cambios)
    return datos


class LecturaDelCodigo(unittest.TestCase):
    def test_op_y_unidades_por_caja(self):
        self.assertEqual(pt.leer_codigo_siesa(CODIGO), (18192, 1000))
        self.assertEqual(pt.leer_codigo_siesa(f"  {CODIGO}\n"), (18192, 1000))

    def test_codigos_que_no_son_etiqueta(self):
        for codigo in ["", "12345", "7501000001ABCDE00011000" + "0001", "7501000001" + "18192" + "0001" + "0000" + "0001",
                       "7501000001" + "00000" + "0001" + "1000" + "0001"]:
            with self.subTest(codigo=codigo), self.assertRaises(ValueError):
                pt.leer_codigo_siesa(codigo)


class Datos(unittest.TestCase):
    def test_bodega_pt(self):
        self.assertEqual(pt.bodega_pt(17), "018")
        self.assertEqual(pt.bodega_pt("17"), "018")
        self.assertEqual(pt.bodega_pt(2), "020")
        for otra in (5, 26, None, "x"):
            self.assertEqual(pt.bodega_pt(otra), "020")

    def test_codigo_de_barras(self):
        self.assertEqual(pt.codigo_barras_item("2601524549.0"), "2601524549")
        self.assertEqual(pt.codigo_barras_item(" 2601524549 "), "2601524549")
        self.assertEqual(pt.codigo_barras_item(None), "")
        self.assertEqual(pt.codigo_barras_item(float("nan")), "")

    def test_codigo_raw_ida_y_vuelta(self):
        raw = pt.armar_codigo_raw(18192, "2601524549", "020", "202612090000036", 48000)
        self.assertEqual(raw, "18192 2601524549 020 202612090000036 48000 KP")
        self.assertLessEqual(len(raw), pt.LARGO_CODIGO_RAW)
        self.assertEqual(pt.datos_codigo_raw(raw), ("2601524549", "020", "202612090000036"))
        # Lote vacío: no corre las posiciones
        self.assertEqual(pt.datos_codigo_raw(pt.armar_codigo_raw(18192, "2601524549", "018", "", 10)),
                         ("2601524549", "018", ""))

    def test_codigo_raw_de_la_app_anterior(self):
        self.assertEqual(pt.datos_codigo_raw("18190 2601541790 020 202611210000003 50000 1740"),
                         ("2601541790", "020", "202611210000003"))
        self.assertEqual(pt.datos_codigo_raw("18190 2601541790 020 None 50000 1740")[2], "")
        with self.assertRaises(ValueError):
            pt.datos_codigo_raw("18190 2601541790")

    def test_pendiente(self):
        self.assertEqual(pt.pendiente_op(fila_op(cargado_despues=5000)), 45000)
        self.assertEqual(pt.pendiente_op(fila_op(completada=70000)), 0)
        self.assertIsNone(pt.pendiente_op(fila_op(cantidad=None)))
        self.assertIsNotNone(pt.aviso_supera_pendiente(18192, 48000, 45000))
        self.assertIsNone(pt.aviso_supera_pendiente(18192, 45000, 45000))
        self.assertIsNone(pt.aviso_supera_pendiente(18192, 48000, None))


class Payload(unittest.TestCase):
    def test_ept_igual_a_la_app_anterior_con_fecha_dada(self):
        p = pt.armar_payload(op=18192, cod_barras="2601524549", bodega="020", lote="202612090000036",
                             cantidad=48000, notas="Sistema Automatizado - cargue PT 7", fecha=date(2026, 12, 9))
        doc, mov = p["Documentos"][0], p["Movimientos"][0]
        self.assertEqual((doc["f350_id_tipo_docto"], doc["f350_fecha"]), ("EPT", "20261209"))
        self.assertEqual(mov["f470_id_tipo_docto"], "EPT")
        self.assertEqual(mov["f850_consec_docto"], 18192)
        self.assertEqual(mov["f470_codigo_barras"], "2601524549")
        self.assertEqual((mov["f470_id_bodega"], mov["f470_id_lote"]), ("020", "202612090000036"))
        self.assertEqual(mov["f470_cant_base_entrega"], 48000)
        self.assertIsInstance(mov["f470_cant_base_entrega"], int)

    def test_sin_fecha_es_hoy_en_colombia(self):
        # 10-dic 01:30 UTC = 9-dic 20:30 en Colombia: la app anterior mandaba el 10
        utc = datetime(2026, 12, 10, 1, 30, tzinfo=timezone.utc)
        with mock.patch.object(connekta, "datetime", wraps=datetime) as falso:
            falso.now.side_effect = lambda tz=None: utc.astimezone(tz) if tz else utc.replace(tzinfo=None)
            p = pt.armar_payload(op=1, cod_barras="1", bodega="020", lote="", cantidad=1, notas="")
        self.assertEqual(p["Documentos"][0]["f350_fecha"], "20261209")


class Envio(unittest.TestCase):
    FILA = {"Id": 7, "documento": 18192, "cantidad": 48000, "estado": 0,
            "codigo_raw": "18192 2601524549 020 202612090000036 48000 KP", "codigo_barras": "2601524549"}

    def test_cargado(self):
        with mock.patch.object(pt.requests, "post", return_value=respuesta(200)) as post:
            estado, detalle, payload = pt._enviar(self.FILA)
        self.assertEqual((estado, detalle), (pt.CARGADO, None))
        enviado = post.call_args.kwargs["json"]["Movimientos"][0]
        self.assertEqual((enviado["f470_id_lote"], enviado["f470_cant_base_entrega"]), ("202612090000036", 48000))
        self.assertIn("cargue PT 7", post.call_args.kwargs["json"]["Documentos"][0]["f350_notas"])

    def test_rechazo_de_siesa(self):
        cuerpo = {"detalle": [{"f_detalle": "5-Argument 'Number' is not a valid value."}]}
        with mock.patch.object(pt.requests, "post", return_value=respuesta(400, cuerpo)):
            estado, detalle, payload = pt._enviar(self.FILA)
        self.assertEqual((estado, detalle), (pt.ERROR, "5-Argument 'Number' is not a valid value."))
        self.assertIsNotNone(payload)

    def test_sin_respuesta(self):
        with mock.patch.object(pt.requests, "post", side_effect=requests.exceptions.ConnectionError("caído")):
            estado, detalle, _ = pt._enviar(self.FILA)
        self.assertEqual(estado, pt.ERROR)
        self.assertIn("Sin respuesta de SIESA (ConnectionError)", detalle)
        self.assertIn("verifique en SIESA", detalle)

    def test_codigo_raw_incompleto_no_se_envia(self):
        with mock.patch.object(pt.requests, "post") as post:
            estado, detalle, payload = pt._enviar({**self.FILA, "codigo_raw": "18192 x"})
        post.assert_not_called()
        self.assertEqual((estado, payload), (pt.ERROR, None))


class Endpoints(unittest.TestCase):
    def crear(self, codigo=CODIGO, cajas=48, confirmar=False, op=None, registro=(501, [])):
        tareas = BackgroundTasks()
        with mock.patch.object(pt, "datos_op", return_value=op if op is not None else fila_op()), \
                mock.patch.object(pt, "registrar_carga", return_value=registro) as registrar:
            resultado = pt.crear_carga(pt.NuevaCarga(codigo=codigo, cajas=cajas, confirmar=confirmar), tareas)
        return resultado, registrar, tareas

    def test_cargue_normal(self):
        resultado, registrar, tareas = self.crear()
        self.assertEqual((resultado["id"], resultado["cantidad"]), (501, 48000))
        kwargs = registrar.call_args.kwargs
        self.assertEqual((kwargs["op"], kwargs["bodega"], kwargs["cantidad"], kwargs["avisos"]), (18192, "020", 48000, []))
        self.assertEqual([(t.func, t.args) for t in tareas.tasks], [(pt.enviar_carga, (501,))])

    def test_internacionales_van_a_la_018(self):
        _, registrar, _ = self.crear(op=fila_op(bodega=17))
        self.assertEqual(registrar.call_args.kwargs["bodega"], "018")

    def test_supera_lo_pendiente_pide_confirmacion(self):
        aviso = {"tipo": "supera_pendiente", "mensaje": "..."}
        with self.assertRaises(HTTPException) as ctx:
            self.crear(cajas=60, registro=(None, [aviso]))   # 60.000 > 50.000 pendientes
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(ctx.exception.detail["avisos"], [aviso])

    def test_codigo_invalido_o_op_desconocida(self):
        with self.assertRaises(HTTPException) as ctx:
            self.crear(codigo="12345")
        self.assertEqual(ctx.exception.status_code, 422)
        tareas = BackgroundTasks()
        with mock.patch.object(pt, "datos_op", return_value=None), self.assertRaises(HTTPException) as ctx:
            pt.crear_carga(pt.NuevaCarga(codigo=CODIGO, cajas=1), tareas)
        self.assertEqual(ctx.exception.status_code, 404)
        self.assertEqual(tareas.tasks, [])

    def test_op_sin_codigo_de_barras(self):
        with self.assertRaises(HTTPException) as ctx:
            self.crear(op=fila_op(cod_barras=None))
        self.assertEqual(ctx.exception.status_code, 422)

    def test_aviso_supera_se_calcula_antes_de_registrar(self):
        _, registrar, _ = self.crear(cajas=60, registro=(502, []))
        self.assertEqual([a["tipo"] for a in registrar.call_args.kwargs["avisos"]], ["supera_pendiente"])


class ClaveEstaciones(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import main  # noqa: E402  (no se conecta a la base al importar)
        cls.main = main

    def verificar(self, api_key, pt_key, enviada, metodo="POST"):
        with mock.patch.object(self.main.config, "API_KEY", api_key), \
                mock.patch.object(self.main.config, "PT_API_KEY", pt_key):
            try:
                self.main.verificar_clave_pt(mock.Mock(method=metodo), enviada)
                return True
            except HTTPException as e:
                self.assertEqual(e.status_code, 401 if (api_key or pt_key) else 403)
                return False

    def test_claves(self):
        # Sin claves configuradas se puede consultar, pero no registrar cargues (crean documentos en SIESA)
        self.assertTrue(self.verificar(None, None, None, metodo="GET"))
        self.assertFalse(self.verificar(None, None, None, metodo="POST"))
        self.assertTrue(self.verificar("general", None, "general"))
        self.assertFalse(self.verificar("general", None, "otra"))
        self.assertTrue(self.verificar("general", "estacion", "estacion"))
        self.assertTrue(self.verificar("general", "estacion", "general"))
        self.assertFalse(self.verificar("general", "estacion", None))
        self.assertTrue(self.verificar(None, "estacion", "estacion"))
        self.assertFalse(self.verificar(None, "estacion", ""))

    def test_la_clave_de_estacion_no_abre_el_resto_de_la_api(self):
        with mock.patch.object(self.main.config, "API_KEY", "general"), \
                mock.patch.object(self.main.config, "PT_API_KEY", "estacion"), \
                self.assertRaises(HTTPException):
            self.main.verificar_api_key("estacion")


class RutasDeLaApp(unittest.TestCase):
    """Peticiones HTTP de verdad contra la app ASGI (sin red ni httpx); base de datos y SIESA simuladas."""

    @classmethod
    def setUpClass(cls):
        import main  # noqa: E402
        cls.main = main

    def llamar(self, metodo, ruta, cuerpo=None, clave=None, claves=("general", "estacion")):
        ruta, _, consulta = ruta.partition("?")
        cabeceras = [(b"host", b"prueba"), (b"content-type", b"application/json")]
        if clave:
            cabeceras.append((b"x-api-key", clave.encode()))
        datos = json.dumps(cuerpo).encode() if cuerpo is not None else b""
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": metodo,
                 "scheme": "http", "path": ruta, "raw_path": ruta.encode(), "query_string": consulta.encode(),
                 "root_path": "", "headers": cabeceras, "client": ("prueba", 1), "server": ("prueba", 80)}
        mensajes = []

        async def recibir():
            return {"type": "http.request", "body": datos, "more_body": False}

        async def enviar(m):
            mensajes.append(m)

        with mock.patch.object(self.main.config, "API_KEY", claves[0]), \
                mock.patch.object(self.main.config, "PT_API_KEY", claves[1]):
            asyncio.run(self.main.app(scope, recibir, enviar))
        inicio = next(m for m in mensajes if m["type"] == "http.response.start")
        cuerpo = b"".join(m.get("body", b"") for m in mensajes if m["type"] == "http.response.body")
        return inicio["status"], dict(inicio["headers"]), cuerpo

    def test_la_clave_de_estacion_abre_pt_y_nada_mas(self):
        with mock.patch.object(pt, "ultimas_cargas", return_value=[]):
            self.assertEqual(self.llamar("GET", "/pt/api/cargas")[0], 401)
            self.assertEqual(self.llamar("GET", "/pt/api/cargas", clave="otra")[0], 401)
            self.assertEqual(self.llamar("GET", "/pt/api/cargas", clave="estacion")[0], 200)
            self.assertEqual(self.llamar("GET", "/pt/api/cargas", clave="general")[0], 200)
        self.assertEqual(self.llamar("GET", "/problemas", clave="estacion")[0], 401)

    def test_sin_claves_en_azure_se_consulta_pero_no_se_carga(self):
        sin_claves = (None, None)
        with mock.patch.object(pt, "ultimas_cargas", return_value=[]), \
                mock.patch.object(pt, "registrar_carga") as registrar:
            self.assertEqual(self.llamar("GET", "/pt/api/cargas", claves=sin_claves)[0], 200)
            estado, _, cuerpo = self.llamar("POST", "/pt/api/cargas", {"codigo": CODIGO, "cajas": 1}, claves=sin_claves)
            self.assertEqual(self.llamar("POST", "/pt/api/cargas/5/reintentar", {}, claves=sin_claves)[0], 403)
        self.assertEqual(estado, 403)
        self.assertIn("PT_API_KEY", json.loads(cuerpo)["detail"])
        registrar.assert_not_called()

    def test_cargue_de_punta_a_punta(self):
        with mock.patch.object(pt, "datos_op", return_value=fila_op()), \
                mock.patch.object(pt, "registrar_carga", return_value=(901, [])), \
                mock.patch.object(pt, "enviar_carga") as enviar:
            estado, _, cuerpo = self.llamar("POST", "/pt/api/cargas", {"codigo": CODIGO, "cajas": 48}, clave="estacion")
        self.assertEqual(estado, 202)
        self.assertEqual(json.loads(cuerpo)["cantidad"], 48000)
        enviar.assert_called_once_with(901)       # la tarea en segundo plano corre después de responder

    def test_cajas_fuera_de_rango(self):
        for cajas in (0, 10000):
            with self.subTest(cajas=cajas):
                self.assertEqual(self.llamar("POST", "/pt/api/cargas", {"codigo": CODIGO, "cajas": cajas},
                                             clave="estacion")[0], 422)

    def test_pt_es_una_pestana_del_panel(self):
        for ruta in ("/pt", "/pt/"):
            estado, cabeceras, _ = self.llamar("GET", ruta)
            self.assertEqual((estado, cabeceras.get(b"location")), (307, b"/panel/#pt"))
        estado, cabeceras, cuerpo = self.llamar("GET", "/panel/")
        self.assertEqual(estado, 200)
        self.assertIn('data-vista="pt"'.encode(), cuerpo)
        self.assertIn(b'id="pt-codigo"', cuerpo)
        self.assertEqual(cabeceras.get(b"cache-control"), b"no-cache")

    def test_acceso_dice_si_la_clave_abre_el_panel(self):
        _, _, cuerpo = self.llamar("GET", "/pt/api/acceso", clave="estacion")
        self.assertEqual(json.loads(cuerpo), {"panel": False, "registrar": True})
        _, _, cuerpo = self.llamar("GET", "/pt/api/acceso", clave="general")
        self.assertEqual(json.loads(cuerpo), {"panel": True, "registrar": True})
        _, _, cuerpo = self.llamar("GET", "/pt/api/acceso", claves=(None, None))
        self.assertEqual(json.loads(cuerpo), {"panel": True, "registrar": False})


if __name__ == "__main__":
    unittest.main()
