"""Agente local (sin internet) del Agente Financiero Matemático (Delta Fin).

Conecta el respaldo local de gastos (`respaldo_local.RespaldoLocal`) con el
núcleo de cálculo (`calculos_finanzas.alerta_fin_de_mes`) y redacta una
explicación adaptada al nivel del usuario.

Principio de diseño: «el cálculo decide y el lenguaje explica». Este módulo
no calcula por su cuenta: los números salen de `alerta_fin_de_mes` y de la
suma de gastos guardados. No usa internet, no lee archivos y no inventa cifras.
"""

from __future__ import annotations

import calendar
import re
from datetime import date

from calculos_finanzas import AVISO_EDUCATIVO, MONEDA, EntradaInvalidaError, alerta_fin_de_mes
from respaldo_local import RespaldoLocal

__all__ = ["NIVELES", "evaluar_mes_desde_respaldo"]

NIVELES = ("principiante", "intermedio", "experto")
_PATRON_ANIO_MES = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")


# ---------------------------------------------------------------------------
# Validación
# ---------------------------------------------------------------------------

def _parsear_anio_mes(anio_mes: object) -> tuple[int, int]:
    """Valida 'AAAA-MM' (p. ej. '2026-11') y devuelve (año, mes)."""
    coincide = _PATRON_ANIO_MES.match(anio_mes) if isinstance(anio_mes, str) else None
    if not coincide or int(coincide.group(1)) < 1:
        raise EntradaInvalidaError(
            f"'anio_mes' debe tener el formato 'AAAA-MM' (por ejemplo '2026-11'); se recibió {anio_mes!r}."
        )
    return int(coincide.group(1)), int(coincide.group(2))


def _validar_nivel(nivel: object) -> str:
    """Acepta los 3 niveles (sin distinguir mayúsculas ni espacios en los bordes)."""
    normalizado = nivel.strip().lower() if isinstance(nivel, str) else None
    if normalizado not in NIVELES:
        raise EntradaInvalidaError(f"'nivel' debe ser uno de {list(NIVELES)}; se recibió {nivel!r}.")
    return normalizado


def _validar_dia(dia_actual: object, dias_mes: int) -> int:
    if isinstance(dia_actual, bool) or not isinstance(dia_actual, int):
        raise EntradaInvalidaError(f"'dia_actual' debe ser un número entero; se recibió {dia_actual!r}.")
    if not 1 <= dia_actual <= dias_mes:
        raise EntradaInvalidaError(f"'dia_actual' debe estar entre 1 y {dias_mes} (se recibió {dia_actual}).")
    return dia_actual


# ---------------------------------------------------------------------------
# Presentación
# ---------------------------------------------------------------------------

def _fmt(x: float) -> str:
    """Formato español: 1.234,56."""
    return f"{x:,.2f}".replace(",", "§").replace(".", ",").replace("§", ".")


def _bs(x: float) -> str:
    return f"{_fmt(x)} {MONEDA}"


def _explicar_principiante(r: dict, dias_mes: int) -> str:
    """Lenguaje simple y sin fórmulas."""
    estado = r["estado"]
    if estado == "agotado":
        exceso = -r["saldo_restante"]
        frase = "Ya gastaste todo tu presupuesto" + (f" y te pasaste por {_bs(exceso)}." if exceso > 0 else ".")
    elif estado == "sin_dias_restantes":
        frase = f"Hoy es el último día del mes y te sobran {_bs(r['saldo_restante'])}."
    elif estado == "en_riesgo":
        frase = (f"Si sigues gastando {_bs(r['ritmo_actual'])} por día, tu dinero se acaba cerca del día "
                 f"{r['dia_calendario_agotamiento']}. Para llegar al día {dias_mes}, gasta como máximo "
                 f"{_bs(r['ritmo_permitido'])} por día ({_bs(r['reduccion_diaria_necesaria'])} menos que ahora).")
    elif estado == "ajustado":
        frase = f"Vas justo: con {_bs(r['ritmo_actual'])} por día el dinero te alcanza exactamente hasta el día {dias_mes}."
    elif r["ritmo_actual"] == 0:
        frase = f"Todavía no estás gastando y te quedan {_bs(r['saldo_restante'])}."
    else:
        frase = (f"Vas bien: con {_bs(r['ritmo_actual'])} por día te alcanza hasta fin de mes "
                 f"y hasta te sobrarían {_bs(r['saldo_proyectado_fin_de_mes'])}.")
    return f"{frase}\n{AVISO_EDUCATIVO}"


def _datos_base(r: dict, gastado: float, n: int, desde: str, hasta: str) -> list[str]:
    lineas = [f"Gastado hasta hoy (según tu respaldo local): {_bs(gastado)} en {n} gasto(s), del {desde} al {hasta}.",
              f"Saldo restante: {_bs(r['saldo_restante'])} | Días restantes: {r['dias_restantes']}.",
              f"Ritmo actual: {_bs(r['ritmo_actual'])}/día ({r['origen_ritmo_actual']})."]
    if r["ritmo_permitido"] is not None:
        lineas.append(f"Ritmo permitido: {_bs(r['ritmo_permitido'])}/día.")
    return lineas


def _explicar_intermedio(calc: dict, gastado: float, n: int, desde: str, hasta: str) -> str:
    r, f = calc["resultado"], calc["formula"]
    lineas = [r["mensaje"], *_datos_base(r, gastado, n, desde, hasta), "Cómo se calculó:"]
    claves = ["saldo_restante", "ritmo_permitido", "dia_estimado_agotamiento"]
    lineas += [f"  - {f[c]}" for c in claves if c in f]
    lineas.append("Supuestos:")
    lineas += [f"  - {s}" for s in calc["supuestos"] if s != AVISO_EDUCATIVO]
    lineas.append(AVISO_EDUCATIVO)
    return "\n".join(lineas)


def _explicar_experto(calc: dict, gastado: float, n: int, desde: str, hasta: str, anio_mes: str,
                      dia: int, dias_mes: int) -> str:
    r = calc["resultado"]
    lineas = [f"Evaluación detallada de {anio_mes} (día {dia} de {dias_mes}) — estado: {r['estado']}.",
              r["mensaje"], *_datos_base(r, gastado, n, desde, hasta)]
    if r["dia_estimado_agotamiento"] is not None:
        lineas.append(f"Día estimado de agotamiento: {_fmt(r['dia_estimado_agotamiento'])} "
                      f"(día {r['dia_calendario_agotamiento']} del calendario).")
    lineas.append(f"Saldo proyectado a fin de mes con el ritmo actual: {_bs(r['saldo_proyectado_fin_de_mes'])}.")
    if r["reduccion_porcentual"] is not None:
        lineas.append(f"Reducción necesaria: {_bs(r['reduccion_diaria_necesaria'])}/día "
                      f"({_fmt(r['reduccion_porcentual'])} % del ritmo actual).")
    lineas.append("Fórmulas:")
    lineas += [f"  - {k}: {v}" for k, v in calc["formula"].items()]
    lineas.append("Unidades:")
    lineas += [f"  - {k}: {v}" for k, v in calc["unidades"].items()]
    if r["escenarios"]:
        lineas.append("Escenarios:")
        lineas += [f"  - {e['nombre']}: ritmo {_fmt(e['ritmo_diario'])} {MONEDA}/día, saldo a fin de mes "
                   f"{_bs(e['saldo_proyectado_fin_de_mes'])}" for e in r["escenarios"]]
    lineas.append("Supuestos:")
    lineas += [f"  - {s}" for s in calc["supuestos"]]  # incluye el aviso educativo
    return "\n".join(lineas)


# ---------------------------------------------------------------------------
# Función principal
# ---------------------------------------------------------------------------

def evaluar_mes_desde_respaldo(
    respaldo: RespaldoLocal,
    presupuesto_total: float,
    anio_mes: str,
    dia_actual: int,
    ritmo_diario_actual: float | None = None,
    nivel: str = "intermedio",
) -> dict:
    """Evalúa si el presupuesto alcanza usando los gastos guardados en el respaldo.

    El gasto hasta hoy es la suma de los gastos registrados desde el día 1 de
    `anio_mes` hasta el día `dia_actual` (ambos incluidos). Si faltan registros
    el gasto se subestima: no se inventa ningún dato.

    Devuelve el diccionario de `alerta_fin_de_mes` (`resultado`, `formula`,
    `unidades`, `supuestos`, `entradas`) más: `nivel`, `periodo`,
    `gastado_hasta_hoy`, `num_gastos` y `explicacion`.

    Lanza EntradaInvalidaError (subclase de ValueError) si algún dato no es válido
    y TypeError si `respaldo` no es un RespaldoLocal.
    """
    if not isinstance(respaldo, RespaldoLocal):
        raise TypeError("'respaldo' debe ser una instancia de RespaldoLocal.")
    anio, mes = _parsear_anio_mes(anio_mes)
    nivel_ok = _validar_nivel(nivel)
    dias_mes = calendar.monthrange(anio, mes)[1]
    dia = _validar_dia(dia_actual, dias_mes)

    desde = date(anio, mes, 1).isoformat()
    hasta = date(anio, mes, dia).isoformat()
    gastado = respaldo.total_gastado(desde, hasta)
    n_gastos = len(respaldo.listar_gastos(desde, hasta))

    calc = alerta_fin_de_mes(presupuesto_total, gastado, dia, dias_mes=dias_mes,
                             ritmo_diario_actual=ritmo_diario_actual)

    # Se conserva el aviso educativo al final; se añade el origen del gasto.
    supuestos = [s for s in calc["supuestos"] if s != AVISO_EDUCATIVO]
    supuestos.append(f"El gasto hasta hoy es la suma de los {n_gastos} gasto(s) guardados en el respaldo "
                     f"local entre {desde} y {hasta}; si faltan registros, el gasto real puede ser mayor.")
    supuestos.append(AVISO_EDUCATIVO)
    calc = {**calc, "supuestos": supuestos}

    if nivel_ok == "principiante":
        explicacion = _explicar_principiante(calc["resultado"], dias_mes)
    elif nivel_ok == "intermedio":
        explicacion = _explicar_intermedio(calc, gastado, n_gastos, desde, hasta)
    else:
        explicacion = _explicar_experto(calc, gastado, n_gastos, desde, hasta, anio_mes, dia, dias_mes)

    return {**calc, "nivel": nivel_ok,
            "periodo": {"anio_mes": anio_mes, "desde": desde, "hasta": hasta, "dias_mes": dias_mes},
            "gastado_hasta_hoy": gastado, "num_gastos": n_gastos, "explicacion": explicacion}


if __name__ == "__main__":
    # Demostración con los valores del ejemplo del proyecto (datos ilustrativos, base en memoria).
    with RespaldoLocal(":memory:") as r:
        r.agregar_gasto("2026-10-31", 999, "comida", "variable", "mes anterior: no cuenta")
        r.agregar_gasto("2026-11-01", 200, "alimentación", "variable")
        r.agregar_gasto("2026-11-03", 120, "transporte", "variable")
        r.agregar_gasto("2026-11-06", 180, "alimentación", "variable")
        r.agregar_gasto("2026-11-20", 400, "estudio", "variable", "futuro: no cuenta aún")
        for nivel in NIVELES:
            res = evaluar_mes_desde_respaldo(r, 1500, "2026-11", 10, ritmo_diario_actual=60, nivel=nivel)
            print(f"\n===== Nivel: {nivel} =====\n{res['explicacion']}")
