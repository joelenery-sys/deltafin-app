"""Asistente híbrido (opcional) del Agente Financiero Matemático (Delta Fin).

Capa OPCIONAL de asistencia conectada sobre el núcleo local. Permite que un
proveedor de IA externo (inyectado por quien llama) haga solo dos tareas de
lenguaje:

  1. INTERPRETAR una consulta en lenguaje natural y PROPONER parámetros
     (presupuesto, período, día, ritmo) y gastos a registrar.
  2. REDACTAR una explicación contextualizada del resultado.

Regla estricta: «el cálculo decide y el lenguaje explica».
  - La IA NUNCA calcula ni modifica números. Todo cálculo pasa por
    `agente_local.evaluar_mes_desde_respaldo` y todo guardado por `RespaldoLocal`.
  - Toda cifra que proponga la IA como entrada debe aparecer literalmente en la
    consulta del usuario; toda cifra de su redacción debe existir en el
    resultado del núcleo. Si no, se descarta y se usa el modo local.
  - Los gastos propuestos NO se guardan solos: requieren llamar a
    `guardar_gastos_propuestos` (confirmación explícita).

Fallback automático al modo 100 % local cuando: `habilitar_online` es False,
no hay conexión (`hay_conexion` falso o None), falta proveedor
(`proveedor_ia is None`), el proveedor lanza una excepción o devuelve
propuestas/cifras inconsistentes. El aviso educativo se conserva siempre.

Este módulo NO abre conexiones de red: la conectividad y el proveedor los
decide y aporta quien lo usa (p. ej. la interfaz). Si se activa el modo
online, la consulta y un resumen de las cifras del resultado se entregan al
proveedor; el libro de gastos completo nunca se envía.
"""

from __future__ import annotations

import copy
import math
import re
from datetime import date
from typing import Any, Callable, Protocol

from agente_local import NIVELES, evaluar_mes_desde_respaldo
from calculos_finanzas import AVISO_EDUCATIVO, EntradaInvalidaError
from respaldo_local import RespaldoLocal

__all__ = ["ProveedorIA", "INSTRUCCIONES_REDACCION", "asistir", "guardar_gastos_propuestos"]

# Instrucciones que el proveedor recibe en `contexto["instrucciones"]`.
INSTRUCCIONES_REDACCION = (
    "Redacta en español, adaptado al nivel indicado. NO calcules, NO redondees y NO "
    "agregues ni cambies cifras: usa únicamente las que aparecen en el contexto. "
    "No des asesoría financiera."
)

_REQUERIDOS = ("presupuesto_total", "anio_mes", "dia_actual")
_PATRON_ANIO_MES = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
_MESES = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
          "septiembre", "octubre", "noviembre", "diciembre")
_TOLERANCIA = 0.005   # las cifras del núcleo se muestran con 2 decimales


class ProveedorIA(Protocol):
    """Contrato mínimo del proveedor de IA (se inyecta; no se incluye ninguno)."""

    def interpretar(self, consulta: str, nivel: str) -> dict:
        """Devuelve una propuesta: claves opcionales `presupuesto_total`, `anio_mes`,
        `dia_actual`, `ritmo_diario_actual` y `gastos` (lista de dicts con
        fecha, monto, categoria, tipo, observacion)."""

    def redactar(self, contexto: dict) -> str:
        """Devuelve el texto explicativo usando solo las cifras del contexto."""


class _PropuestaInvalidaError(ValueError):
    """Propuesta o texto de la IA inconsistente con la consulta o con el núcleo (uso interno)."""


# ---------------------------------------------------------------------------
# Lectura de cifras en texto (para verificar a la IA, nunca para calcular)
# ---------------------------------------------------------------------------

_TOKEN_NUMERO = re.compile(r"\d[\d.,]*\d|\d")


def _candidatos(token: str) -> set[float]:
    """Valores posibles de un token numérico ('1.000,00', '1,000.5', '26,67', '1500')."""
    c: set[float] = set()
    try:
        if "." in token and "," in token:
            decimal = "." if token.rfind(".") > token.rfind(",") else ","
            miles = "," if decimal == "." else "."
            c.add(float(token.replace(miles, "").replace(decimal, ".")))
        elif "." in token or "," in token:
            sep = "." if "." in token else ","
            if token.count(sep) > 1:
                c.add(float(token.replace(sep, "")))                 # 1.234.567
                c.update(float(p) for p in token.split(sep) if p.isdigit())   # lista '1,2,3'
            else:
                entero, frac = token.split(sep)
                c.add(float(f"{entero}.{frac}"))                     # decimal
                if len(frac) == 3:
                    c.add(float(entero + frac))                      # separador de miles
        else:
            c.add(float(token))
    except ValueError:
        pass
    return c


def _tokens(texto: str) -> list[set[float]]:
    return [_candidatos(t) for t in _TOKEN_NUMERO.findall(texto)]


def _cerca(a: float, b: float) -> bool:
    return abs(a - b) <= _TOLERANCIA + 1e-9


def _reunir_numeros(obj: Any, destino: set[float]) -> None:
    """Junta todos los números (valores absolutos) de una estructura anidada."""
    if isinstance(obj, bool):
        return
    if isinstance(obj, (int, float)):
        if math.isfinite(obj):
            destino.add(abs(float(obj)))
    elif isinstance(obj, str):
        for cands in _tokens(obj):
            destino |= cands
    elif isinstance(obj, dict):
        for v in obj.values():
            _reunir_numeros(v, destino)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _reunir_numeros(v, destino)


def _esta_permitido(valor: float, permitidos: set[float]) -> bool:
    return any(_cerca(abs(valor), p) for p in permitidos)


# ---------------------------------------------------------------------------
# Validación de lo que propone la IA
# ---------------------------------------------------------------------------

def _numero_citado(nombre: str, valor: Any, citados: set[float], entero: bool = False) -> float | int:
    """Acepta un número propuesto solo si es válido y aparece en la consulta."""
    tipo_ok = isinstance(valor, int) if entero else isinstance(valor, (int, float))
    if isinstance(valor, bool) or not tipo_ok or not math.isfinite(valor):
        raise _PropuestaInvalidaError(f"'{nombre}' propuesto por la IA no es un número válido: {valor!r}.")
    if not _esta_permitido(float(valor), citados):
        raise _PropuestaInvalidaError(f"'{nombre}'={valor!r} propuesto por la IA no aparece en la consulta.")
    return valor if entero else float(valor)


def _periodo_citado(anio_mes: Any, consulta: str) -> str:
    coincide = _PATRON_ANIO_MES.match(anio_mes) if isinstance(anio_mes, str) else None
    if not coincide:
        raise _PropuestaInvalidaError(f"'anio_mes' propuesto por la IA no tiene formato AAAA-MM: {anio_mes!r}.")
    anio, mes = int(coincide.group(1)), int(coincide.group(2))
    t = consulta.lower()
    formas = (anio_mes, f"{mes}/{anio}", f"{mes:02d}/{anio}")
    if not (any(f in t for f in formas) or (str(anio) in t and _MESES[mes - 1] in t)):
        raise _PropuestaInvalidaError(f"El período {anio_mes!r} propuesto por la IA no aparece en la consulta.")
    return anio_mes


def _validar_gasto(g: Any, citados: set[float]) -> dict:
    if not isinstance(g, dict):
        raise _PropuestaInvalidaError("Un gasto propuesto por la IA no es un diccionario.")
    fecha, cat, tipo = g.get("fecha"), g.get("categoria"), g.get("tipo")
    obs = g.get("observacion", "")
    try:
        fecha_iso = date.fromisoformat(fecha.strip()).isoformat()
    except (AttributeError, ValueError):
        raise _PropuestaInvalidaError(f"Fecha de gasto propuesta inválida: {fecha!r}.") from None
    if not all(isinstance(x, str) and x.strip() for x in (cat, tipo)) or not isinstance(obs, str):
        raise _PropuestaInvalidaError("Un gasto propuesto necesita 'categoria' y 'tipo' de texto no vacíos.")
    monto = _numero_citado("monto", g.get("monto"), citados)
    return {"fecha": fecha_iso, "monto": monto, "categoria": cat.strip(),
            "tipo": tipo.strip(), "observacion": obs.strip()}


def _validar_propuesta(propuesta: Any, consulta: str) -> tuple[dict, list[dict]]:
    """Devuelve (parámetros, gastos) ya verificados. Cualquier inconsistencia lanza error."""
    if not isinstance(propuesta, dict):
        raise _PropuestaInvalidaError("La propuesta de la IA no es un diccionario.")
    citados: set[float] = set()
    _reunir_numeros(consulta, citados)

    params: dict[str, Any] = {}
    for clave in ("presupuesto_total", "ritmo_diario_actual"):
        if propuesta.get(clave) is not None:
            params[clave] = _numero_citado(clave, propuesta[clave], citados)
    if propuesta.get("dia_actual") is not None:
        params["dia_actual"] = _numero_citado("dia_actual", propuesta["dia_actual"], citados, entero=True)
    if propuesta.get("anio_mes") is not None:
        params["anio_mes"] = _periodo_citado(propuesta["anio_mes"], consulta)

    crudos = propuesta.get("gastos") or []
    if not isinstance(crudos, (list, tuple)):
        raise _PropuestaInvalidaError("'gastos' propuestos por la IA debe ser una lista.")
    return params, [_validar_gasto(g, citados) for g in crudos]


def _validar_texto(texto: Any, resultado: dict, consulta: str) -> str:
    """Acepta la redacción solo si todas sus cifras existen en el resultado del núcleo."""
    if not isinstance(texto, str) or not texto.strip():
        raise _PropuestaInvalidaError("La IA no devolvió un texto de explicación.")
    permitidos: set[float] = set()
    _reunir_numeros(resultado, permitidos)
    _reunir_numeros(consulta, permitidos)
    for candidatos in _tokens(texto):
        if candidatos and not any(_esta_permitido(c, permitidos) for c in candidatos):
            raise _PropuestaInvalidaError(
                f"La redacción de la IA contiene cifras que no están en el resultado del núcleo ({sorted(candidatos)})."
            )
    texto = texto.strip()
    return texto if AVISO_EDUCATIVO in texto else f"{texto}\n{AVISO_EDUCATIVO}"


# ---------------------------------------------------------------------------
# Decisión de modo
# ---------------------------------------------------------------------------

def _hay_conexion(valor: Any) -> bool:
    """Solo `True` cuenta como conexión. Admite un callable que la consulte (errores = sin conexión)."""
    if callable(valor):
        try:
            return valor() is True
        except Exception:  # noqa: BLE001
            return False
    return valor is True


def _motivo_local(habilitar_online: bool, hay_conexion: Any, proveedor_ia: Any) -> str | None:
    """Motivo por el que se usa el modo local, o None si el modo online puede intentarse."""
    if habilitar_online is not True:
        return "Modo online deshabilitado (habilitar_online=False): se usa el modo local."
    if not _hay_conexion(hay_conexion):
        return "Sin conexión: se usa el modo local."
    if proveedor_ia is None:
        return "No hay proveedor de IA configurado: se usa el modo local."
    return None


def _validar_nivel(nivel: Any) -> str:
    normalizado = nivel.strip().lower() if isinstance(nivel, str) else None
    if normalizado not in NIVELES:
        raise EntradaInvalidaError(f"'nivel' debe ser uno de {list(NIVELES)}; se recibió {nivel!r}.")
    return normalizado


def _describir(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"


# ---------------------------------------------------------------------------
# Función principal
# ---------------------------------------------------------------------------

def asistir(
    respaldo: RespaldoLocal,
    consulta: str = "",
    *,
    nivel: str = "intermedio",
    presupuesto_total: float | None = None,
    anio_mes: str | None = None,
    dia_actual: int | None = None,
    ritmo_diario_actual: float | None = None,
    habilitar_online: bool = False,
    hay_conexion: bool | Callable[[], bool] | None = None,
    proveedor_ia: ProveedorIA | None = None,
) -> dict:
    """Evalúa el mes con el núcleo y, si es posible, redacta con ayuda de una IA.

    Los parámetros explícitos tienen prioridad; la IA solo completa los que faltan
    (y solo con cifras citadas en `consulta`). Sin IA, los tres datos
    `presupuesto_total`, `anio_mes` y `dia_actual` deben indicarse explícitamente.

    Devuelve un diccionario con:
      `modo` ('hibrido' si se usó la redacción de la IA; 'local' en otro caso),
      `motivo_fallback` (None o texto con la causa), `nivel`,
      `evaluacion` (resultado EXACTO de `evaluar_mes_desde_respaldo`),
      `explicacion` (texto final), `explicacion_local` (texto del núcleo),
      `parametros` y `origen_parametros` ('usuario' | 'ia'),
      `gastos_propuestos` (sin guardar) y `aviso` (AVISO_EDUCATIVO).

    Lanza EntradaInvalidaError si faltan datos o son inválidos, y TypeError si
    `respaldo` no es un RespaldoLocal. Los errores del proveedor nunca se propagan.
    """
    if not isinstance(respaldo, RespaldoLocal):
        raise TypeError("'respaldo' debe ser una instancia de RespaldoLocal.")
    if not isinstance(consulta, str):
        raise EntradaInvalidaError(f"'consulta' debe ser texto; se recibió {consulta!r}.")
    nivel_ok = _validar_nivel(nivel)

    explicitos = {k: v for k, v in {
        "presupuesto_total": presupuesto_total, "anio_mes": anio_mes,
        "dia_actual": dia_actual, "ritmo_diario_actual": ritmo_diario_actual,
    }.items() if v is not None}

    motivo = _motivo_local(habilitar_online, hay_conexion, proveedor_ia)

    # --- Fase 1 (online): interpretar la consulta y proponer datos ------------
    params_ia: dict[str, Any] = {}
    gastos: list[dict] = []
    if motivo is None and consulta.strip():
        try:
            params_ia, gastos = _validar_propuesta(proveedor_ia.interpretar(consulta, nivel_ok), consulta)
        except Exception as exc:  # noqa: BLE001 — cualquier fallo del proveedor => modo local
            params_ia, gastos = {}, []
            motivo = f"Fallo o propuesta inconsistente del proveedor de IA al interpretar ({_describir(exc)})."

    # --- Núcleo: SIEMPRE decide el cálculo -------------------------------------
    def evaluar(parametros: dict) -> dict:
        faltan = [k for k in _REQUERIDOS if k not in parametros]
        if faltan:
            raise EntradaInvalidaError(
                f"Faltan datos para evaluar: {', '.join(faltan)}. Indíquelos explícitamente "
                "(el modo local no interpreta texto libre)."
            )
        return evaluar_mes_desde_respaldo(respaldo, nivel=nivel_ok, **parametros)

    usados = {**{k: v for k, v in params_ia.items() if k not in explicitos}, **explicitos}
    origen = {k: ("usuario" if k in explicitos else "ia") for k in usados}
    try:
        res = evaluar(usados)
    except EntradaInvalidaError:
        if "ia" not in origen.values():
            raise
        # El núcleo rechazó datos propuestos por la IA: se descartan y se reintenta solo con los del usuario.
        motivo = motivo or "El núcleo rechazó los parámetros propuestos por la IA."
        usados, origen, gastos = dict(explicitos), {k: "usuario" for k in explicitos}, []
        res = evaluar(usados)

    # --- Fase 2 (online): redactar, verificando que no se alteró ninguna cifra --
    explicacion, modo = res["explicacion"], "local"
    if motivo is None:
        try:
            contexto = copy.deepcopy({
                "nivel": nivel_ok, "consulta": consulta, "periodo": res["periodo"],
                "resultado": res["resultado"], "gastado_hasta_hoy": res["gastado_hasta_hoy"],
                "num_gastos": res["num_gastos"], "explicacion_local": res["explicacion"],
                "aviso": AVISO_EDUCATIVO, "instrucciones": INSTRUCCIONES_REDACCION,
            })
            explicacion = _validar_texto(proveedor_ia.redactar(contexto), res, consulta)
            modo = "hibrido"
        except Exception as exc:  # noqa: BLE001
            motivo = f"Fallo o cifras inconsistentes del proveedor de IA al redactar ({_describir(exc)})."

    return {
        "modo": modo, "motivo_fallback": motivo, "nivel": res["nivel"],
        "evaluacion": res, "explicacion": explicacion, "explicacion_local": res["explicacion"],
        "parametros": usados, "origen_parametros": origen,
        "gastos_propuestos": gastos, "aviso": AVISO_EDUCATIVO,
    }


def guardar_gastos_propuestos(respaldo: RespaldoLocal, gastos: list[dict]) -> list[int]:
    """Guarda, con confirmación explícita de quien llama, los gastos propuestos.

    Todo el guardado y su validación los hace `RespaldoLocal.agregar_gasto`
    (puede lanzar DatoInvalidoError). Devuelve los ids creados.
    """
    if not isinstance(respaldo, RespaldoLocal):
        raise TypeError("'respaldo' debe ser una instancia de RespaldoLocal.")
    return [respaldo.agregar_gasto(**g) for g in gastos]
