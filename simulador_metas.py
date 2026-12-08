"""Simulador de metas y compras del Agente Financiero Matemático (Delta Fin).

Principio de diseño: «el cálculo decide y el lenguaje explica».
Todo número sale de las funciones de este archivo; los textos solo describen.

Compara escenarios de aporte mensual hacia una meta (por ejemplo, reunir
4.000 Bs para una compra). Es un motor determinista y puro: no usa internet,
no lee archivos, no guarda nada y no inventa cifras (trabaja solo con lo que
recibe). Es descriptivo y neutral: muestra qué resulta de cada escenario, sin
recomendar ninguno.

Cada escenario indica su aporte de UNA de estas dos formas:
  * `aporte_mensual`: aporte directo en Bs/mes (puede ser 0 o negativo).
  * `variacion_gasto_mensual`: cambio del gasto mensual en Bs/mes respecto al
    `excedente_mensual` disponible (positivo = se gasta más, negativo = se
    gasta menos): aporte = excedente_mensual - variacion_gasto_mensual.
"""

from __future__ import annotations

import math
from typing import Any

from calculos_finanzas import AVISO_EDUCATIVO, MONEDA, EntradaInvalidaError

__all__ = ["simular_metas", "MAX_HORIZONTE_MESES"]

MAX_HORIZONTE_MESES = 1200            # 100 años: tope razonable del horizonte de comparación
_MAX_MESES_ESTIMADOS = 10_000_000     # evita desbordes con aportes positivos diminutos
_DECIMALES_MESES = 9                  # tolerancia de coma flotante al redondear hacia arriba
_CLAVES_ESCENARIO = frozenset({"nombre", "aporte_mensual", "variacion_gasto_mensual"})


# ---------------------------------------------------------------------------
# Validación de entradas
# ---------------------------------------------------------------------------

def _numero_finito(nombre: str, valor: Any) -> float:
    """Número real finito (rechaza bool, NaN, infinito y cualquier tipo no numérico)."""
    # bool es subclase de int en Python: se rechaza explícitamente.
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        raise EntradaInvalidaError(f"'{nombre}' debe ser un número, pero se recibió {valor!r}.")
    if not math.isfinite(valor):
        raise EntradaInvalidaError(f"'{nombre}' debe ser un número finito (no NaN ni infinito).")
    return float(valor)


def _validar_escenario(i: int, esc: Any, excedente: float | None, nombres: set[str]) -> dict:
    """Valida un escenario y devuelve su forma normalizada (no modifica el original)."""
    if not isinstance(esc, dict):
        raise EntradaInvalidaError(f"El escenario #{i} debe ser un diccionario; se recibió {esc!r}.")
    desconocidas = set(esc) - _CLAVES_ESCENARIO
    if desconocidas:
        raise EntradaInvalidaError(
            f"El escenario #{i} tiene claves desconocidas: {sorted(map(str, desconocidas))}. "
            f"Permitidas: {sorted(_CLAVES_ESCENARIO)}."
        )
    nombre = esc.get("nombre")
    if not isinstance(nombre, str) or not nombre.strip():
        raise EntradaInvalidaError(f"El escenario #{i} necesita un 'nombre' de texto no vacío.")
    nombre = nombre.strip()
    if nombre in nombres:
        raise EntradaInvalidaError(f"El nombre de escenario {nombre!r} está repetido.")
    nombres.add(nombre)

    tiene_aporte = "aporte_mensual" in esc
    tiene_variacion = "variacion_gasto_mensual" in esc
    if tiene_aporte == tiene_variacion:
        raise EntradaInvalidaError(
            f"El escenario {nombre!r} debe indicar exactamente una de: "
            "'aporte_mensual' o 'variacion_gasto_mensual'."
        )

    if tiene_aporte:
        aporte = _numero_finito(f"aporte_mensual ({nombre})", esc["aporte_mensual"])
        return {"nombre": nombre, "aporte": aporte, "origen": "indicado: aporte_mensual",
                "entrada": {"nombre": nombre, "aporte_mensual": aporte}}

    if excedente is None:
        raise EntradaInvalidaError(
            f"El escenario {nombre!r} usa 'variacion_gasto_mensual', que requiere indicar 'excedente_mensual'."
        )
    variacion = _numero_finito(f"variacion_gasto_mensual ({nombre})", esc["variacion_gasto_mensual"])
    aporte = excedente - variacion
    if not math.isfinite(aporte):
        raise EntradaInvalidaError(f"El aporte del escenario {nombre!r} queda fuera de rango.")
    return {"nombre": nombre, "aporte": aporte,
            "origen": "calculado: excedente_mensual - variacion_gasto_mensual",
            "entrada": {"nombre": nombre, "variacion_gasto_mensual": variacion}}


def _validar_entradas(meta: Any, escenarios: Any, saldo_inicial: Any, excedente_mensual: Any,
                      horizonte_meses: Any) -> tuple[float, list[dict], float, float | None, int]:
    meta_f = _numero_finito("meta", meta)
    if meta_f <= 0:
        raise EntradaInvalidaError("'meta' debe ser mayor que 0.")

    saldo = _numero_finito("saldo_inicial", saldo_inicial)
    if saldo < 0:
        raise EntradaInvalidaError("'saldo_inicial' no puede ser negativo.")

    excedente: float | None = None
    if excedente_mensual is not None:
        excedente = _numero_finito("excedente_mensual", excedente_mensual)
        if excedente < 0:
            raise EntradaInvalidaError("'excedente_mensual' no puede ser negativo.")

    if isinstance(horizonte_meses, bool) or not isinstance(horizonte_meses, int):
        raise EntradaInvalidaError(f"'horizonte_meses' debe ser un número entero; se recibió {horizonte_meses!r}.")
    if not 1 <= horizonte_meses <= MAX_HORIZONTE_MESES:
        raise EntradaInvalidaError(
            f"'horizonte_meses' debe estar entre 1 y {MAX_HORIZONTE_MESES} (se recibió {horizonte_meses})."
        )

    if not isinstance(escenarios, (list, tuple)) or not escenarios:
        raise EntradaInvalidaError("'escenarios' debe ser una lista (o tupla) con al menos un escenario.")
    nombres: set[str] = set()
    normalizados = [_validar_escenario(i, e, excedente, nombres) for i, e in enumerate(escenarios, start=1)]
    return meta_f, normalizados, saldo, excedente, horizonte_meses


# ---------------------------------------------------------------------------
# Utilidades de presentación
# ---------------------------------------------------------------------------

def _fmt(x: float) -> str:
    """Formato español 1.234,56 (solo para los mensajes)."""
    return f"{x:,.2f}".replace(",", "§").replace(".", ",").replace("§", ".")


def _r2(x: float | None) -> float | None:
    """Redondea a 2 decimales (o devuelve None). Evita el '-0.0'."""
    return None if x is None else round(x, 2) + 0.0


def _verificar_finito(valor: float, nombre: str) -> float:
    if not math.isfinite(valor):
        raise EntradaInvalidaError(f"El valor calculado de '{nombre}' queda fuera de rango; revise los montos.")
    return valor


# ---------------------------------------------------------------------------
# Cálculo de un escenario (función pura)
# ---------------------------------------------------------------------------

def _simular_escenario(esc: dict, meta: float, saldo: float, horizonte: int) -> dict:
    aporte = esc["aporte"]
    faltante = max(meta - saldo, 0.0)

    meses_exactos: float | None
    meses: int | None
    if faltante == 0:
        estado, meses_exactos, meses = "meta_ya_alcanzada", 0.0, 0
    elif aporte <= 0:
        # Con aporte <= 0 el saldo no crece: la meta no se alcanza (no se divide por 0 ni por negativos).
        estado, meses_exactos, meses = "sin_avance", None, None
    else:
        estado = "alcanzable"
        meses_exactos = _verificar_finito(faltante / aporte, "meses_exactos")
        if meses_exactos > _MAX_MESES_ESTIMADOS:
            raise EntradaInvalidaError(
                f"Con el aporte del escenario {esc['nombre']!r} la meta tardaría más de "
                f"{_MAX_MESES_ESTIMADOS:,} meses; revise el monto."
            )
        meses = math.ceil(round(meses_exactos, _DECIMALES_MESES))   # meses completos

    total_horizonte = _verificar_finito(saldo + aporte * horizonte, "total_acumulado_horizonte")
    dif_horizonte = total_horizonte - meta

    total_alcanzar: float | None = None
    sobrante_alcanzar: float | None = None
    if meses is not None:
        total_alcanzar = _verificar_finito(saldo + aporte * meses, "total_al_alcanzar")
        sobrante_alcanzar = max(total_alcanzar - meta, 0.0)

    return {
        "nombre": esc["nombre"],
        "aporte_mensual": _r2(aporte),
        "origen_aporte": esc["origen"],
        "estado": estado,   # meta_ya_alcanzada | alcanzable | sin_avance
        "meses_exactos": _r2(meses_exactos),
        "meses_estimados": meses,
        "alcanza_en_horizonte": meses is not None and meses <= horizonte,
        "total_acumulado_horizonte": _r2(total_horizonte),
        "diferencia_vs_meta_horizonte": _r2(dif_horizonte),
        "sobrante_horizonte": _r2(max(dif_horizonte, 0.0)),
        "faltante_horizonte": _r2(max(-dif_horizonte, 0.0)),
        "total_al_alcanzar": _r2(total_alcanzar),
        "sobrante_al_alcanzar": _r2(sobrante_alcanzar),
    }


def _describir(r: dict) -> str:
    """Frase neutral y descriptiva de un escenario (sin recomendaciones)."""
    aporte = f"aporte {_fmt(r['aporte_mensual'])} {MONEDA}/mes"
    if r["estado"] == "meta_ya_alcanzada":
        return f"{r['nombre']}: {aporte}; la meta ya está cubierta con el saldo inicial"
    if r["estado"] == "sin_avance":
        return f"{r['nombre']}: {aporte}; con ese aporte el saldo no crece y la meta no se alcanza"
    return f"{r['nombre']}: {aporte}; {r['meses_estimados']} mes(es) estimados"


# ---------------------------------------------------------------------------
# Función principal
# ---------------------------------------------------------------------------

def simular_metas(
    meta: float,
    escenarios: list[dict],
    *,
    saldo_inicial: float = 0.0,
    excedente_mensual: float | None = None,
    horizonte_meses: int = 12,
) -> dict:
    """Compara escenarios de aporte mensual para alcanzar una meta en Bs.

    Parámetros
    ----------
    meta              : objetivo en Bs (> 0), p. ej. 4000.
    escenarios        : lista de dicts con `nombre` (único) y UNA de las claves
                        `aporte_mensual` (Bs/mes, admite 0 o negativos) o
                        `variacion_gasto_mensual` (Bs/mes; requiere `excedente_mensual`).
    saldo_inicial     : dinero ya reunido para la meta (>= 0; por defecto 0).
    excedente_mensual : excedente mensual disponible (>= 0), base de las variaciones de gasto.
    horizonte_meses   : meses (1 a 1200) usados para comparar el total acumulado (por defecto 12).

    Devuelve un diccionario con las claves:
    `resultado` (escenarios, comparación y mensaje descriptivo), `formula`,
    `unidades`, `supuestos` (incluye AVISO_EDUCATIVO) y `entradas`.

    Casos límite: con aporte <= 0 y meta pendiente, el estado es `sin_avance` y
    `meses_estimados` es None; si `saldo_inicial >= meta`, `meses_estimados` es 0.
    Una `meta` <= 0 se rechaza.

    Lanza EntradaInvalidaError (subclase de ValueError) si hay datos inválidos.
    """
    meta_f, esc_norm, saldo, excedente, horizonte = _validar_entradas(
        meta, escenarios, saldo_inicial, excedente_mensual, horizonte_meses
    )

    resultados = [_simular_escenario(e, meta_f, saldo, horizonte) for e in esc_norm]

    # Comparación descriptiva: el primer escenario es solo el punto de referencia (no un "óptimo").
    ref = resultados[0]
    diferencias = []
    for r in resultados[1:]:
        ambos = r["meses_estimados"] is not None and ref["meses_estimados"] is not None
        diferencias.append({
            "nombre": r["nombre"],
            "delta_aporte_mensual": _r2(r["aporte_mensual"] - ref["aporte_mensual"]),
            "delta_meses": (r["meses_estimados"] - ref["meses_estimados"]) if ambos else None,
            "delta_total_horizonte": _r2(r["total_acumulado_horizonte"] - ref["total_acumulado_horizonte"]),
        })
    orden = sorted(range(len(resultados)),
                   key=lambda k: (resultados[k]["meses_estimados"] is None,
                                  resultados[k]["meses_estimados"] or 0, k))

    mensaje = (
        f"Meta de {_fmt(meta_f)} {MONEDA} con saldo inicial de {_fmt(saldo)} {MONEDA}. "
        + "; ".join(_describir(r) for r in resultados)
        + ". La comparación es descriptiva y no constituye una recomendación."
    )

    return {
        "resultado": {
            "meta": _r2(meta_f),
            "saldo_inicial": _r2(saldo),
            "faltante_inicial": _r2(max(meta_f - saldo, 0.0)),
            "horizonte_meses": horizonte,
            "escenarios": resultados,
            "comparacion": {
                "referencia": ref["nombre"],
                "criterio_referencia": "primer escenario de la lista (solo para comparar; no es una recomendación)",
                "orden_por_meses": [resultados[k]["nombre"] for k in orden],
                "diferencias": diferencias,
            },
            "mensaje": mensaje,
        },
        "formula": {
            "faltante_inicial": "faltante_inicial = max(meta - saldo_inicial, 0)",
            "aporte_mensual": "aporte = aporte_mensual indicado; o aporte = excedente_mensual - variacion_gasto_mensual",
            "meses_exactos": "meses_exactos = faltante_inicial / aporte (solo si aporte > 0 y faltante_inicial > 0)",
            "meses_estimados": "meses_estimados = ceil(meses_exactos); 0 si faltante_inicial = 0; sin valor si aporte <= 0",
            "total_acumulado_horizonte": "total = saldo_inicial + aporte * horizonte_meses",
            "diferencia_vs_meta_horizonte": "diferencia = total_acumulado_horizonte - meta (>= 0: sobrante; < 0: faltante)",
            "total_al_alcanzar": "total_al_alcanzar = saldo_inicial + aporte * meses_estimados",
            "sobrante_al_alcanzar": "sobrante = max(total_al_alcanzar - meta, 0)",
        },
        "unidades": {
            "meta": MONEDA,
            "saldo_inicial": MONEDA,
            "faltante_inicial": MONEDA,
            "aporte_mensual": f"{MONEDA}/mes",
            "variacion_gasto_mensual": f"{MONEDA}/mes",
            "excedente_mensual": f"{MONEDA}/mes",
            "meses_exactos": "meses (admite decimales)",
            "meses_estimados": "meses (enteros, redondeados hacia arriba)",
            "horizonte_meses": "meses",
            "total_acumulado_horizonte": MONEDA,
            "diferencia_vs_meta_horizonte": MONEDA,
            "total_al_alcanzar": MONEDA,
            "sobrante_al_alcanzar": MONEDA,
        },
        "supuestos": [
            "El aporte mensual de cada escenario se mantiene constante todos los meses.",
            "No se consideran intereses, rendimientos, inflación ni cambios en el precio de la meta.",
            "No hay ingresos ni gastos extraordinarios distintos del aporte indicado.",
            "Los meses se cuentan completos: el resultado se redondea hacia arriba (tolerancia de 1e-9 meses).",
            "No se impone un piso de 0 al total acumulado: un aporte negativo puede dejar un total menor que el saldo inicial.",
            f"El total acumulado se compara a {horizonte} mes(es) (horizonte indicado o por defecto).",
            "La comparación es descriptiva: el primer escenario solo sirve de referencia y no se recomienda ninguno.",
            "Los datos los ingresó el usuario y no se verificaron con ninguna fuente externa.",
            AVISO_EDUCATIVO,
        ],
        "entradas": {
            "meta": meta_f,
            "saldo_inicial": saldo,
            "excedente_mensual": excedente,
            "horizonte_meses": horizonte,
            "escenarios": [e["entrada"] for e in esc_norm],
        },
    }


if __name__ == "__main__":
    # Demostración rápida (datos ilustrativos).
    import json

    ejemplo = simular_metas(
        4000,
        [{"nombre": "Escenario A", "aporte_mensual": 400},
         {"nombre": "Escenario B", "aporte_mensual": 250}],
        horizonte_meses=12,
    )
    print(json.dumps(ejemplo, ensure_ascii=False, indent=2))
