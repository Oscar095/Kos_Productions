"""Genera etiquetas QR y Code128 de una OP (herramienta de consola).

Uso: python labels.py
"""
import math
import os

import barcode
import qrcode
from barcode.writer import ImageWriter

import config
from connekta import consultar_sin_paginacion
from consultas_sql_excel import preparar_op_numeros
from db import columnas_tabla


def cargar_ops():
    """OPs desde Connekta, con las mismas columnas de la tabla op_numeros."""
    df = preparar_op_numeros(consultar_sin_paginacion(config.API_OP_NUMEROS), columnas_tabla("op_numeros"))
    df["docto"] = df["docto"].astype(str)
    return df


def _texto(valor):
    return "" if valor is None else str(valor).strip()


def procesar_op(df, numero_op):
    if numero_op not in df["docto"].values:
        print("No Existe OP. Intente nuevamente.")
        return

    filtro = (df["docto"] == numero_op) & (df["tipo_inv"] == "IN1430K.ex")
    if df.loc[filtro].empty:
        print("La OP no tiene producto terminado (IN1430K.ex).")
        return

    Cantidad_OP = df.loc[filtro, "cantidad"].values[0]
    item = df.loc[filtro, "id_item"].values[0]
    lote = df.loc[filtro, "lote"].values[0]
    ext1 = _texto(df.loc[filtro, "ext1"].values[0])
    ext2 = _texto(df.loc[filtro, "ext2"].values[0])

    Unidad_empaque_caja = int(input("Digite Cantidad por Caja:").strip())
    Unidad_Tira = int(input("Digite Cantidad por tira:").strip())

    Numero_Cajas = math.floor(Cantidad_OP / Unidad_empaque_caja)
    fraccion = Cantidad_OP / Unidad_empaque_caja - Numero_Cajas
    Saldo = round(fraccion * Unidad_empaque_caja)

    print(f"{Numero_Cajas} cajas completas y un saldo de: {Saldo} unidades")

    cadena_codificada = f"{numero_op}|{item}|{lote}|{ext1}|{ext2}|{Unidad_empaque_caja}"
    cadena_codificada_saldo = f"{numero_op}|{item}|{lote}|{ext1}|{ext2}|{Saldo}"

    while True:
        opcion_impresion = input("¿Desea imprimir [T]otalidad o solo el [S]aldo? ").strip().upper()
        if opcion_impresion in ["T", "S"]:
            break
        print("Opción inválida. Escriba 'T' o 'S'.")

    if opcion_impresion == "T":
        qr = qrcode.make(cadena_codificada)
        qr.save(os.path.join("Barcodes", "Qr", "codigo_qr.png"))

        codigo128 = barcode.get('code128', cadena_codificada, writer=ImageWriter())
        codigo128.save(os.path.join("Barcodes", "Code128", "codigo_ean128"))

        qr_saldo = qrcode.make(cadena_codificada_saldo)
        qr_saldo.save(os.path.join("Barcodes", "Qr", "codigo_qr_saldo.png"))

        codigo128_saldo = barcode.get('code128', cadena_codificada_saldo, writer=ImageWriter())
        codigo128_saldo.save(os.path.join("Barcodes", "Code128", "codigo_ean128_saldo"))

    elif opcion_impresion == "S":
        Saldo = int(input("Digite Saldo de la Caja: ").strip())
        cadena_codificada_saldo = f"{numero_op}|{item}|{lote}|{ext1}|{ext2}|{Saldo}"

        qr = qrcode.make(cadena_codificada_saldo)
        qr.save(os.path.join("Barcodes", "Qr", "codigo_qr_saldof.png"))

        codigo128 = barcode.get('code128', cadena_codificada_saldo, writer=ImageWriter())
        codigo128.save(os.path.join("Barcodes", "Code128", "codigo_ean128_saldof"))


def main():
    df = cargar_ops()

    # Crear carpetas si no existen
    os.makedirs("Barcodes/Qr", exist_ok=True)
    os.makedirs("Barcodes/Code128", exist_ok=True)

    # Bucle principal para múltiples OP
    while True:
        opcion = input("¿Desea imprimir otra OP [S][N]? ").strip().upper()
        if opcion == "N":
            break
        elif opcion == "S":
            numero_op = input("Digite la Orden de Produccion: ").strip()
            procesar_op(df, numero_op)
        else:
            print("Opción inválida. Use 'S' o 'N'.")


if __name__ == "__main__":
    main()
