"""Analizador de negocio del Agente Financiero Matemático (Delta Fin).

Principio de diseño: «el cálculo decide y el lenguaje explica».
Todo número sale de las funciones de este archivo; los textos solo describen.

Módulo PURO de cálculo para costos, márgenes, punto de equilibrio y escenarios
What-If. Es determinista y está aislado: no usa red, no llama a proveedores de
IA, no lee ni modifica `RespaldoLocal` (SQLite), no lee archivos y no inventa
cifras: trabaja únicamente con los datos que recibe.

Modelo (un periodo, relaciones lineales):
    MC_u = P_u - CV_u                MC_% = MC_u / P_u * 100
    Q_eq = CF / MC_u                 V_eq = Q_eq * P_u
    I = P_u * Q    CT = CF + CV_u * Q    U = I - CT = MC_u * Q - CF
"""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any

from nucleo_financiero_matematico import AVISO_EDUCATIVO, MONEDA, EntradaInvalidaError

__all__ = ["analizar_negocio"]

VERSION = "1.0"
_DECIMALES_UNIDADES = 9            # tolerancia de coma flotante al redondear hacia arriba
_TOL_REL, _TOL_ABS = 1e-9, 1e-6    # tolerancias de las verificaciones de auditoría

# (clave absoluta, clave de variación porcentual) de cada magnitud que un escenario puede cambiar.
_MAGNITUDES = (
    ("precio_unitario", "variacion_precio_pct"),
    ("costo_variable_unitario", "variacion_costo_variable_pct"),
    ("costos_fijos", "variacion_costos_fijos_pct"),
    ("unidades_proyectadas", "variacion_unidades_pct"),
)
_CLAVES_ESCENARIO = frozenset({"nombre"} | {k for par in _MAGNITUDES for k in par})


# ---------------------------------------------------------------------------
# Validación de entradas
# ---------------------------------------------------------------------------

def _numero_finito(etiqueta: str, valor: Any) -> float:
    """Número real finito (rechaza bool, NaN, infinito y cualquier tipo no numérico)."""
    # bool es subclase de int en Python: se rechaza explícitamente.
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        raise EntradaInvalidaError(f"'{etiqueta}' debe ser un número, pero se recibió {valor!r}.")
    try:
        finito = math.isfinite(valor)
    except OverflowError:   # entero demasiado grande para convertirse a float
        raise EntradaInvalidaError(f"'{etiqueta}' está fuera del rango numérico permitido.") from None
    if not finito:
        raise EntradaInvalidaError(f"'{etiqueta}' debe ser un número finito (no NaN ni infinito).")
    return float(valor)


def _chequear_magnitud(clave: str, valor: float, contexto: str = "") -> float:
    """Precio > 0; costos y cantidades >= 0."""
    sufijo = f" ({contexto})" if contexto else ""
    if clave == "precio_unitario":
        if valor <= 0:
            raise EntradaInvalidaError(f"'precio_unitario'{sufijo} debe ser mayor que 0.")
    elif valor < 0:
        raise EntradaInvalidaError(f"'{clave}'{sufijo} no puede ser negativo.")
    return valor


def _validar_escenario(i: int, esc: Any, base: dict, nombres: set[str]) -> tuple[dict, dict]:
    """Valida un escenario. Devuelve (definición normalizada, parámetros aplicados + origen)."""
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

    definicion: dict[str, Any] = {"nombre": nombre}
    valores: dict[str, float | None] = {}
    origen: dict[str, str] = {}
    for clave, clave_var in _MAGNITUDES:
        if clave in esc and clave_var in esc:
            raise EntradaInvalidaError(
                f"El escenario {nombre!r} es contradictorio: indica '{clave}' y '{clave_var}' a la vez."
            )
        if clave in esc:
            valor = _numero_finito(f"{clave} ({nombre})", esc[clave])
            valores[clave] = _chequear_magnitud(clave, valor, f"escenario {nombre}")
            definicion[clave], origen[clave] = valor, "absoluto"
        elif clave_var in esc:
            pct = _numero_finito(f"{clave_var} ({nombre})", esc[clave_var])
            if pct < -100:
                raise EntradaInvalidaError(f"'{clave_var}' ({nombre}) no puede ser menor que -100 %.")
            if base[clave] is None:
                raise EntradaInvalidaError(
                    f"El escenario {nombre!r} usa '{clave_var}', que requiere '{clave}' en el caso base."
                )
            nuevo = base[clave] * (1 + pct / 100)
            if not math.isfinite(nuevo):
                raise EntradaInvalidaError(f"'{clave}' del escenario {nombre!r} queda fuera de rango.")
            valores[clave] = _chequear_magnitud(clave, nuevo, f"escenario {nombre}, tras la variación")
            definicion[clave_var], origen[clave] = pct, "variación %"
        else:
            valores[clave], origen[clave] = base[clave], "base"
    return definicion, {"nombre": nombre, "valores": valores, "origen": origen}


def _validar_entradas(precio_unitario: Any, costo_variable_unitario: Any, costos_fijos: Any,
                      unidades_proyectadas: Any, escenarios: Any) -> tuple[dict, list[dict], list[dict]]:
    base = {
        "precio_unitario": _chequear_magnitud(
            "precio_unitario", _numero_finito("precio_unitario", precio_unitario)),
        "costo_variable_unitario": _chequear_magnitud(
            "costo_variable_unitario", _numero_finito("costo_variable_unitario", costo_variable_unitario)),
        "costos_fijos": _chequear_magnitud("costos_fijos", _numero_finito("costos_fijos", costos_fijos)),
        "unidades_proyectadas": None,
    }
    if unidades_proyectadas is not None:
        base["unidades_proyectadas"] = _chequear_magnitud(
            "unidades_proyectadas", _numero_finito("unidades_proyectadas", unidades_proyectadas))

    definiciones: list[dict] = []
    aplicados: list[dict] = []
    if escenarios is not None:
        if not isinstance(escenarios, (list, tuple)):
            raise EntradaInvalidaError("'escenarios' debe ser una lista (o tupla) de diccionarios, o None.")
        nombres: set[str] = set()
        for i, esc in enumerate(escenarios, start=1):
            definicion, aplicado = _validar_escenario(i, esc, base, nombres)
            definiciones.append(definicion)
            aplicados.append(aplicado)
    return base, definiciones, aplicados


# ---------------------------------------------------------------------------
# Utilidades de presentación
# ---------------------------------------------------------------------------

def _fmt(x: float) -> str:
    """Formato español 1.234,56 (solo para los mensajes)."""
    return f"{x:,.2f}".replace(",", "§").replace(".", ",").replace("§", ".")


def _r2(x: float | None) -> float | None:
    """Redondea a 2 decimales (o devuelve None). Evita el '-0.0'."""
    return None if x is None else round(x, 2) + 0.0


def _redondear(obj: Any) -> Any:
    """Redondea a 2 decimales todos los flotantes de una estructura (ints, bool, str y None quedan igual)."""
    if isinstance(obj, float):
        return _r2(obj)
    if isinstance(obj, dict):
        return {k: _redondear(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_redondear(v) for v in obj]
    return obj


def _finito(valor: float | None, nombre: str) -> float | None:
    if valor is not None and not math.isfinite(valor):
        raise EntradaInvalidaError(f"El valor calculado de '{nombre}' queda fuera de rango; revise los montos.")
    return valor


# ---------------------------------------------------------------------------
# Cálculo de un caso (función pura, sin redondeo)
# ---------------------------------------------------------------------------

def _caso(precio: float, cv: float, cf: float, unidades: float | None) -> dict:
    mc = _finito(precio - cv, "margen_contribucion_unitario")
    mc_pct = _finito(mc / precio * 100, "margen_contribucion_pct")

    # --- Punto de equilibrio -------------------------------------------------
    if mc <= 0:
        # Cada unidad no cubre (o apenas cubre) su costo variable: no existe punto de equilibrio.
        estado, q_eq, q_ent, v_eq = "no_alcanzable", None, None, None
    elif cf == 0:
        estado, q_eq, q_ent, v_eq = "sin_costos_fijos", 0.0, 0, 0.0
    else:
        estado = "alcanzable"
        q_eq = _finito(cf / mc, "punto_equilibrio_unidades")
        v_eq = _finito(cf * precio / mc, "punto_equilibrio_ingresos")
        q_ent = math.ceil(round(q_eq, _DECIMALES_UNIDADES))

    # --- Proyección ----------------------------------------------------------
    proyeccion = None
    if unidades is not None:
        ingresos = _finito(precio * unidades, "ingresos")
        cv_total = _finito(cv * unidades, "costos_variables_totales")
        costos_totales = _finito(cf + cv_total, "costos_totales")
        utilidad = _finito(ingresos - costos_totales, "utilidad_operativa")
        margen_op = _finito(utilidad / ingresos * 100, "margen_operativo_pct") if ingresos > 0 else None
        if round(utilidad, 2) == 0:
            estado_proy = "equilibrio"
        else:
            estado_proy = "utilidad" if utilidad > 0 else "perdida"

        ms_u = ms_i = ms_pct = None
        if q_eq is not None:
            ms_u = _finito(unidades - q_eq, "margen_seguridad_unidades")
            ms_i = _finito(ingresos - v_eq, "margen_seguridad_ingresos")
            ms_pct = _finito(ms_i / ingresos * 100, "margen_seguridad_pct") if ingresos > 0 else None
        proyeccion = {
            "unidades_proyectadas": unidades,
            "ingresos": ingresos,
            "costos_variables_totales": cv_total,
            "costos_totales": costos_totales,
            "utilidad_operativa": utilidad,
            "margen_operativo_pct": margen_op,
            "estado_proyeccion": estado_proy,   # utilidad | equilibrio | perdida
            "margen_seguridad_unidades": ms_u,
            "margen_seguridad_ingresos": ms_i,
            "margen_seguridad_pct": ms_pct,
        }

    return {
        "precio_unitario": precio,
        "costo_variable_unitario": cv,
        "costos_fijos": cf,
        "margen_contribucion_unitario": mc,
        "margen_contribucion_pct": mc_pct,
        "estado_equilibrio": estado,   # alcanzable | sin_costos_fijos | no_alcanzable
        "punto_equilibrio_unidades": q_eq,
        "punto_equilibrio_unidades_enteras": q_ent,
        "punto_equilibrio_ingresos": v_eq,
        "proyeccion": proyeccion,
    }


_CAMPOS_DIFERENCIA_BASE = ("precio_unitario", "costo_variable_unitario", "costos_fijos",
                           "margen_contribucion_unitario", "margen_contribucion_pct",
                           "punto_equilibrio_unidades", "punto_equilibrio_ingresos")
_CAMPOS_DIFERENCIA_PROYECCION = ("unidades_proyectadas", "ingresos", "costos_variables_totales",
                                 "costos_totales", "utilidad_operativa", "margen_operativo_pct",
                                 "margen_seguridad_unidades", "margen_seguridad_ingresos",
                                 "margen_seguridad_pct")


def _diferencias(esc: dict, base: dict) -> dict:
    """Escenario - base, campo por campo (None si alguno de los dos no está definido)."""
    def delta(a: float | None, b: float | None) -> float | None:
        return None if a is None or b is None else _r2(a - b)

    out = {c: delta(esc[c], base[c]) for c in _CAMPOS_DIFERENCIA_BASE}
    pe, pb = esc["proyeccion"] or {}, base["proyeccion"] or {}
    out.update({c: delta(pe.get(c), pb.get(c)) for c in _CAMPOS_DIFERENCIA_PROYECCION})
    return out


# ---------------------------------------------------------------------------
# Auditoría
# ---------------------------------------------------------------------------

def _cerca(a: float, b: float) -> bool:
    return abs(a - b) <= max(_TOL_ABS, _TOL_REL * max(abs(a), abs(b)))


def _verificaciones(nombre: str, c: dict) -> list[dict]:
    """Identidades algebraicas que deben cumplirse (comprueban el cálculo con otra vía)."""
    def v(nombre_v: str, esperado: float, obtenido: float) -> dict:
        return {"caso": nombre, "verificacion": nombre_v, "esperado": round(esperado, 6),
                "obtenido": round(obtenido, 6), "ok": _cerca(esperado, obtenido)}

    out = []
    if c["punto_equilibrio_unidades"] is not None:
        q = c["punto_equilibrio_unidades"]
        out.append(v("utilidad_en_equilibrio_es_cero: MC_u * Q_eq", c["costos_fijos"],
                     c["margen_contribucion_unitario"] * q))
        out.append(v("V_eq = Q_eq * P_u", q * c["precio_unitario"], c["punto_equilibrio_ingresos"]))
    p = c["proyeccion"]
    if p is not None:
        out.append(v("U = MC_u * Q - CF", c["margen_contribucion_unitario"] * p["unidades_proyectadas"]
                     - c["costos_fijos"], p["utilidad_operativa"]))
        out.append(v("CT = CF + CV_u * Q", c["costos_fijos"] + c["costo_variable_unitario"]
                     * p["unidades_proyectadas"], p["costos_totales"]))
    return out


def _describir(nombre: str, c: dict) -> str:
    """Frase neutral y descriptiva de un caso (sin recomendaciones)."""
    partes = [f"MC unitario {_fmt(c['margen_contribucion_unitario'])} {MONEDA} "
              f"({_fmt(c['margen_contribucion_pct'])} %)"]
    if c["estado_equilibrio"] == "no_alcanzable":
        partes.append("equilibrio no alcanzable (margen de contribución unitario <= 0)")
    elif c["estado_equilibrio"] == "sin_costos_fijos":
        partes.append("sin costos fijos: equilibrio en 0 unidades")
    else:
        partes.append(f"equilibrio en {c['punto_equilibrio_unidades_enteras']} unidad(es) "
                      f"({_fmt(c['punto_equilibrio_ingresos'])} {MONEDA})")
    p = c["proyeccion"]
    if p is not None:
        etiqueta = {"utilidad": "utilidad", "perdida": "pérdida", "equilibrio": "resultado en equilibrio"}
        partes.append(f"{etiqueta[p['estado_proyeccion']]} operativa de {_fmt(p['utilidad_operativa'])} {MONEDA}")
    return f"{nombre}: " + "; ".join(partes)


# ---------------------------------------------------------------------------
# Función principal
# ---------------------------------------------------------------------------

def analizar_negocio(
    precio_unitario: float,
    costo_variable_unitario: float,
    costos_fijos: float,
    *,
    unidades_proyectadas: float | None = None,
    escenarios: list[dict] | None = None,
) -> dict:
    """Calcula márgenes, punto de equilibrio, proyección y escenarios What-If.

    Parámetros
    ----------
    precio_unitario         : precio de venta por unidad (> 0), en Bs/unidad.
    costo_variable_unitario : costo variable por unidad (>= 0), en Bs/unidad.
    costos_fijos            : costos fijos del periodo (>= 0), en Bs.
    unidades_proyectadas    : unidades a vender en el periodo (>= 0, opcional).
                              Si se indica, se calcula la proyección y el margen de seguridad.
    escenarios              : lista opcional de dicts con `nombre` (único) y cambios a las magnitudes
                              base: valor absoluto (`precio_unitario`, `costo_variable_unitario`,
                              `costos_fijos`, `unidades_proyectadas`) o variación porcentual
                              (`variacion_precio_pct`, `variacion_costo_variable_pct`,
                              `variacion_costos_fijos_pct`, `variacion_unidades_pct`). No se puede
                              indicar ambas formas para la misma magnitud en un escenario.

    Devuelve un diccionario con `entradas`, `resultado` (`caso_base`, `escenarios`, `mensaje`),
    `formula`, `unidades`, `supuestos` (incluye AVISO_EDUCATIVO) y `auditoria` (verificada como
    serializable en JSON con allow_nan=False).

    Casos límite: si MC_u <= 0 el equilibrio es `no_alcanzable` (valores None, sin divisiones por
    cero); si CF = 0 el equilibrio es 0 unidades; el margen operativo y el de seguridad son None
    cuando no hay ingresos.

    Lanza EntradaInvalidaError (subclase de ValueError) si hay datos inválidos.
    """
    base, definiciones, aplicados = _validar_entradas(
        precio_unitario, costo_variable_unitario, costos_fijos, unidades_proyectadas, escenarios
    )

    caso_base = _caso(base["precio_unitario"], base["costo_variable_unitario"],
                      base["costos_fijos"], base["unidades_proyectadas"])

    casos_escenarios = []
    for aplicado in aplicados:
        val = aplicado["valores"]
        caso = _caso(val["precio_unitario"], val["costo_variable_unitario"],
                     val["costos_fijos"], val["unidades_proyectadas"])
        casos_escenarios.append({
            "nombre": aplicado["nombre"],
            "origen_parametros": aplicado["origen"],
            "caso": caso,
            "diferencias_vs_base": _diferencias(caso, caso_base),
        })

    mensaje = (
        _describir("Caso base", caso_base)
        + "".join(f". {_describir(e['nombre'], e['caso'])}" for e in casos_escenarios)
        + ". Los resultados son descriptivos y no constituyen una recomendación."
    )

    verificaciones = _verificaciones("caso base", caso_base)
    for e in casos_escenarios:
        verificaciones += _verificaciones(e["nombre"], e["caso"])

    entradas = {
        "precio_unitario": base["precio_unitario"],
        "costo_variable_unitario": base["costo_variable_unitario"],
        "costos_fijos": base["costos_fijos"],
        "unidades_proyectadas": base["unidades_proyectadas"],
        "escenarios": definiciones,
    }
    try:
        huella = hashlib.sha256(
            json.dumps(entradas, sort_keys=True, ensure_ascii=False, allow_nan=False).encode("utf-8")
        ).hexdigest()
    except (TypeError, ValueError):   # no debería ocurrir: las entradas ya están validadas
        raise EntradaInvalidaError("Las entradas no son serializables en JSON.") from None

    salida = {
        "entradas": entradas,
        "resultado": _redondear({
            "caso_base": caso_base,
            "escenarios": [{"nombre": e["nombre"], "origen_parametros": e["origen_parametros"],
                            "caso": e["caso"], "diferencias_vs_base": e["diferencias_vs_base"]}
                           for e in casos_escenarios],
            "mensaje": mensaje,
        }),
        "formula": {
            "margen_contribucion_unitario": "MC_u = P_u - CV_u",
            "margen_contribucion_pct": "MC_% = MC_u / P_u * 100",
            "punto_equilibrio_unidades": "Q_eq = CF / MC_u (solo si MC_u > 0); Q_eq = 0 si CF = 0; sin valor si MC_u <= 0",
            "punto_equilibrio_unidades_enteras": "ceil(Q_eq): unidades completas necesarias para cubrir los costos",
            "punto_equilibrio_ingresos": "V_eq = Q_eq * P_u = CF / (MC_% / 100)",
            "ingresos": "I = P_u * Q",
            "costos_variables_totales": "CV_total = CV_u * Q",
            "costos_totales": "CT = CF + CV_total",
            "utilidad_operativa": "U = I - CT = MC_u * Q - CF",
            "margen_operativo_pct": "MO_% = U / I * 100 (solo si I > 0)",
            "margen_seguridad_unidades": "MS_u = Q - Q_eq",
            "margen_seguridad_ingresos": "MS_I = I - V_eq",
            "margen_seguridad_pct": "MS_% = MS_I / I * 100 = (Q - Q_eq) / Q * 100 (solo si I > 0)",
            "escenario": "valor_escenario = valor absoluto indicado, o valor_base * (1 + variacion_pct / 100)",
            "diferencias_vs_base": "diferencia = valor_escenario - valor_base (puntos porcentuales en los campos en %)",
        },
        "unidades": {
            "precio_unitario": f"{MONEDA}/unidad",
            "costo_variable_unitario": f"{MONEDA}/unidad",
            "costos_fijos": f"{MONEDA} por periodo",
            "margen_contribucion_unitario": f"{MONEDA}/unidad",
            "margen_contribucion_pct": "% del precio",
            "punto_equilibrio_unidades": "unidades (admite decimales)",
            "punto_equilibrio_unidades_enteras": "unidades (enteras, hacia arriba)",
            "punto_equilibrio_ingresos": MONEDA,
            "unidades_proyectadas": "unidades",
            "ingresos": MONEDA,
            "costos_variables_totales": MONEDA,
            "costos_totales": MONEDA,
            "utilidad_operativa": MONEDA,
            "margen_operativo_pct": "% de los ingresos",
            "margen_seguridad_unidades": "unidades",
            "margen_seguridad_ingresos": MONEDA,
            "margen_seguridad_pct": "% de los ingresos",
            "variacion_pct": "% respecto al caso base",
        },
        "supuestos": [
            "Precio y costo variable por unidad son constantes (relación lineal) en todo el rango de unidades.",
            "Los costos fijos son constantes en el periodo e independientes del volumen.",
            "Se modela un solo producto, o una mezcla de ventas constante con precio y costo variable promedio.",
            "Todo lo producido se vende en el periodo (sin inventarios) y no hay descuentos, comisiones ni "
            "impuestos, salvo que ya estén incluidos en el precio y en los costos.",
            "Es un modelo de un solo periodo: no considera inflación ni valor del dinero en el tiempo.",
            "Cada escenario cambia solo las magnitudes indicadas; las demás permanecen como en el caso base.",
            "Los datos los ingresó el usuario y no se verificaron con ninguna fuente externa.",
            "Los resultados son descriptivos: comparan cifras y no recomiendan ninguna decisión.",
            AVISO_EDUCATIVO,
        ],
        "auditoria": {
            "modulo": "analizador_negocio",
            "version": VERSION,
            "determinista": True,
            "usa_red": False,
            "usa_ia": False,
            "usa_base_de_datos": False,
            "huella_entradas_sha256": huella,
            "verificaciones": verificaciones,
            "todas_las_verificaciones_ok": all(x["ok"] for x in verificaciones),
            "serializable_json": True,
        },
    }
    # Verificación final: todo el resultado (incluida la auditoría) debe ser JSON estricto (sin NaN/Inf).
    try:
        json.dumps(salida, allow_nan=False)
    except (TypeError, ValueError):
        raise EntradaInvalidaError("El resultado calculado no es serializable en JSON; revise los montos.") from None
    return salida


if __name__ == "__main__":
    # Demostración rápida (datos ilustrativos).
    ejemplo = analizar_negocio(
        50, 30, 4000, unidades_proyectadas=300,
        escenarios=[{"nombre": "Precio +10 %", "variacion_precio_pct": 10},
                    {"nombre": "Costos fijos 5.000", "costos_fijos": 5000}],
    )
    print(json.dumps(ejemplo, ensure_ascii=False, indent=2, allow_nan=False))
