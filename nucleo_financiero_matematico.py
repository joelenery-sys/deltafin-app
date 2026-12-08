"""Núcleo financiero matemático puro de DELTA FIN.

Principio rector: «el cálculo decide y el lenguaje explica».
Este módulo solo transforma entradas explícitas en resultados reproducibles.
No accede a red, proveedores de IA, archivos ni bases de datos.
"""
from __future__ import annotations

import math
from typing import Any, Iterable

MONEDA = "Bs"
AVISO_EDUCATIVO = (
    "Esta es una herramienta educativa y de apoyo; el resultado es una "
    "estimación y no es asesoría financiera."
)


class EntradaInvalidaError(ValueError):
    """Entrada fuera de tipo, rango o dominio matemático permitido."""


def _numero(nombre: str, valor: Any, *, minimo: float | None = None,
            maximo: float | None = None, estricto_minimo: bool = False,
            estricto_maximo: bool = False) -> float:
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        raise EntradaInvalidaError(f"'{nombre}' debe ser un número real (bool no está permitido).")
    try:
        finito = math.isfinite(valor)
    except (TypeError, OverflowError):
        finito = False
    if not finito:
        raise EntradaInvalidaError(f"'{nombre}' debe ser finito; no se admite NaN ni infinito.")
    x = float(valor)
    if minimo is not None and (x <= minimo if estricto_minimo else x < minimo):
        op = ">" if estricto_minimo else ">="
        raise EntradaInvalidaError(f"'{nombre}' debe ser {op} {minimo}.")
    if maximo is not None and (x >= maximo if estricto_maximo else x > maximo):
        op = "<" if estricto_maximo else "<="
        raise EntradaInvalidaError(f"'{nombre}' debe ser {op} {maximo}.")
    return x


def _entero(nombre: str, valor: Any, *, minimo: int = 0) -> int:
    if isinstance(valor, bool) or not isinstance(valor, int):
        raise EntradaInvalidaError(f"'{nombre}' debe ser un entero (bool no está permitido).")
    if valor < minimo:
        raise EntradaInvalidaError(f"'{nombre}' debe ser >= {minimo}.")
    return valor


def _techo(x: float) -> int:
    """Redondeo hacia arriba tolerante al ruido de coma flotante (p. ej. 3.0000000000000004 -> 3)."""
    return math.ceil(round(x, 9))


def _r(x: float | None, decimales: int = 2) -> float | None:
    if x is None:
        return None
    if not math.isfinite(x):
        raise EntradaInvalidaError("El cálculo produjo un valor no finito; revise las entradas.")
    y = round(x, decimales)
    return 0.0 if y == 0 else y


def _salida(nombre: str, entradas: dict, resultado: dict, formula: dict,
            unidades: dict, supuestos: list[str]) -> dict:
    return {
        "entradas": entradas,
        "resultado": resultado,
        "formula": formula,
        "unidades": unidades,
        "supuestos": [*supuestos, AVISO_EDUCATIVO],
        "auditoria": {"modulo": "nucleo_financiero_matematico", "funcion": nombre,
                      "determinista": True, "usa_red": False, "usa_ia": False,
                      "lee_archivos": False, "usa_base_de_datos": False,
                      "resultado_finito": True},
    }


def gasto_acumulado(gastos: Iterable[float]) -> dict:
    """Suma una secuencia de gastos no negativos; no muta la secuencia recibida."""
    if isinstance(gastos, (str, bytes, dict)) or not isinstance(gastos, (list, tuple)):
        raise EntradaInvalidaError("'gastos' debe ser una lista o tupla de números.")
    valores = [_numero(f"gastos[{i}]", v, minimo=0) for i, v in enumerate(gastos)]
    try:
        total = math.fsum(valores)
    except OverflowError:
        raise EntradaInvalidaError("La suma de gastos excede el rango numérico permitido.") from None
    total = _r(total)
    return _salida("gasto_acumulado", {"gastos": valores}, {"total": total},
                   {"total": "G_acumulado = Σ gasto_i"}, {"total": MONEDA},
                   ["Cada elemento representa un gasto del mismo periodo y moneda.",
                    "La suma no comprueba duplicados ni la veracidad de los datos."])


def dia_agotamiento(saldo_disponible: float, gasto_diario: float, dia_actual: int = 1) -> dict:
    """Estima el día entero en que se consume el saldo a ritmo diario constante.

    Casos (el orden importa):
      * ``saldo_disponible == 0``: el saldo ya está agotado. ``dias_hasta_agotamiento = 0`` y
        ``dia_estimado_agotamiento = dia_actual``, incluso si ``gasto_diario == 0``.
      * ``saldo_disponible > 0`` y ``gasto_diario == 0``: no hay consumo, el saldo no se agota;
        ambos resultados son ``None``.
      * ``saldo_disponible > 0`` y ``gasto_diario > 0``: ``dias = ceil(saldo / gasto)`` y
        ``dia_estimado = dia_actual + dias - 1`` (el día actual cuenta como el primer día de consumo).
    """
    saldo = _numero("saldo_disponible", saldo_disponible, minimo=0)
    ritmo = _numero("gasto_diario", gasto_diario, minimo=0)
    dia = _entero("dia_actual", dia_actual, minimo=1)
    if saldo == 0:
        dias = 0
        estimado = dia
    elif ritmo == 0:
        dias = None
        estimado = None
    else:
        alcance = saldo / ritmo
        if not math.isfinite(alcance):
            raise EntradaInvalidaError("El plazo de agotamiento excede el rango numérico permitido.")
        dias = _techo(alcance)
        estimado = dia + dias - 1
    return _salida("dia_agotamiento", {"saldo_disponible": _r(saldo),
                   "gasto_diario": _r(ritmo), "dia_actual": dia},
                   {"dias_hasta_agotamiento": dias, "dia_estimado_agotamiento": estimado},
                   {"dias_hasta_agotamiento": "n = ceil(saldo_disponible / gasto_diario); "
                                              "n = 0 si saldo_disponible = 0; sin valor (None) si gasto_diario = 0 y saldo_disponible > 0",
                    "dia_estimado_agotamiento": "D = dia_actual + ceil(saldo_disponible / gasto_diario) - 1; "
                                                "D = dia_actual si saldo_disponible = 0; sin valor (None) si gasto_diario = 0 y saldo_disponible > 0"},
                   {"saldo_disponible": MONEDA, "gasto_diario": f"{MONEDA}/día",
                    "dias_hasta_agotamiento": "días", "dia_estimado_agotamiento": "día calendario"},
                   ["El gasto diario permanece constante.",
                    "No se consideran ingresos adicionales ni variaciones del gasto.",
                    "Si saldo_disponible = 0, el saldo ya está agotado: 0 días hasta el agotamiento y el día "
                    "estimado es dia_actual (aunque gasto_diario sea 0).",
                    "Si saldo_disponible > 0 y gasto_diario = 0, no hay consumo: no existe día de agotamiento (None).",
                    "El día actual cuenta como el primer día de consumo; el plazo se redondea hacia arriba a días enteros."])


def ganancia_optima(precio_venta: float, costo_variable_unitario: float,
                    costos_fijos: float, unidades: float) -> dict:
    """Calcula utilidad operativa para el volumen indicado (no optimiza demanda)."""
    p = _numero("precio_venta", precio_venta, minimo=0, estricto_minimo=True)
    cv = _numero("costo_variable_unitario", costo_variable_unitario, minimo=0)
    cf = _numero("costos_fijos", costos_fijos, minimo=0)
    q = _numero("unidades", unidades, minimo=0)
    ingresos, variables = p * q, cv * q
    utilidad = ingresos - variables - cf
    if not all(math.isfinite(x) for x in (ingresos, variables, utilidad)):
        raise EntradaInvalidaError("El resultado excede el rango numérico permitido.")
    return _salida("ganancia_optima", {"precio_venta": _r(p), "costo_variable_unitario": _r(cv),
                   "costos_fijos": _r(cf), "unidades": _r(q)},
                   {"ingresos": _r(ingresos), "costos_variables": _r(variables),
                    "ganancia_operativa": _r(utilidad)},
                   {"ganancia_operativa": "G = (precio_venta - costo_variable_unitario) * unidades - costos_fijos"},
                   {"precio_venta": f"{MONEDA}/unidad", "costos_fijos": MONEDA,
                    "ganancia_operativa": MONEDA, "unidades": "unidades"},
                   ["Precio y costo variable unitarios son constantes.",
                    "El volumen es una entrada; sin una función de demanda no se determina un óptimo matemático."])


def precio_optimo(costo_unitario: float, margen_deseado_pct: float) -> dict:
    """Precio compatible con un margen bruto sobre el PRECIO (no un recargo sobre el costo).

    Modelo: ``margen = (P - C) / P``, de donde ``P = C / (1 - margen_pct / 100)``.
    Ejemplo: con C = 60 y margen de 25 %, P = 80 (el recargo equivalente sobre el costo sería 33,33 %).
    ``margen_deseado_pct`` debe estar en [0, 100); con 100 % el precio sería infinito.
    """
    costo = _numero("costo_unitario", costo_unitario, minimo=0, estricto_minimo=True)
    margen = _numero("margen_deseado_pct", margen_deseado_pct, minimo=0, maximo=100,
                     estricto_maximo=True)
    precio = costo / (1 - margen / 100)
    return _salida("precio_optimo", {"costo_unitario": _r(costo), "margen_deseado_pct": _r(margen)},
                   {"precio_calculado": _r(precio), "ganancia_unitaria": _r(precio - costo)},
                   {"precio_calculado": "P = C / (1 - margen_pct / 100)",
                    "ganancia_unitaria": "G_u = P - C"},
                   {"costo_unitario": f"{MONEDA}/unidad", "precio_calculado": f"{MONEDA}/unidad",
                    "ganancia_unitaria": f"{MONEDA}/unidad", "margen_deseado_pct": "% del precio"},
                   ["Modelo de margen bruto sobre precio: margen = (precio - costo) / precio; "
                    "no es un recargo (markup) sobre el costo.",
                    "La fórmula es P = C / (1 - margen_pct / 100).",
                    "No se incluyen impuestos, comisiones ni descuentos no incorporados al costo."])


def ahorro_futuro(aporte_periodico: float, tasa_periodica_pct: float, periodos: int) -> dict:
    """Valor futuro de aportes iguales al final de cada periodo (anualidad ordinaria)."""
    aporte = _numero("aporte_periodico", aporte_periodico, minimo=0)
    tasa = _numero("tasa_periodica_pct", tasa_periodica_pct, minimo=-100, estricto_minimo=True)
    n = _entero("periodos", periodos, minimo=0)
    r = tasa / 100
    if n == 0 or aporte == 0:
        futuro = 0.0
    elif r == 0:
        futuro = aporte * n
    else:
        try:
            futuro = aporte * (((1 + r) ** n - 1) / r)
        except OverflowError:
            raise EntradaInvalidaError("El ahorro futuro excede el rango numérico permitido.") from None
    if not math.isfinite(futuro):
        raise EntradaInvalidaError("El ahorro futuro excede el rango numérico permitido.")
    return _salida("ahorro_futuro", {"aporte_periodico": _r(aporte),
                   "tasa_periodica_pct": _r(tasa), "periodos": n},
                   {"valor_futuro": _r(futuro)},
                   {"valor_futuro": "VF = A * (((1 + i)^n - 1) / i); si i = 0, VF = A * n"},
                   {"aporte_periodico": f"{MONEDA}/periodo", "valor_futuro": MONEDA,
                    "tasa_periodica_pct": "% por periodo", "periodos": "periodos"},
                   ["Los aportes se realizan al final de cada periodo.",
                    "La tasa es constante y se capitaliza una vez por periodo.",
                    "No se incluyen comisiones, impuestos ni inflación."])


def tasa_real(tasa_nominal_pct: float, inflacion_pct: float) -> dict:
    """Calcula tasa real exacta mediante la ecuación de Fisher."""
    nominal = _numero("tasa_nominal_pct", tasa_nominal_pct, minimo=-100, estricto_minimo=True)
    inflacion = _numero("inflacion_pct", inflacion_pct, minimo=-100, estricto_minimo=True)
    real = ((1 + nominal / 100) / (1 + inflacion / 100) - 1) * 100
    return _salida("tasa_real", {"tasa_nominal_pct": _r(nominal), "inflacion_pct": _r(inflacion)},
                   {"tasa_real_pct": _r(real)},
                   {"tasa_real_pct": "r_real = ((1 + r_nominal) / (1 + inflación) - 1) * 100"},
                   {"tasa_nominal_pct": "% por periodo", "inflacion_pct": "% por periodo",
                    "tasa_real_pct": "% por periodo"},
                   ["Tasa nominal e inflación corresponden al mismo periodo.",
                    "Se aplica la relación exacta de Fisher, no la aproximación por resta."])


def plazo_deuda(monto: float, tasa_periodica_pct: float, cuota_periodica: float) -> dict:
    """Calcula periodos para amortizar una deuda con cuota fija al final del periodo."""
    principal = _numero("monto", monto, minimo=0, estricto_minimo=True)
    tasa = _numero("tasa_periodica_pct", tasa_periodica_pct, minimo=-100, estricto_minimo=True)
    cuota = _numero("cuota_periodica", cuota_periodica, minimo=0, estricto_minimo=True)
    r = tasa / 100
    if r == 0:
        alcance = principal / cuota
        if not math.isfinite(alcance):
            raise EntradaInvalidaError("El plazo de deuda excede el rango numérico permitido.")
        periodos = _techo(alcance)
        estado = "amortizable"
    elif r < 0:
        raise EntradaInvalidaError("'tasa_periodica_pct' no puede ser negativa para este modelo de deuda.")
    elif cuota <= principal * r:
        periodos, estado = None, "cuota_insuficiente"
    else:
        periodos = _techo(-math.log1p(-(principal * r / cuota)) / math.log1p(r))
        estado = "amortizable"
    return _salida("plazo_deuda", {"monto": _r(principal), "tasa_periodica_pct": _r(tasa),
                   "cuota_periodica": _r(cuota)},
                   {"periodos_estimados": periodos, "estado": estado},
                   {"periodos_estimados": "n = -ln(1 - M*i/C) / ln(1+i); si i = 0, n = M/C"},
                   {"monto": MONEDA, "cuota_periodica": f"{MONEDA}/periodo",
                    "tasa_periodica_pct": "% por periodo", "periodos_estimados": "periodos enteros"},
                   ["La cuota se paga al final de cada periodo.",
                    "La tasa permanece constante y no existen cargos adicionales.",
                    "El plazo se redondea hacia arriba al siguiente periodo entero (con tolerancia de coma flotante).",
                    "Si la cuota no supera el interés de un periodo (cuota <= monto * tasa), la deuda no se amortiza."])


def punto_equilibrio(precio_venta: float, costo_variable_unitario: float,
                     costos_fijos: float) -> dict:
    """Punto de equilibrio de un producto con costos lineales por unidad."""
    precio = _numero("precio_venta", precio_venta, minimo=0, estricto_minimo=True)
    cv = _numero("costo_variable_unitario", costo_variable_unitario, minimo=0)
    cf = _numero("costos_fijos", costos_fijos, minimo=0)
    mc = precio - cv
    if mc <= 0:
        unidades, ingresos, estado = None, None, "no_alcanzable"
    elif cf == 0:
        unidades, ingresos, estado = 0.0, 0.0, "sin_costos_fijos"
    else:
        unidades = cf / mc
        ingresos = unidades * precio
        estado = "alcanzable"
    return _salida("punto_equilibrio", {"precio_venta": _r(precio),
                   "costo_variable_unitario": _r(cv), "costos_fijos": _r(cf)},
                   {"margen_contribucion_unitario": _r(mc), "estado": estado,
                    "unidades_equilibrio": _r(unidades), "unidades_enteras": None if unidades is None else _techo(unidades),
                    "ingresos_equilibrio": _r(ingresos)},
                   {"margen_contribucion_unitario": "MC_u = P - CV_u",
                    "unidades_equilibrio": "Q_eq = CF / MC_u (solo si MC_u > 0)",
                    "ingresos_equilibrio": "I_eq = Q_eq * P"},
                   {"precio_venta": f"{MONEDA}/unidad", "costo_variable_unitario": f"{MONEDA}/unidad",
                    "costos_fijos": MONEDA, "unidades_equilibrio": "unidades",
                    "ingresos_equilibrio": MONEDA},
                   ["Precio y costo variable unitarios son constantes.",
                    "Costos fijos corresponden al mismo periodo del volumen de ventas.",
                    "Si el margen de contribución es cero o negativo, no existe equilibrio finito."])


__all__ = ["MONEDA", "AVISO_EDUCATIVO", "EntradaInvalidaError", "gasto_acumulado",
           "dia_agotamiento", "ganancia_optima", "precio_optimo", "ahorro_futuro",
           "tasa_real", "plazo_deuda", "punto_equilibrio"]
