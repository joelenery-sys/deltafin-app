"""Analizador de inflación y poder adquisitivo del Agente Financiero Matemático (Delta Fin).

Principio de diseño: «el cálculo decide y el lenguaje explica».
Convierte un dato de inflación que APORTA el usuario en cifras de poder
adquisitivo: monto equivalente en términos reales y nominales, pérdida o
ganancia de poder adquisitivo y efecto sobre un objetivo en Bs.

Reglas de este módulo:
  * No trae ningún índice ni tasa «oficial» precargada y no consulta internet.
    El dato de inflación es obligatorio y debe declarar su `fuente` y una
    referencia temporal (`fecha` o `periodo`); si falta o es inválida, se rechaza.
  * No lee archivos ni usa el reloj: el resultado depende solo de los datos recibidos.
  * Es descriptivo: no da consejos ni dice qué decisión tomar.

Datos de inflación admitidos (`datos_inflacion`, un diccionario con `tipo`):
  * "variacion_acumulada": `variacion_pct` (% acumulado del período) y, opcional, `meses`.
  * "tasa_periodica": `tasa_pct`, `periodicidad` ("mensual" | "anual") y `periodos`.
  * "serie_indices": `indices` (lista de {"periodo": "AAAA-MM", "valor": > 0}),
    `periodo_inicial` y `periodo_final`.
  En todos: `fuente` (texto) y exactamente una referencia temporal: `fecha`
  ("AAAA-MM-DD") o `periodo` ("AAAA-MM" o "AAAA").
"""

from __future__ import annotations

import copy
import math
import re
from datetime import date, datetime
from typing import Any

from calculos_finanzas import AVISO_EDUCATIVO, MONEDA, EntradaInvalidaError

__all__ = ["analizar_inflacion", "TIPOS_DATO"]

TIPOS_DATO = ("variacion_acumulada", "tasa_periodica", "serie_indices")
PERIODICIDADES = ("mensual", "anual")

_CAMPOS_POR_TIPO = {
    "variacion_acumulada": {"variacion_pct", "meses"},
    "tasa_periodica": {"tasa_pct", "periodicidad", "periodos"},
    "serie_indices": {"indices", "periodo_inicial", "periodo_final"},
}
_CAMPOS_REFERENCIA = {"fuente", "fecha", "periodo"}
_PATRON_FECHA = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_PATRON_PERIODO_REF = re.compile(r"^(\d{4})(?:-(0[1-9]|1[0-2]))?$")     # AAAA o AAAA-MM
_PATRON_PERIODO_MES = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")          # AAAA-MM


# ---------------------------------------------------------------------------
# Validación
# ---------------------------------------------------------------------------

def _numero_finito(nombre: str, valor: Any) -> float:
    """Número real finito (no bool, no NaN, no infinito, no texto)."""
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        raise EntradaInvalidaError(
            f"'{nombre}' debe ser un número, pero se recibió {type(valor).__name__}."
        )
    try:
        numero = float(valor)
    except OverflowError:
        raise EntradaInvalidaError(f"'{nombre}' está fuera del rango permitido.") from None
    if not math.isfinite(numero):
        raise EntradaInvalidaError(f"'{nombre}' debe ser un número finito (no NaN ni infinito).")
    return numero


def _porcentaje_mayor_que_menos_100(nombre: str, valor: Any) -> float:
    """Variación porcentual válida: finita y mayor que -100 % (los precios no pueden valer 0 o menos)."""
    pct = _numero_finito(nombre, valor)
    if pct <= -100:
        raise EntradaInvalidaError(f"'{nombre}' debe ser mayor que -100 (se recibió {pct:g}).")
    return pct


def _fecha_iso(nombre: str, valor: Any) -> str:
    if isinstance(valor, datetime):
        return valor.date().isoformat()
    if isinstance(valor, date):
        return valor.isoformat()
    if isinstance(valor, str) and _PATRON_FECHA.match(valor.strip()):
        try:
            return date.fromisoformat(valor.strip()).isoformat()
        except ValueError:
            pass
    raise EntradaInvalidaError(f"'{nombre}' debe ser una fecha válida 'AAAA-MM-DD' (se recibió {valor!r}).")


def _periodo_referencia(nombre: str, valor: Any) -> str:
    coincide = _PATRON_PERIODO_REF.match(valor.strip()) if isinstance(valor, str) else None
    if not coincide or int(coincide.group(1)) < 1:
        raise EntradaInvalidaError(
            f"'{nombre}' debe tener el formato 'AAAA-MM' o 'AAAA' (se recibió {valor!r})."
        )
    return valor.strip()


def _periodo_mes(nombre: str, valor: Any) -> tuple[int, int]:
    coincide = _PATRON_PERIODO_MES.match(valor.strip()) if isinstance(valor, str) else None
    if not coincide or int(coincide.group(1)) < 1:
        raise EntradaInvalidaError(f"'{nombre}' debe tener el formato 'AAAA-MM' (se recibió {valor!r}).")
    return int(coincide.group(1)), int(coincide.group(2))


def _validar_referencia(datos: dict) -> dict:
    """Exige `fuente` y exactamente una referencia temporal. Nunca se inventan por defecto."""
    fuente = datos.get("fuente")
    if not isinstance(fuente, str) or not fuente.strip():
        raise EntradaInvalidaError(
            "El dato de inflación debe indicar su 'fuente' (texto no vacío): no se aceptan datos sin origen."
        )
    tiene_fecha, tiene_periodo = "fecha" in datos, "periodo" in datos
    if tiene_fecha == tiene_periodo:
        raise EntradaInvalidaError(
            "El dato de inflación debe indicar exactamente una referencia temporal: "
            "'fecha' (AAAA-MM-DD) o 'periodo' (AAAA-MM o AAAA)."
        )
    if tiene_fecha:
        return {"fuente": fuente.strip(), "fecha": _fecha_iso("fecha", datos["fecha"])}
    return {"fuente": fuente.strip(), "periodo": _periodo_referencia("periodo", datos["periodo"])}


def _factor_variacion(datos: dict) -> tuple[float, float | None, str]:
    """(factor de precios, meses del intervalo o None, clave de la fórmula)."""
    v = _porcentaje_mayor_que_menos_100("variacion_pct", datos.get("variacion_pct"))
    meses = None
    if datos.get("meses") is not None:
        meses = _numero_finito("meses", datos["meses"])
        if meses <= 0:
            raise EntradaInvalidaError("'meses' debe ser mayor que 0.")
    return 1 + v / 100, meses, "variacion_acumulada"


def _factor_tasa(datos: dict) -> tuple[float, float | None, str]:
    t = _porcentaje_mayor_que_menos_100("tasa_pct", datos.get("tasa_pct"))
    periodicidad = datos.get("periodicidad")
    if periodicidad not in PERIODICIDADES:
        raise EntradaInvalidaError(f"'periodicidad' debe ser una de {list(PERIODICIDADES)}; se recibió {periodicidad!r}.")
    periodos = _numero_finito("periodos", datos.get("periodos"))
    if periodos <= 0:
        raise EntradaInvalidaError("'periodos' debe ser mayor que 0.")
    try:
        factor = (1 + t / 100) ** periodos
    except OverflowError:
        raise EntradaInvalidaError("Los datos producen un resultado fuera del rango permitido.") from None
    meses = periodos * (12 if periodicidad == "anual" else 1)
    return factor, meses, "tasa_periodica"


def _factor_serie(datos: dict) -> tuple[float, float | None, str]:
    indices = datos.get("indices")
    if not isinstance(indices, (list, tuple)) or len(indices) < 2:
        raise EntradaInvalidaError("'indices' debe ser una lista con al menos 2 elementos.")
    serie: dict[str, float] = {}
    for i, item in enumerate(indices, start=1):
        if not isinstance(item, dict) or set(item) != {"periodo", "valor"}:
            raise EntradaInvalidaError(f"El índice {i} debe ser un diccionario con 'periodo' y 'valor'.")
        _periodo_mes(f"periodo (índice {i})", item["periodo"])
        periodo = item["periodo"].strip()
        valor = _numero_finito(f"valor (índice {i})", item["valor"])
        if valor <= 0:
            raise EntradaInvalidaError(f"'valor' del índice {i} debe ser mayor que 0.")
        if periodo in serie:
            raise EntradaInvalidaError(f"El período '{periodo}' está repetido en 'indices'.")
        serie[periodo] = valor
    extremos = []
    for nombre in ("periodo_inicial", "periodo_final"):
        anio, mes = _periodo_mes(nombre, datos.get(nombre))
        clave = datos[nombre].strip()
        if clave not in serie:
            raise EntradaInvalidaError(f"'{nombre}' ({clave}) no está en 'indices'.")
        extremos.append((anio * 12 + mes, serie[clave]))
    (m0, i0), (m1, i1) = extremos
    if m1 <= m0:
        raise EntradaInvalidaError("'periodo_final' debe ser posterior a 'periodo_inicial'.")
    return i1 / i0, float(m1 - m0), "serie_indices"


_FACTORES = {"variacion_acumulada": _factor_variacion, "tasa_periodica": _factor_tasa,
             "serie_indices": _factor_serie}


def _validar_datos(datos: Any) -> tuple[float, float | None, str, dict, dict]:
    """Valida `datos_inflacion` y devuelve (factor, meses, tipo, referencia, copia normalizada)."""
    if not isinstance(datos, dict):
        raise EntradaInvalidaError("'datos_inflacion' debe ser un diccionario con 'tipo', 'fuente' y la referencia temporal.")
    tipo = datos.get("tipo")
    if tipo not in TIPOS_DATO:
        raise EntradaInvalidaError(f"'tipo' debe ser uno de {list(TIPOS_DATO)}; se recibió {tipo!r}.")
    desconocidas = set(datos) - {"tipo"} - _CAMPOS_REFERENCIA - _CAMPOS_POR_TIPO[tipo]
    if desconocidas:
        raise EntradaInvalidaError(f"'datos_inflacion' tiene claves no permitidas: {sorted(map(str, desconocidas))}.")
    referencia = _validar_referencia(datos)
    factor, meses, clave = _FACTORES[tipo](datos)
    if not math.isfinite(factor) or factor <= 0:
        raise EntradaInvalidaError("Los datos producen un factor de precios fuera del rango permitido.")
    return factor, meses, clave, referencia, {"tipo": tipo, **referencia}


# ---------------------------------------------------------------------------
# Presentación
# ---------------------------------------------------------------------------

def _fmt(x: float) -> str:
    """Formato español: 1.234,56."""
    return f"{x:,.2f}".replace(",", "§").replace(".", ",").replace("§", ".")


def _bs(x: float) -> str:
    return f"{_fmt(x)} {MONEDA}"


def _r2(x: float | None) -> float | None:
    """Redondea a 2 decimales (o devuelve None). Evita el '-0.0'."""
    if x is None:
        return None
    return round(x, 2) + 0.0


def _r6(x: float | None) -> float | None:
    if x is None:
        return None
    return round(x, 6) + 0.0


_FORMULA_FACTOR = {
    "variacion_acumulada": "F = 1 + variacion_pct / 100",
    "tasa_periodica": "F = (1 + tasa_pct / 100) ^ periodos",
    "serie_indices": "F = indice_periodo_final / indice_periodo_inicial",
}


# ---------------------------------------------------------------------------
# Función principal
# ---------------------------------------------------------------------------

def analizar_inflacion(
    monto: float,
    datos_inflacion: dict,
    objetivo: float | None = None,
) -> dict:
    """Describe el efecto de una variación de precios sobre un monto y, opcionalmente, un objetivo.

    Parámetros
    ----------
    monto           : dinero disponible al FINAL del período, en Bs nominales (>= 0).
    datos_inflacion : dato aportado por el usuario con `fuente` y `fecha`/`periodo`
                      (ver el docstring del módulo). No hay valor por defecto: sin
                      dato de inflación no se calcula nada.
    objetivo        : meta en Bs expresada a precios del INICIO del período (> 0), opcional.

    Devuelve un diccionario con `resultado`, `formula`, `unidades`, `supuestos` y `entradas`.

    Lanza EntradaInvalidaError (subclase de ValueError) si falta la fuente o la referencia
    temporal, o si algún dato no es válido.
    """
    m = _numero_finito("monto", monto)
    if m < 0:
        raise EntradaInvalidaError("'monto' no puede ser negativo.")
    meta = None
    if objetivo is not None:
        meta = _numero_finito("objetivo", objetivo)
        if meta <= 0:
            raise EntradaInvalidaError("'objetivo' debe ser mayor que 0.")
    factor, meses, clave_formula, referencia, dato = _validar_datos(datos_inflacion)

    variacion = (factor - 1) * 100
    poder = 1 / factor
    perdida_pct = (1 - poder) * 100                 # positiva = pérdida; negativa = ganancia
    monto_real = m * poder
    monto_nominal_eq = m * factor

    tasa_mensual = tasa_anual = None
    if meses is not None and meses > 0:
        try:
            tasa_mensual = (factor ** (1 / meses) - 1) * 100
            tasa_anual = (factor ** (12 / meses) - 1) * 100
        except OverflowError:
            raise EntradaInvalidaError("Los datos producen un resultado fuera del rango permitido.") from None

    if factor > 1:
        estado = "perdida_de_poder_adquisitivo"
    elif factor < 1:
        estado = "ganancia_de_poder_adquisitivo"
    else:
        estado = "sin_cambio"

    bloque_objetivo = None
    if meta is not None:
        meta_final = meta * factor
        dif_nominal = m - meta_final
        dif_real = monto_real - meta
        bloque_objetivo = {
            "objetivo_a_precios_de_inicio": meta,
            "objetivo_a_precios_de_final": meta_final,
            "variacion_objetivo_bs": meta_final - meta,
            "variacion_objetivo_pct": variacion,
            "diferencia_nominal": dif_nominal,
            "diferencia_real": dif_real,
            "sobrante_nominal": max(dif_nominal, 0.0),
            "faltante_nominal": max(-dif_nominal, 0.0),
            "porcentaje_cubierto": m / meta_final * 100,
        }

    valores = [variacion, poder, perdida_pct, monto_real, monto_nominal_eq, tasa_mensual, tasa_anual,
               *(bloque_objetivo.values() if bloque_objetivo else [])]
    if any(v is not None and not math.isfinite(v) for v in valores):
        raise EntradaInvalidaError("Los datos producen un resultado fuera del rango permitido.")

    # --- Mensaje descriptivo y neutral -------------------------------------
    if estado == "perdida_de_poder_adquisitivo":
        mensaje = (f"Con una variación acumulada de precios de {_fmt(variacion)} %, {_bs(m)} equivalen a "
                   f"{_bs(monto_real)} en poder adquisitivo del inicio del período: una pérdida de poder "
                   f"adquisitivo de {_fmt(perdida_pct)} %.")
    elif estado == "ganancia_de_poder_adquisitivo":
        mensaje = (f"Con una variación acumulada de precios de {_fmt(variacion)} %, {_bs(m)} equivalen a "
                   f"{_bs(monto_real)} en poder adquisitivo del inicio del período: una ganancia de poder "
                   f"adquisitivo de {_fmt(-perdida_pct)} %.")
    else:
        mensaje = (f"Con una variación acumulada de precios de {_fmt(0.0)} %, el poder adquisitivo de "
                   f"{_bs(m)} no cambia.")
    if bloque_objetivo:
        mensaje += (f" Un objetivo de {_bs(meta)} a precios del inicio equivale a "
                    f"{_bs(bloque_objetivo['objetivo_a_precios_de_final'])} a precios del final del período.")

    ref_texto = (f"fecha {referencia['fecha']}" if "fecha" in referencia else f"período {referencia['periodo']}")
    return {
        "resultado": {
            "estado": estado,   # perdida_de_poder_adquisitivo | sin_cambio | ganancia_de_poder_adquisitivo
            "tipo_dato": dato["tipo"],
            "referencia": referencia,
            "variacion_acumulada_pct": _r2(variacion),
            "factor_precios_acumulado": _r6(factor),
            "factor_poder_adquisitivo": _r6(poder),
            "perdida_poder_adquisitivo_pct": _r2(perdida_pct),
            "meses_del_periodo": _r2(meses),
            "tasa_mensual_equivalente_pct": _r2(tasa_mensual),
            "tasa_anual_equivalente_pct": _r2(tasa_anual),
            "monto": {
                "monto_nominal": _r2(m),
                "monto_real_a_precios_de_inicio": _r2(monto_real),
                "monto_nominal_equivalente_al_final": _r2(monto_nominal_eq),
                "perdida_o_ganancia_bs": _r2(m - monto_real),
            },
            "objetivo": None if bloque_objetivo is None else {k: _r2(v) for k, v in bloque_objetivo.items()},
            "mensaje": mensaje,
        },
        "formula": {
            "factor_precios_acumulado": _FORMULA_FACTOR[clave_formula],
            "variacion_acumulada_pct": "variacion = (F - 1) * 100",
            "factor_poder_adquisitivo": "poder = 1 / F",
            "perdida_poder_adquisitivo_pct": "perdida = (1 - 1 / F) * 100 (positiva = pérdida; negativa = ganancia)",
            "monto_real_a_precios_de_inicio": "monto_real = monto / F",
            "monto_nominal_equivalente_al_final": "monto_equivalente = monto * F",
            "perdida_o_ganancia_bs": "perdida_o_ganancia = monto - monto_real (positiva = pérdida)",
            "tasa_mensual_equivalente_pct": "(F ^ (1 / meses) - 1) * 100, solo si se conocen los meses",
            "tasa_anual_equivalente_pct": "(F ^ (12 / meses) - 1) * 100, solo si se conocen los meses",
            "objetivo_a_precios_de_final": "objetivo_final = objetivo * F",
            "diferencia_nominal": "diferencia_nominal = monto - objetivo_final (positiva = sobrante)",
            "diferencia_real": "diferencia_real = monto_real - objetivo",
            "porcentaje_cubierto": "100 * monto / objetivo_final",
        },
        "unidades": {
            "variacion_acumulada_pct": "% del período",
            "factor_precios_acumulado": "factor (sin unidad)",
            "factor_poder_adquisitivo": "factor (sin unidad)",
            "perdida_poder_adquisitivo_pct": "% del poder adquisitivo inicial",
            "meses_del_periodo": "meses",
            "tasa_mensual_equivalente_pct": "% por mes",
            "tasa_anual_equivalente_pct": "% por año",
            "monto_nominal": MONEDA,
            "monto_real_a_precios_de_inicio": f"{MONEDA} de inicio del período",
            "monto_nominal_equivalente_al_final": f"{MONEDA} de final del período",
            "perdida_o_ganancia_bs": f"{MONEDA} de inicio del período",
            "objetivo_a_precios_de_inicio": f"{MONEDA} de inicio del período",
            "objetivo_a_precios_de_final": f"{MONEDA} de final del período",
            "variacion_objetivo_bs": MONEDA,
            "diferencia_nominal": MONEDA,
            "diferencia_real": f"{MONEDA} de inicio del período",
            "porcentaje_cubierto": "% del objetivo a precios de final",
        },
        "supuestos": [
            f"El dato de inflación lo aportó el usuario; fuente declarada: «{referencia['fuente']}», "
            f"referencia: {ref_texto}. No se verificó con ninguna fuente externa ni se consultó internet.",
            "La variación de precios se aplica al total del período; no se modela su distribución mes a mes.",
            "Se usa una variación general de precios; la de un bien o servicio concreto puede ser distinta.",
            "El monto se entiende disponible al final del período y el objetivo se expresa a precios del inicio; "
            "se supone que el precio del objetivo sigue la misma variación general.",
            "No se proyecta inflación futura: solo se usan los datos recibidos.",
            *(["La tasa periódica se compone a lo largo de los períodos indicados."]
              if dato["tipo"] == "tasa_periodica" else []),
            *(["La variación se obtiene del cociente entre los índices de los períodos inicial y final de la serie."]
              if dato["tipo"] == "serie_indices" else []),
            AVISO_EDUCATIVO,
        ],
        "entradas": {
            "monto": m,
            "objetivo": meta,
            "datos_inflacion": {**copy.deepcopy({k: v for k, v in datos_inflacion.items()
                                                 if k not in _CAMPOS_REFERENCIA}), **referencia},
        },
    }


if __name__ == "__main__":
    # Demostración con un dato ILUSTRATIVO (no es un índice oficial).
    import json

    ejemplo = analizar_inflacion(
        1000,
        {"tipo": "variacion_acumulada", "variacion_pct": 10, "meses": 12,
         "fuente": "dato ilustrativo de demostración", "periodo": "2026-11"},
        objetivo=4000,
    )
    print(json.dumps(ejemplo, ensure_ascii=False, indent=2))
