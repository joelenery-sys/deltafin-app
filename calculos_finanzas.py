"""Núcleo de cálculo del Agente Financiero Matemático (Delta Fin).

Principio de diseño: «el cálculo decide y el lenguaje explica».
Todo número que muestre el agente sale de funciones como las de este
archivo; la capa de conversación solo redacta la explicación.

Este módulo no usa internet, no lee archivos y no inventa cifras: trabaja
únicamente con los datos que recibe.

Bloque actual: alerta de fin de mes (caso 2 del proyecto).
"""

from __future__ import annotations

import math
from typing import Any

# Unidad monetaria del proyecto (Bolivia). Es solo una etiqueta para mostrar.
MONEDA = "Bs"

# Aviso obligatorio en cada resultado (regla R6 del proyecto).
AVISO_EDUCATIVO = (
    "Esta es una herramienta educativa y de apoyo; el resultado es una "
    "estimación y no es asesoría financiera."
)


class EntradaInvalidaError(ValueError):
    """Se lanza cuando un dato de entrada no es válido (negativo, vacío, no numérico...)."""


# ---------------------------------------------------------------------------
# Validación de entradas
# ---------------------------------------------------------------------------

def _numero_finito(nombre: str, valor: Any) -> float:
    """Comprueba que `valor` sea un número real finito (no bool, no NaN, no infinito)."""
    # bool es subclase de int en Python: se rechaza explícitamente.
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        raise EntradaInvalidaError(
            f"'{nombre}' debe ser un número, pero se recibió {type(valor).__name__}."
        )
    if not math.isfinite(valor):
        raise EntradaInvalidaError(f"'{nombre}' debe ser un número finito (no NaN ni infinito).")
    return float(valor)


def _entero(nombre: str, valor: Any) -> int:
    """Comprueba que `valor` sea un número entero (no bool)."""
    if isinstance(valor, bool) or not isinstance(valor, int):
        raise EntradaInvalidaError(
            f"'{nombre}' debe ser un número entero, pero se recibió {valor!r}."
        )
    return valor


def _validar_entradas(
    presupuesto_total: Any,
    gastado_hasta_hoy: Any,
    dia_actual: Any,
    dias_mes: Any,
    ritmo_diario_actual: Any,
) -> tuple[float, float, int, int, float | None]:
    """Valida y normaliza todas las entradas. Lanza EntradaInvalidaError si algo falla."""
    presupuesto = _numero_finito("presupuesto_total", presupuesto_total)
    if presupuesto <= 0:
        raise EntradaInvalidaError("'presupuesto_total' debe ser mayor que 0.")

    gastado = _numero_finito("gastado_hasta_hoy", gastado_hasta_hoy)
    if gastado < 0:
        raise EntradaInvalidaError("'gastado_hasta_hoy' no puede ser negativo.")

    dias = _entero("dias_mes", dias_mes)
    if dias < 1:
        raise EntradaInvalidaError("'dias_mes' debe ser al menos 1.")

    dia = _entero("dia_actual", dia_actual)
    # dia_actual >= 1 también evita dividir por cero al calcular el ritmo por defecto.
    if not 1 <= dia <= dias:
        raise EntradaInvalidaError(
            f"'dia_actual' debe estar entre 1 y {dias} (se recibió {dia})."
        )

    ritmo: float | None = None
    if ritmo_diario_actual is not None:
        ritmo = _numero_finito("ritmo_diario_actual", ritmo_diario_actual)
        if ritmo < 0:
            raise EntradaInvalidaError("'ritmo_diario_actual' no puede ser negativo.")

    return presupuesto, gastado, dia, dias, ritmo


# ---------------------------------------------------------------------------
# Utilidades de presentación
# ---------------------------------------------------------------------------

def _fmt(x: float) -> str:
    """Formatea un número al estilo español: 1.234,56 (solo para los mensajes)."""
    texto = f"{x:,.2f}"  # 1,234.56
    return texto.replace(",", "§").replace(".", ",").replace("§", ".")


def _r2(x: float | None) -> float | None:
    """Redondea a 2 decimales (o devuelve None). Evita el '-0.0'."""
    if x is None:
        return None
    return round(x, 2) + 0.0


# ---------------------------------------------------------------------------
# Función principal
# ---------------------------------------------------------------------------

def alerta_fin_de_mes(
    presupuesto_total: float,
    gastado_hasta_hoy: float,
    dia_actual: int,
    dias_mes: int = 30,
    ritmo_diario_actual: float | None = None,
) -> dict:
    """Calcula si el presupuesto alcanza hasta fin de mes.

    Parámetros
    ----------
    presupuesto_total : dinero disponible para todo el mes (> 0).
    gastado_hasta_hoy : dinero ya gastado desde el día 1 hasta hoy (>= 0).
    dia_actual        : días transcurridos del mes, contando hoy (1 a dias_mes).
    dias_mes          : días del mes (por defecto 30).
    ritmo_diario_actual : gasto diario actual. Si es None se usa el promedio
                        gastado_hasta_hoy / dia_actual.

    Devuelve un diccionario con las claves:
    `resultado`, `formula`, `unidades`, `supuestos` y `entradas`.

    Modelo (caso 2 con ritmo constante): el saldo baja linealmente,
    S(t) = saldo_hoy - ritmo * (t - dia_actual). El día de agotamiento es el
    instante t en que S(t) = 0.

    Lanza EntradaInvalidaError (subclase de ValueError) si hay datos inválidos.
    """
    presupuesto, gastado, dia, dias, ritmo_indicado = _validar_entradas(
        presupuesto_total, gastado_hasta_hoy, dia_actual, dias_mes, ritmo_diario_actual
    )

    # --- Cálculos base -----------------------------------------------------
    saldo = presupuesto - gastado                 # dinero que queda (puede ser <= 0)
    dias_restantes = dias - dia                   # días que faltan para fin de mes

    if ritmo_indicado is None:
        ritmo_actual = gastado / dia              # promedio diario hasta hoy (dia >= 1)
        origen_ritmo = "calculado: gastado_hasta_hoy / dia_actual"
    else:
        ritmo_actual = ritmo_indicado
        origen_ritmo = "indicado por el usuario"

    # Ritmo máximo que se puede gastar para llegar justo a fin de mes.
    # Si ya no quedan días, no existe (evita dividir por cero).
    if dias_restantes > 0:
        ritmo_permitido: float | None = max(saldo, 0.0) / dias_restantes
    else:
        ritmo_permitido = None

    dia_agotamiento: float | None = None          # día fraccionario (p. ej. 26,67)
    dia_calendario: int | None = None             # día del mes en que ocurre (p. ej. 27)
    escenarios: list[dict] = []

    # --- Clasificación del estado -----------------------------------------
    if saldo <= 0:
        estado = "agotado"
        saldo_fin = saldo
        mensaje = (
            f"Ya usaste todo el presupuesto: gastaste {_fmt(gastado)} {MONEDA} de "
            f"{_fmt(presupuesto)} {MONEDA}"
        )
        if saldo < 0:
            mensaje += f" (te pasaste por {_fmt(-saldo)} {MONEDA})."
        else:
            mensaje += " (saldo en 0)."

    elif dias_restantes == 0:
        estado = "sin_dias_restantes"
        saldo_fin = saldo
        mensaje = (
            f"Hoy es el último día del mes (día {dias}). "
            f"Te sobran {_fmt(saldo)} {MONEDA} del presupuesto."
        )

    else:
        # Saldo proyectado al fin de mes si se mantiene el ritmo actual
        # (negativo = faltaría dinero).
        saldo_fin = saldo - ritmo_actual * dias_restantes

        if ritmo_actual > 0:
            dias_de_alcance = saldo / ritmo_actual
            dia_agotamiento = dia + dias_de_alcance
            dia_calendario = math.ceil(dia_agotamiento)   # día del mes en que se acaba

        # Comparación con tolerancia para evitar errores de coma flotante.
        if math.isclose(ritmo_actual, ritmo_permitido, rel_tol=1e-9, abs_tol=1e-9):
            estado = "ajustado"
            mensaje = (
                f"Vas justo: con {_fmt(ritmo_actual)} {MONEDA}/día el dinero alcanza "
                f"exactamente hasta el día {dias} y llegarías con saldo cercano a 0."
            )
        elif ritmo_actual < ritmo_permitido:
            estado = "holgado"
            if ritmo_actual == 0:
                mensaje = (
                    f"Con ritmo de gasto 0 el dinero no se agota: te quedan "
                    f"{_fmt(saldo)} {MONEDA}."
                )
            else:
                mensaje = (
                    f"Con {_fmt(ritmo_actual)} {MONEDA}/día el dinero alcanza hasta fin de mes "
                    f"y te sobrarían {_fmt(saldo_fin)} {MONEDA} (permitido: "
                    f"{_fmt(ritmo_permitido)} {MONEDA}/día)."
                )
        else:
            estado = "en_riesgo"
            reduccion = ritmo_actual - ritmo_permitido
            mensaje = (
                f"Con {_fmt(ritmo_actual)} {MONEDA}/día tu dinero se agota alrededor del "
                f"día {dia_calendario} (día {_fmt(dia_agotamiento)}). Para llegar al día "
                f"{dias} debes bajar a {_fmt(ritmo_permitido)} {MONEDA}/día "
                f"({_fmt(reduccion)} {MONEDA}/día menos)."
            )

        # Escenarios: solo se derivan de los datos recibidos (no se inventan otros).
        escenarios.append({
            "nombre": "ritmo_actual",
            "ritmo_diario": _r2(ritmo_actual),
            "dia_estimado_agotamiento": _r2(dia_agotamiento),
            "saldo_proyectado_fin_de_mes": _r2(saldo_fin),
        })
        escenarios.append({
            "nombre": "ritmo_permitido",
            "ritmo_diario": _r2(ritmo_permitido),
            "dia_estimado_agotamiento": float(dias),   # llega justo al último día
            "saldo_proyectado_fin_de_mes": 0.0,
        })

    # Reducción de gasto necesaria (solo tiene sentido si existe ritmo permitido).
    if ritmo_permitido is not None:
        reduccion_diaria = max(ritmo_actual - ritmo_permitido, 0.0)
        reduccion_pct = (reduccion_diaria / ritmo_actual * 100) if ritmo_actual > 0 else 0.0
    else:
        reduccion_diaria = None
        reduccion_pct = None

    # --- Salida estructurada ----------------------------------------------
    return {
        "resultado": {
            "estado": estado,   # agotado | sin_dias_restantes | en_riesgo | ajustado | holgado
            "saldo_restante": _r2(saldo),
            "dias_restantes": dias_restantes,
            "ritmo_actual": _r2(ritmo_actual),
            "origen_ritmo_actual": origen_ritmo,
            "ritmo_permitido": _r2(ritmo_permitido),
            "reduccion_diaria_necesaria": _r2(reduccion_diaria),
            "reduccion_porcentual": _r2(reduccion_pct),
            "dia_estimado_agotamiento": _r2(dia_agotamiento),
            "dia_calendario_agotamiento": dia_calendario,
            "saldo_proyectado_fin_de_mes": _r2(saldo_fin),
            "escenarios": escenarios,
            "mensaje": mensaje,
        },
        "formula": {
            "saldo_restante": "saldo = presupuesto_total - gastado_hasta_hoy",
            "dias_restantes": "dias_restantes = dias_mes - dia_actual",
            "ritmo_actual": "ritmo_actual = gastado_hasta_hoy / dia_actual (si no se indica)",
            "ritmo_permitido": "ritmo_permitido = saldo / dias_restantes",
            "dia_estimado_agotamiento": "S(t) = saldo - ritmo_actual*(t - dia_actual) = 0  =>  t = dia_actual + saldo / ritmo_actual",
            "saldo_proyectado_fin_de_mes": "saldo - ritmo_actual * dias_restantes",
        },
        "unidades": {
            "saldo_restante": MONEDA,
            "ritmo_actual": f"{MONEDA}/día",
            "ritmo_permitido": f"{MONEDA}/día",
            "reduccion_diaria_necesaria": f"{MONEDA}/día",
            "reduccion_porcentual": "% del ritmo actual",
            "dias_restantes": "días",
            "dia_estimado_agotamiento": "día del mes (1 = primer día; admite decimales)",
            "dia_calendario_agotamiento": "día del mes (entero)",
            "saldo_proyectado_fin_de_mes": MONEDA,
        },
        "supuestos": [
            "El ritmo de gasto diario se mantiene constante hasta fin de mes.",
            "No hay ingresos adicionales ni gastos extraordinarios durante el resto del mes.",
            f"El mes tiene {dias} días y 'dia_actual' cuenta los días transcurridos, incluido hoy.",
            "Los datos los ingresó el usuario y no se verificaron con ninguna fuente externa.",
            AVISO_EDUCATIVO,
        ],
        "entradas": {
            "presupuesto_total": presupuesto,
            "gastado_hasta_hoy": gastado,
            "dia_actual": dia,
            "dias_mes": dias,
            "ritmo_diario_actual": ritmo_indicado,
        },
    }


if __name__ == "__main__":
    # Demostración rápida con los valores del ejemplo del proyecto (datos ilustrativos).
    import json

    ejemplo = alerta_fin_de_mes(
        presupuesto_total=1500, gastado_hasta_hoy=500, dia_actual=10, dias_mes=30,
        ritmo_diario_actual=60,
    )
    print(json.dumps(ejemplo, ensure_ascii=False, indent=2))
