"""Detector de patrones de gasto del Agente Financiero Matemático (Delta Fin).

Principio de diseño: «el cálculo decide y el lenguaje explica».
Describe patrones observables en los gastos registrados:
  * peso y frecuencia de los gastos pequeños frente a un umbral configurable,
  * distribución por categoría y por tipo,
  * concentración en pocos registros o categorías.

Solo lee: acepta un `RespaldoLocal` (usa únicamente `listar_gastos`) o una lista
de gastos, y nunca modifica datos. No usa internet, no lee archivos, no inventa
cifras (por eso el umbral no tiene valor por defecto) y no da consejos: los
resultados son descriptivos y no indican qué hacer.
"""

from __future__ import annotations

import math
import re
from datetime import date, datetime
from typing import Any

from calculos_finanzas import AVISO_EDUCATIVO, MONEDA, EntradaInvalidaError
from respaldo_local import RespaldoLocal

__all__ = ["analizar_gastos"]

_PATRON_FECHA = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CAMPOS_OBLIGATORIOS = ("fecha", "monto", "categoria", "tipo")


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


def _entero_positivo(nombre: str, valor: Any) -> int:
    if isinstance(valor, bool) or not isinstance(valor, int):
        raise EntradaInvalidaError(f"'{nombre}' debe ser un número entero, pero se recibió {valor!r}.")
    if valor < 1:
        raise EntradaInvalidaError(f"'{nombre}' debe ser al menos 1.")
    return valor


def _fecha_iso(nombre: str, valor: Any) -> str:
    """Devuelve 'AAAA-MM-DD'. Acepta date, datetime o texto con ese formato exacto."""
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


def _texto_obligatorio(nombre: str, valor: Any) -> str:
    if not isinstance(valor, str) or not valor.strip():
        raise EntradaInvalidaError(f"'{nombre}' es obligatorio y no puede estar vacío.")
    return valor.strip()


def _normalizar_gasto(g: Any, posicion: int) -> dict:
    """Valida un gasto (dict) y devuelve una copia normalizada con 4 campos."""
    if not isinstance(g, dict):
        raise EntradaInvalidaError(f"El gasto {posicion} debe ser un diccionario.")
    faltan = [c for c in _CAMPOS_OBLIGATORIOS if c not in g]
    if faltan:
        raise EntradaInvalidaError(f"Al gasto {posicion} le faltan los campos: {', '.join(faltan)}.")
    monto = _numero_finito(f"monto (gasto {posicion})", g["monto"])
    if monto < 0:
        raise EntradaInvalidaError(f"'monto' del gasto {posicion} no puede ser negativo.")
    return {
        "fecha": _fecha_iso(f"fecha (gasto {posicion})", g["fecha"]),
        "monto": monto,
        "categoria": _texto_obligatorio(f"categoria (gasto {posicion})", g["categoria"]),
        "tipo": _texto_obligatorio(f"tipo (gasto {posicion})", g["tipo"]),
    }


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


def _pct(parte: float, total: float) -> float | None:
    """Porcentaje sin redondear; None si el total no es positivo."""
    return None if total <= 0 else parte / total * 100


# ---------------------------------------------------------------------------
# Bloques de cálculo
# ---------------------------------------------------------------------------

def _distribucion(gastos: list[dict], campo: str, total: float) -> tuple[list[dict], list[tuple]]:
    """Agrupa por `campo` (texto exacto registrado). Orden: mayor total primero, luego nombre."""
    grupos: dict[str, list[float]] = {}
    for g in gastos:
        grupos.setdefault(g[campo], []).append(g["monto"])
    filas = [(clave, len(montos), math.fsum(montos)) for clave, montos in grupos.items()]
    filas.sort(key=lambda f: (-f[2], f[0]))
    n = len(gastos)
    salida = [{campo: clave, "num_gastos": cant, "total": _r2(suma),
               "porcentaje_del_total": _r2(_pct(suma, total)),
               "porcentaje_de_registros": _r2(cant / n * 100)}
              for clave, cant, suma in filas]
    return salida, filas


def _gastos_pequenos(gastos: list[dict], umbral: float, total: float) -> dict:
    pequenos = [g for g in gastos if g["monto"] <= umbral]
    n, suma = len(pequenos), math.fsum(g["monto"] for g in pequenos)
    dias = len({g["fecha"] for g in pequenos})
    return {
        "num_gastos": n,
        "porcentaje_de_registros": _r2(n / len(gastos) * 100) if gastos else None,
        "total": _r2(suma),
        "porcentaje_del_total": _r2(_pct(suma, total)),
        "promedio_por_gasto": _r2(suma / n) if n else None,
        "dias_con_gastos_pequenos": dias,
        "gastos_por_dia_con_gasto": _r2(n / dias) if dias else None,
    }


def _concentracion(gastos: list[dict], filas_categoria: list[tuple], total: float, top_n: int) -> dict:
    ordenados = sorted(gastos, key=lambda g: (-g["monto"], g["fecha"], g["categoria"], g["tipo"]))
    top_reg = ordenados[:top_n]
    top_cat = filas_categoria[:top_n]
    suma_reg = math.fsum(g["monto"] for g in top_reg)
    suma_cat = math.fsum(f[2] for f in top_cat)
    hhi = math.fsum((f[2] / total) ** 2 for f in filas_categoria) if total > 0 else None
    return {
        "top_n": top_n,
        "registros_considerados": len(top_reg),
        "top_registros": [{**g, "porcentaje_del_total": _r2(_pct(g["monto"], total))} for g in top_reg],
        "porcentaje_top_registros": _r2(_pct(suma_reg, total)),
        "categorias_consideradas": len(top_cat),
        "porcentaje_top_categorias": _r2(_pct(suma_cat, total)),
        "categoria_principal": filas_categoria[0][0] if filas_categoria else None,
        "porcentaje_categoria_principal": _r2(_pct(filas_categoria[0][2], total)) if filas_categoria else None,
        "indice_herfindahl_categorias": None if hhi is None else round(hhi, 4) + 0.0,
    }


# ---------------------------------------------------------------------------
# Función principal
# ---------------------------------------------------------------------------

def analizar_gastos(
    origen: RespaldoLocal | list[dict] | tuple[dict, ...],
    *,
    umbral_pequeno: float,
    desde: Any = None,
    hasta: Any = None,
    top_n: int = 3,
) -> dict:
    """Describe patrones de gasto en un período. No modifica nada.

    Parámetros
    ----------
    origen         : un `RespaldoLocal` (solo se lee con `listar_gastos`) o una lista de
                     gastos, cada uno con `fecha` (AAAA-MM-DD), `monto` (>= 0),
                     `categoria` y `tipo`.
    umbral_pequeno : un gasto es «pequeño» si monto <= umbral_pequeno (> 0). Lo define
                     quien usa el módulo; no hay valor por defecto.
    desde, hasta   : filtro opcional por fecha, ambos extremos incluidos.
    top_n          : cuántos registros y categorías cuentan en la concentración (>= 1).

    Devuelve un diccionario con `resultado`, `formula`, `unidades`, `supuestos` y `entradas`.

    Lanza EntradaInvalidaError (subclase de ValueError) si algún dato no es válido y
    TypeError si `origen` no es un RespaldoLocal ni una lista/tupla.
    """
    umbral = _numero_finito("umbral_pequeno", umbral_pequeno)
    if umbral <= 0:
        raise EntradaInvalidaError("'umbral_pequeno' debe ser mayor que 0.")
    k = _entero_positivo("top_n", top_n)
    f_desde = None if desde is None else _fecha_iso("desde", desde)
    f_hasta = None if hasta is None else _fecha_iso("hasta", hasta)
    if f_desde is not None and f_hasta is not None and f_desde > f_hasta:
        raise EntradaInvalidaError(f"'desde' ({f_desde}) no puede ser posterior a 'hasta' ({f_hasta}).")

    if isinstance(origen, RespaldoLocal):
        crudos = origen.listar_gastos(f_desde, f_hasta)          # solo lectura
        gastos = [_normalizar_gasto(g, i) for i, g in enumerate(crudos, start=1)]
        fuente = "respaldo_local"
    elif isinstance(origen, (list, tuple)):
        todos = [_normalizar_gasto(g, i) for i, g in enumerate(origen, start=1)]
        gastos = [g for g in todos
                  if (f_desde is None or g["fecha"] >= f_desde) and (f_hasta is None or g["fecha"] <= f_hasta)]
        fuente = "lista"
    else:
        raise TypeError("'origen' debe ser un RespaldoLocal o una lista de gastos.")

    n = len(gastos)
    total = math.fsum(g["monto"] for g in gastos)
    por_categoria, filas_cat = _distribucion(gastos, "categoria", total)
    por_tipo, _ = _distribucion(gastos, "tipo", total)
    pequenos = _gastos_pequenos(gastos, umbral, total)
    concentracion = _concentracion(gastos, filas_cat, total, k)

    if n == 0:
        estado = "sin_gastos"
        mensaje = "No hay gastos registrados en el período analizado; no hay patrones que describir."
    elif total <= 0:
        estado = "con_gastos"
        mensaje = f"Hay {n} gasto(s) registrados, pero suman {_bs(0)}; los porcentajes no están definidos."
    else:
        estado = "con_gastos"
        mensaje = (
            f"De {n} gasto(s) por {_bs(total)}, {pequenos['num_gastos']} "
            f"({_fmt(pequenos['porcentaje_de_registros'])} % de los registros) son iguales o menores a "
            f"{_bs(umbral)} y suman {_bs(pequenos['total'])} ({_fmt(pequenos['porcentaje_del_total'])} % del total). "
            f"La categoría con mayor peso es '{concentracion['categoria_principal']}' "
            f"({_fmt(concentracion['porcentaje_categoria_principal'])} % del total)."
        )

    return {
        "resultado": {
            "estado": estado,   # sin_gastos | con_gastos
            "periodo": {"desde": f_desde, "hasta": f_hasta},
            "umbral_pequeno": _r2(umbral),
            "num_gastos": n,
            "total_gastado": _r2(total),
            "gastos_pequenos": pequenos,
            "por_categoria": por_categoria,
            "por_tipo": por_tipo,
            "concentracion": concentracion,
            "mensaje": mensaje,
        },
        "formula": {
            "gasto_pequeno": "un gasto es pequeño si monto <= umbral_pequeno",
            "porcentaje_de_registros": "100 * num_gastos_del_grupo / num_gastos",
            "porcentaje_del_total": "100 * suma_de_montos_del_grupo / total_gastado",
            "promedio_por_gasto": "suma_de_montos_pequenos / num_gastos_pequenos",
            "gastos_por_dia_con_gasto": "num_gastos_pequenos / dias_distintos_con_gastos_pequenos",
            "porcentaje_top_registros": "100 * (suma de los top_n montos más altos) / total_gastado",
            "porcentaje_top_categorias": "100 * (suma de las top_n categorías con mayor total) / total_gastado",
            "indice_herfindahl_categorias": "suma sobre categorías de (total_categoria / total_gastado)^2; "
                                            "va de 1/num_categorias (reparto parejo) a 1 (una sola categoría)",
        },
        "unidades": {
            "umbral_pequeno": MONEDA,
            "total_gastado": MONEDA,
            "total": MONEDA,
            "promedio_por_gasto": MONEDA,
            "monto": MONEDA,
            "porcentaje_de_registros": "% de los registros",
            "porcentaje_del_total": "% del total gastado",
            "porcentaje_top_registros": "% del total gastado",
            "porcentaje_top_categorias": "% del total gastado",
            "gastos_por_dia_con_gasto": "gastos/día",
            "indice_herfindahl_categorias": "índice entre 0 y 1 (sin unidad)",
        },
        "supuestos": [
            "Solo se analizan los gastos registrados; si faltan registros, los pesos y porcentajes pueden diferir de los reales.",
            "El umbral de gasto pequeño lo define quien usa el módulo; no es un valor oficial ni una norma.",
            "Los gastos con monto igual al umbral se cuentan como pequeños.",
            "Categorías y tipos se agrupan por el texto exacto registrado (sin unir sinónimos ni cambiar mayúsculas).",
            "Los porcentajes se calculan sobre datos sin redondear y se muestran con 2 decimales; "
            "la suma mostrada puede diferir de 100 por redondeo.",
            "Los resultados describen patrones y no indican causas ni qué decisión tomar.",
            "Los datos los ingresó el usuario y no se verificaron con ninguna fuente externa.",
            AVISO_EDUCATIVO,
        ],
        "entradas": {
            "fuente": fuente,
            "umbral_pequeno": umbral,
            "desde": f_desde,
            "hasta": f_hasta,
            "top_n": k,
        },
    }


if __name__ == "__main__":
    # Demostración con datos ilustrativos (base en memoria).
    import json

    with RespaldoLocal(":memory:") as r:
        r.agregar_gasto("2026-11-01", 10, "comida", "variable")
        r.agregar_gasto("2026-11-01", 5, "transporte", "variable")
        r.agregar_gasto("2026-11-02", 8, "comida", "variable")
        r.agregar_gasto("2026-11-03", 500, "alquiler", "fijo")
        r.agregar_gasto("2026-11-05", 77, "estudio", "variable")
        print(json.dumps(analizar_gastos(r, umbral_pequeno=10), ensure_ascii=False, indent=2))
