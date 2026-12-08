"""Agente de negocio del Agente Financiero Matemático (Delta Fin).

Conecta el motor determinista `analizador_negocio.analizar_negocio` con el flujo
conversacional. Principio de diseño: «el cálculo decide y el lenguaje explica».

Qué hace este módulo
  1. INTERPRETA una consulta de negocio (márgenes, costos fijos y variables, punto
     de equilibrio, proyección operativa y escenarios What-If) de forma local y
     determinista: solo extrae cifras escritas literalmente en el texto.
  2. DETECTA los datos que faltan y los informa; nunca inventa ni estima una cifra.
  3. DELEGA todo el cálculo en `analizar_negocio` (nombres de parámetros idénticos
     a los del motor: `precio_unitario`, `costo_variable_unitario`, `costos_fijos`,
     `unidades_proyectadas`, `escenarios`).
  4. REDACTA la respuesta directa, los indicadores clave y la explicación por nivel
     (`principiante`, `intermedio`, `experto`) usando únicamente cifras del motor.

Modo 100 % local: sin red, sin proveedor de IA, sin leer archivos. Es el modo por
defecto y el de respaldo ante cualquier fallo.

Modo híbrido (opcional): un proveedor de IA inyectado por quien llama puede
(a) proponer parámetros y (b) redactar la explicación. Toda cifra propuesta como
entrada debe aparecer literalmente en la consulta y toda cifra de su redacción debe
existir en el resultado del motor; si no, se descarta y se usa el modo local.

Este módulo NO recibe ni usa `RespaldoLocal`: no lee ni escribe gastos. Cualquier
escritura en el respaldo sigue pasando por `asistente_hibrido.guardar_gastos_propuestos`
con confirmación explícita. No usa internet; el proveedor y la conectividad los
aporta quien lo usa.
"""

from __future__ import annotations

import copy
import math
import re
import unicodedata
from typing import Any, Callable, Protocol

from agente_local import NIVELES
from analizador_negocio import EntradaInvalidaError as _ErrorDelMotor
from analizador_negocio import analizar_negocio
from asistente_hibrido import (
    INSTRUCCIONES_REDACCION,
    _describir,
    _esta_permitido,
    _motivo_local,
    _reunir_numeros,
    _validar_nivel,
    _validar_texto,
)
from calculos_finanzas import AVISO_EDUCATIVO, MONEDA, EntradaInvalidaError

__all__ = [
    "CLAVES_ESCENARIO", "INTENCIONES", "MAGNITUDES_ESCENARIO", "PARAMETROS_REQUERIDOS",
    "ProveedorNegocioIA", "asistir_negocio", "interpretar_consulta_negocio",
]

# --- Nomenclatura única (idéntica a la de `analizar_negocio`) -------------------
PARAMETROS_REQUERIDOS = ("precio_unitario", "costo_variable_unitario", "costos_fijos")
# (clave absoluta, clave de variación porcentual) de cada magnitud que un escenario puede cambiar.
MAGNITUDES_ESCENARIO = (
    ("precio_unitario", "variacion_precio_pct"),
    ("costo_variable_unitario", "variacion_costo_variable_pct"),
    ("costos_fijos", "variacion_costos_fijos_pct"),
    ("unidades_proyectadas", "variacion_unidades_pct"),
)
CLAVES_ESCENARIO = frozenset({"nombre"} | {k for par in MAGNITUDES_ESCENARIO for k in par})
INTENCIONES = ("margen", "costos", "punto_equilibrio", "proyeccion", "what_if")

ETIQUETAS_PARAMETRO = {
    "precio_unitario": f"precio unitario ({MONEDA}/unidad)",
    "costo_variable_unitario": f"costo variable unitario ({MONEDA}/unidad)",
    "costos_fijos": f"costos fijos del periodo ({MONEDA})",
    "unidades_proyectadas": "unidades proyectadas (unidades)",
}
_ETIQUETA_MAGNITUD = {
    "precio_unitario": "Precio", "costo_variable_unitario": "Costo variable",
    "costos_fijos": "Costos fijos", "unidades_proyectadas": "Unidades",
}
_VARIACION_DE = {abs_: var for abs_, var in MAGNITUDES_ESCENARIO}


class ProveedorNegocioIA(Protocol):
    """Contrato mínimo del proveedor de IA para negocio (se inyecta; no se incluye ninguno)."""

    def interpretar_negocio(self, consulta: str, nivel: str) -> dict:
        """Devuelve una propuesta: claves opcionales `precio_unitario`, `costo_variable_unitario`,
        `costos_fijos`, `unidades_proyectadas` y `escenarios` (lista de dicts con `nombre` y
        cambios absolutos o porcentuales, con las claves del motor)."""

    def redactar_negocio(self, contexto: dict) -> str:
        """Devuelve el texto explicativo usando solo las cifras del contexto."""


class _PropuestaInvalidaError(ValueError):
    """Propuesta de la IA inconsistente con la consulta o con el motor (uso interno)."""


# ---------------------------------------------------------------------------
# Lectura local y determinista de la consulta (solo cifras escritas literalmente)
# ---------------------------------------------------------------------------

def _normalizar(texto: str) -> str:
    """Minúsculas, sin tildes y con el signo menos unificado (solo para reconocer palabras clave)."""
    t = unicodedata.normalize("NFKD", texto.lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    return t.replace("\u2212", "-").replace("\u2013", "-")


def _es_miles(texto: str, sep: str) -> bool:
    """True si `texto` agrupa de a tres con `sep` (p. ej. '1.234.567')."""
    return re.fullmatch(r"\d{1,3}(?:" + re.escape(sep) + r"\d{3})+", texto) is not None


def _leer_numero(token: str) -> float | None:
    """Lee un número con la convención de la app (punto = miles, coma = decimales).

    Devuelve None si la cifra es ambigua o está mal formada (p. ej. '1,500'): nunca se adivina.
    """
    if "." in token and "," in token:
        dec = "." if token.rfind(".") > token.rfind(",") else ","
        mil = "," if dec == "." else "."
        entera, frac = token.rsplit(dec, 1)
        if not frac.isdigit() or not _es_miles(entera, mil):
            return None
        return float(entera.replace(mil, "") + "." + frac)
    for sep in (".", ","):
        if sep not in token:
            continue
        if token.count(sep) > 1:
            return float(token.replace(sep, "")) if _es_miles(token, sep) else None
        entera, frac = token.split(sep)
        if not (entera.isdigit() and frac.isdigit()):
            return None
        if len(frac) == 3 and entera != "0" and len(entera) <= 3:
            # '1.500' = mil quinientos (convención de la app); '1,500' es ambiguo.
            return float(entera + frac) if sep == "." else None
        return float(f"{entera}.{frac}")
    return float(token) if token.isdigit() else None


_NUM = r"(?P<num>\d[\d.,]*\d|\d)"
_FIN_NUM = r"(?![\d.,]*\d)(?!\s*(?:%|por\s*ciento))"      # la cifra termina ahí y no es un porcentaje
_MON = r"(?:bs\.?\s*|\$\s*)?"
_ART = r"(?:(?:el|la|los|las|mi|mis|un|una)\s+)?"
_MAG = (r"(?:(?P<m_cv>costos?\s+variables?(?:\s+unitarios?)?)"
        r"|(?P<m_cf>costos?\s+fijos?)"
        r"|(?P<m_pr>precios?(?:\s+de\s+venta)?(?:\s+unitario)?)"
        r"|(?P<m_un>unidades|ventas|volumen(?:\s+de\s+ventas)?|cantidad\s+vendida))")
_GRUPOS_MAG = (("m_cv", "costo_variable_unitario"), ("m_cf", "costos_fijos"),
               ("m_pr", "precio_unitario"), ("m_un", "unidades_proyectadas"))
_SUBE = (r"(?:subir|sube|suben|subo|subiera|subiese|subiria|aumentar|aumenta|aumentan|aumento|aumentara|"
         r"aumentaria|crece|crecen|crecer|incrementar|incrementa|incrementan|incremento|incrementaria)")
_BAJA = (r"(?:bajar|baja|bajan|bajo|bajara|bajaria|reducir|reduce|reducen|reduzco|redujera|reduciria|"
         r"disminuir|disminuye|disminuyen|disminuyo|disminuyera|disminuiria|cae|caen|caer|caeria|"
         r"recortar|recorto)")
_PCT = r"\s*(?:%|por\s*ciento)"

# Escenarios What-If (solo estas formas; cada cambio mencionado es un escenario independiente).
_ESC_VERBO_PRIMERO = re.compile(
    rf"(?:(?P<sube>{_SUBE})|(?P<baja>{_BAJA}))\s+{_ART}{_MAG}\s+(?:un\s+|en\s+|de\s+)?{_NUM}{_PCT}")
_ESC_MAGNITUD_PRIMERO = re.compile(
    rf"{_ART}{_MAG}\s+(?:se\s+)?(?:(?P<sube>{_SUBE})|(?P<baja>{_BAJA}))\s+(?:un\s+|en\s+|de\s+)?{_NUM}{_PCT}")
_ESC_CON_SIGNO = re.compile(rf"{_MAG}\s*(?P<signo>[+-])\s*{_NUM}\s*%")
_ESC_ABSOLUTO = re.compile(
    rf"\bsi\s+{_ART}{_MAG}\s+(?:fuera|fueran|fuese|fuesen|seria|serian|es|son|pasa|pasan|pasara|pasase|llega|llegara|llegase|queda|quedara|"
    rf"sube|baja|subiera|bajara|aumenta|disminuye|aumentara|disminuyera|se\s+ubica|se\s+ubicara)"
    rf"(?:\s+(?:a|en|de|hasta))?\s+{_MON}{_NUM}{_FIN_NUM}")

_RELLENO = (r"(?:(?:de|del|es|son|sera|igual|a|en|por|cuesta|cuestan|aproximadamente|unos|unas|unidad)"
            r"(?:\s+|\s*[:=]\s*)){0,3}")
_SEP = rf"(?:\s*[:=]\s*|\s+){_RELLENO}{_MON}"
_BASE = {
    "precio_unitario": (
        re.compile(rf"\bprecios?(?:\s+de\s+venta)?(?:\s+unitario)?{_SEP}{_NUM}{_FIN_NUM}"),
    ),
    "costo_variable_unitario": (
        re.compile(rf"\bcostos?\s+variables?(?:\s+unitarios?)?{_SEP}{_NUM}{_FIN_NUM}"),
        re.compile(rf"{_MON}{_NUM}\s*(?:bs\.?|bolivianos)?\s+(?:de\s+)?costos?\s+variables?"),
    ),
    "costos_fijos": (
        re.compile(rf"\bcostos?\s+fijos?(?:\s+(?:mensuales?|del\s+periodo|por\s+periodo|del\s+mes))?"
                   rf"{_SEP}{_NUM}{_FIN_NUM}"),
        re.compile(rf"{_MON}{_NUM}\s*(?:bs\.?|bolivianos)?\s+(?:de\s+)?costos?\s+fijos?"),
    ),
    "unidades_proyectadas": (
        re.compile(rf"\b(?:vender|vendo|vendere|vendiendo|vendemos|venderia|proyecto|proyectamos|produzco|"
                   rf"ventas\s+(?:proyectadas\s+)?de|proyeccion\s+de)\s+(?:unas\s+|unos\s+|aproximadamente\s+)?"
                   rf"{_NUM}\s+(?:unidades|unidad|piezas|pieza|productos|producto)"),
        re.compile(rf"\bunidades\s+proyectadas(?:\s*[:=]\s*|\s+(?:de|son|es)\s+|\s+){_NUM}{_FIN_NUM}"),
    ),
}
_ETIQUETA_BASE = {k: v for k, v in ETIQUETAS_PARAMETRO.items()}

_PALABRAS_INTENCION = {
    "margen": r"\bmargen(?:es)?\b|contribucion|rentabilidad",
    "costos": r"costos?\s+(?:fijos?|variables?)|estructura\s+de\s+costos",
    "punto_equilibrio": r"equilibrio|break\s*-?\s*even|cubrir\s+(?:los\s+)?costos",
    "proyeccion": r"proyecci|utilidad|ganancia|perdida|beneficio|ingresos?|resultado\s+operativo",
    "what_if": r"what\s*-?\s*if|que\s+pasa(?:ria)?\s+si|que\s+ocurre(?:ria)?\s+si|escenarios?|simul",
}


def _magnitud_de(m: re.Match) -> str:
    return next(clave for grupo, clave in _GRUPOS_MAG if m.group(grupo))


def _enmascarar(texto: str, m: re.Match) -> str:
    """Tapa con espacios lo ya reconocido para que ningún patrón posterior lo reutilice."""
    return texto[:m.start()] + " " * (m.end() - m.start()) + texto[m.end():]


def interpretar_consulta_negocio(consulta: str) -> dict:
    """Extrae de `consulta` las cifras escritas literalmente (sin red, sin IA, sin inventar nada).

    Reconoce `precio ... N`, `costo variable ... N`, `costos fijos ... N`, `vender N unidades`,
    `unidades proyectadas N` y escenarios What-If con variación porcentual («si el precio sube
    10 %», «costos fijos -5 %») o valor absoluto («si el precio fuera 60»). Cada cambio mencionado
    se convierte en un escenario independiente. Si una cifra es ambigua o aparecen valores
    distintos para el mismo dato, NO se usa y se informa en `avisos`.

    Devuelve `parametros` (dict con las claves del motor), `escenarios` (lista de dicts del
    motor), `intenciones` (subconjunto de INTENCIONES) y `avisos` (lista de textos).
    """
    if not isinstance(consulta, str):
        raise EntradaInvalidaError(f"'consulta' debe ser texto; se recibió {consulta!r}.")
    t = _normalizar(consulta)
    avisos: list[str] = []
    escenarios: list[dict] = []
    vistos: set[tuple] = set()

    def agregar(clave_abs: str, valor_token: str, signo: int | None, absoluto: bool) -> None:
        valor = _leer_numero(valor_token)
        if valor is None:
            avisos.append(f"La cifra {valor_token!r} de un escenario es ambigua (punto o coma como separador); "
                          "escríbala sin separador de miles. No se creó ese escenario.")
            return
        etiqueta = _ETIQUETA_MAGNITUD[clave_abs]
        if absoluto:
            esc = {"nombre": f"{etiqueta} {valor_token}", clave_abs: valor}
        else:
            firmado = valor if signo > 0 else -valor
            esc = {"nombre": f"{etiqueta} {'+' if signo > 0 else '-'}{valor_token} %",
                   _VARIACION_DE[clave_abs]: firmado}
        huella = (clave_abs, absoluto, esc[clave_abs] if absoluto else esc[_VARIACION_DE[clave_abs]])
        if huella not in vistos:
            vistos.add(huella)
            escenarios.append(esc)

    for patron in (_ESC_VERBO_PRIMERO, _ESC_MAGNITUD_PRIMERO, _ESC_CON_SIGNO):
        for m in list(patron.finditer(t)):
            signo = (-1 if m.groupdict().get("baja") or m.groupdict().get("signo") == "-" else 1)
            agregar(_magnitud_de(m), m.group("num"), signo, absoluto=False)
        t = patron.sub(lambda m: " " * len(m.group(0)), t)
    for m in list(_ESC_ABSOLUTO.finditer(t)):
        agregar(_magnitud_de(m), m.group("num"), None, absoluto=True)
    t = _ESC_ABSOLUTO.sub(lambda m: " " * len(m.group(0)), t)

    parametros: dict[str, float] = {}
    sin_datos = t                      # texto sin las cifras reconocidas: de ahí sale la intención
    for clave, patrones in _BASE.items():
        valores: set[float] = set()
        for patron in patrones:
            for m in patron.finditer(t):
                sin_datos = _enmascarar(sin_datos, m)
                v = _leer_numero(m.group("num"))
                if v is None:
                    avisos.append(f"La cifra {m.group('num')!r} de «{_ETIQUETA_BASE[clave]}» es ambigua "
                                  "(punto o coma como separador); escríbala sin separador de miles "
                                  "(p. ej. 1500 o 1500,50). No se usó.")
                else:
                    valores.add(v)
        if len(valores) == 1:
            parametros[clave] = next(iter(valores))
        elif len(valores) > 1:
            avisos.append(f"La consulta menciona valores distintos para «{_ETIQUETA_BASE[clave]}»; "
                          "no se usó ninguno. Indique uno solo.")

    intenciones = [i for i in INTENCIONES
                   if re.search(_PALABRAS_INTENCION[i], sin_datos) or (i == "what_if" and escenarios)]
    if len(escenarios) > 1:
        avisos.append("Cada cambio mencionado se evaluó como un escenario independiente; para combinar "
                      "varios cambios en un mismo escenario use el parámetro `escenarios`.")
    return {"parametros": parametros, "escenarios": escenarios, "intenciones": intenciones, "avisos": avisos}


# ---------------------------------------------------------------------------
# Verificación de lo que propone la IA (nunca se usa para calcular)
# ---------------------------------------------------------------------------

def _numero_citado(nombre: str, valor: Any, citados: set[float]) -> float:
    if isinstance(valor, bool) or not isinstance(valor, (int, float)) or not math.isfinite(valor):
        raise _PropuestaInvalidaError(f"'{nombre}' propuesto por la IA no es un número válido: {valor!r}.")
    if not _esta_permitido(float(valor), citados):
        raise _PropuestaInvalidaError(f"'{nombre}'={valor!r} propuesto por la IA no aparece en la consulta.")
    return float(valor)


def _validar_escenario_ia(esc: Any, citados: set[float]) -> dict:
    if not isinstance(esc, dict):
        raise _PropuestaInvalidaError("Un escenario propuesto por la IA no es un diccionario.")
    desconocidas = set(esc) - CLAVES_ESCENARIO
    if desconocidas:
        raise _PropuestaInvalidaError(f"Escenario con claves desconocidas: {sorted(map(str, desconocidas))}.")
    nombre = esc.get("nombre")
    if not isinstance(nombre, str) or not nombre.strip():
        raise _PropuestaInvalidaError("Un escenario propuesto por la IA necesita un 'nombre' de texto.")
    salida: dict[str, Any] = {"nombre": nombre.strip()}
    for clave, valor in esc.items():
        if clave != "nombre":
            salida[clave] = _numero_citado(f"{clave} ({nombre.strip()})", valor, citados)
    return salida


def _validar_propuesta(propuesta: Any, consulta: str) -> tuple[dict, list[dict] | None]:
    """Devuelve (parámetros, escenarios) verificados. Cualquier inconsistencia lanza error."""
    if not isinstance(propuesta, dict):
        raise _PropuestaInvalidaError("La propuesta de la IA no es un diccionario.")
    citados: set[float] = set()
    _reunir_numeros(consulta, citados)
    params = {k: _numero_citado(k, propuesta[k], citados)
              for k in (*PARAMETROS_REQUERIDOS, "unidades_proyectadas") if propuesta.get(k) is not None}
    crudos = propuesta.get("escenarios")
    if crudos is None:
        return params, None
    if not isinstance(crudos, (list, tuple)):
        raise _PropuestaInvalidaError("'escenarios' propuestos por la IA debe ser una lista.")
    return params, [_validar_escenario_ia(e, citados) for e in crudos]


# ---------------------------------------------------------------------------
# Presentación (formato únicamente; todas las cifras vienen del motor)
# ---------------------------------------------------------------------------

def _fmt(x: float) -> str:
    """Formato español 1.234,56."""
    return f"{x:,.2f}".replace(",", "§").replace(".", ",").replace("§", ".")


def _fmt_con_signo(x: float) -> str:
    return ("+" if x > 0 else "") + _fmt(x)


def _bs(x: float) -> str:
    return f"{_fmt(x)} {MONEDA}"


def _cantidad(x: float) -> str:
    """Unidades: sin decimales si la cifra es entera (300), con formato español si no (26,67)."""
    return str(int(x)) if float(x).is_integer() else _fmt(x)


def _valor_texto(v: Any) -> str:
    if v is None:
        return "n/d"
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return str(v) if isinstance(v, int) else _fmt(v)
    return str(v)


def _frase_equilibrio(c: dict) -> str:
    if c["estado_equilibrio"] == "no_alcanzable":
        return "el equilibrio no es alcanzable (el margen de contribución unitario es menor o igual a 0)"
    if c["estado_equilibrio"] == "sin_costos_fijos":
        return "no hay costos fijos que cubrir: el equilibrio está en 0 unidades"
    return (f"el punto de equilibrio es de {c['punto_equilibrio_unidades_enteras']} unidad(es) "
            f"({_bs(c['punto_equilibrio_ingresos'])} en ingresos)")


def _frase_proyeccion(p: dict) -> str:
    resultado = {"utilidad": "utilidad", "perdida": "pérdida", "equilibrio": "resultado en equilibrio"}[
        p["estado_proyeccion"]]
    texto = (f"con {_cantidad(p['unidades_proyectadas'])} unidades proyectadas, los ingresos son {_bs(p['ingresos'])}, "
             f"los costos totales {_bs(p['costos_totales'])} y la {resultado} operativa es "
             f"{_bs(p['utilidad_operativa'])}")
    if p["margen_operativo_pct"] is not None:
        texto += f" (margen operativo {_fmt(p['margen_operativo_pct'])} %)"
    if p["margen_seguridad_pct"] is not None:
        texto += (f"; el margen de seguridad es de {_cantidad(p['margen_seguridad_unidades'])} unidades "
                  f"({_fmt(p['margen_seguridad_pct'])} % de los ingresos)")
    return texto


def _mayuscula(s: str) -> str:
    return s[:1].upper() + s[1:]


def _respuesta_directa(res: dict, intenciones: list[str]) -> str:
    """Respuesta breve, neutral y descriptiva; solo reordena frases según la intención detectada."""
    cb = res["caso_base"]
    frases = {
        "M": (f"Con un precio de {_bs(cb['precio_unitario'])} y un costo variable de "
              f"{_bs(cb['costo_variable_unitario'])} por unidad, el margen de contribución es "
              f"{_bs(cb['margen_contribucion_unitario'])} por unidad ({_fmt(cb['margen_contribucion_pct'])} %)."),
        "E": (f"Con costos fijos de {_bs(cb['costos_fijos'])}, " + _frase_equilibrio(cb) + "."),
    }
    if cb["proyeccion"] is not None:
        frases["P"] = _mayuscula(_frase_proyeccion(cb["proyeccion"])) + "."
    if res["escenarios"]:
        partes = []
        for e in res["escenarios"]:
            parte = f"{e['nombre']}: {_frase_equilibrio(e['caso'])}"
            if e["caso"]["proyeccion"] is not None:
                d = e["diferencias_vs_base"]["utilidad_operativa"]
                parte += f"; utilidad operativa {_bs(e['caso']['proyeccion']['utilidad_operativa'])}"
                if d is not None:
                    parte += f" ({_fmt_con_signo(d)} {MONEDA} frente al caso base)"
            partes.append(parte)
        frases["W"] = "Escenarios What-If · " + " | ".join(partes) + "."
    orden_intencion = {"margen": "M", "costos": "M", "punto_equilibrio": "E", "proyeccion": "P", "what_if": "W"}
    orden: list[str] = []
    for i in intenciones:
        k = orden_intencion[i]
        if k in frases and k not in orden:
            orden.append(k)
    orden += [k for k in ("M", "E", "P", "W") if k in frases and k not in orden]
    return " ".join(frases[k] for k in orden)


def _indicadores_clave(ev: dict) -> list[dict]:
    """Indicadores del caso base tal como los entrega el motor (sin recalcular)."""
    cb, uni = ev["resultado"]["caso_base"], ev["unidades"]
    filas = [
        ("margen_contribucion_unitario", "Margen de contribución unitario", cb["margen_contribucion_unitario"]),
        ("margen_contribucion_pct", "Margen de contribución", cb["margen_contribucion_pct"]),
        ("punto_equilibrio_unidades_enteras", "Punto de equilibrio", cb["punto_equilibrio_unidades_enteras"]),
        ("punto_equilibrio_ingresos", "Ingresos de equilibrio", cb["punto_equilibrio_ingresos"]),
    ]
    p = cb["proyeccion"]
    if p is not None:
        filas.append(("utilidad_operativa", "Utilidad operativa", p["utilidad_operativa"]))
        if p["margen_seguridad_pct"] is not None:
            filas.append(("margen_seguridad_pct", "Margen de seguridad", p["margen_seguridad_pct"]))
    return [{"clave": c, "etiqueta": e, "valor": v, "unidad": uni[c]} for c, e, v in filas]


def _explicar(ev: dict, respuesta: str, nivel: str) -> str:
    """Explicación local por nivel; conserva el aviso educativo en los tres."""
    res, cb = ev["resultado"], ev["resultado"]["caso_base"]
    if nivel == "principiante":
        return f"{respuesta}\n{AVISO_EDUCATIVO}"

    claves = ["margen_contribucion_unitario", "punto_equilibrio_unidades"]
    if cb["proyeccion"] is not None:
        claves.append("utilidad_operativa")
    if res["escenarios"]:
        claves.append("escenario")
    if nivel == "intermedio":
        lineas = [respuesta, "Cómo se calculó:"]
        lineas += [f"  - {ev['formula'][c]}" for c in claves]
        lineas.append("Supuestos:")
        lineas += [f"  - {s}" for s in ev["supuestos"] if s != AVISO_EDUCATIVO]
        lineas.append(AVISO_EDUCATIVO)
        return "\n".join(lineas)

    uni = ev["unidades"]
    lineas = ["Análisis detallado del negocio (un periodo, relaciones lineales).", respuesta, "Caso base:"]
    for k, v in cb.items():
        if k != "proyeccion":
            lineas.append(f"  - {k}: {_valor_texto(v)} {uni.get(k, '')}".rstrip())
    for k, v in (cb["proyeccion"] or {}).items():
        lineas.append(f"  - {k}: {_valor_texto(v)} {uni.get(k, '')}".rstrip())
    if res["escenarios"]:
        lineas.append("Escenarios:")
        for e in res["escenarios"]:
            d = e["diferencias_vs_base"]
            extra = [f"{k} {_fmt_con_signo(d[k])}" for k in ("margen_contribucion_unitario", "utilidad_operativa")
                     if d.get(k) is not None]
            lineas.append(f"  - {e['nombre']} ({', '.join(f'{k}: {o}' for k, o in e['origen_parametros'].items())})"
                          + (f" · diferencias vs base: {'; '.join(extra)}" if extra else ""))
    lineas.append("Fórmulas:")
    lineas += [f"  - {k}: {v}" for k, v in ev["formula"].items()]
    lineas.append("Unidades:")
    lineas += [f"  - {k}: {v}" for k, v in uni.items()]
    lineas.append("Supuestos:")
    lineas += [f"  - {s}" for s in ev["supuestos"]]            # incluye el aviso educativo
    a = ev["auditoria"]
    ok = sum(1 for x in a["verificaciones"] if x["ok"])
    lineas.append(f"Auditoría: módulo {a['modulo']} v{a['version']}, determinista={a['determinista']}, "
                  f"verificaciones {ok}/{len(a['verificaciones'])} OK, huella de entradas {a['huella_entradas_sha256']}.")
    return "\n".join(lineas)


# ---------------------------------------------------------------------------
# Decisión de datos: precedencia usuario > consulta > IA (nada se inventa)
# ---------------------------------------------------------------------------

def _combinar(explicitos: dict, esc_explicitos: list | None, local: dict, esc_local: list,
              ia: dict, esc_ia: list | None) -> tuple[dict, list | None, dict]:
    parametros: dict[str, Any] = {}
    origen: dict[str, str] = {}
    for nombre, fuente in (("ia", ia), ("consulta", local), ("usuario", explicitos)):   # el último gana
        for k, v in fuente.items():
            parametros[k], origen[k] = v, nombre
    if esc_explicitos is not None:
        escenarios, origen["escenarios"] = esc_explicitos, "usuario"
    elif esc_local:
        escenarios, origen["escenarios"] = esc_local, "consulta"
    elif esc_ia:
        escenarios, origen["escenarios"] = esc_ia, "ia"
    else:
        escenarios = None
    return parametros, escenarios, origen


def _faltantes(parametros: dict, escenarios: list | None) -> tuple[list[str], list[str]]:
    """(claves faltantes, notas). Solo informa; no estima nada."""
    faltan = [k for k in PARAMETROS_REQUERIDOS if k not in parametros]
    notas: list[str] = []
    clave_unidades = _VARIACION_DE["unidades_proyectadas"]
    if "unidades_proyectadas" not in parametros:
        for e in escenarios or []:
            if isinstance(e, dict) and clave_unidades in e:
                faltan.append("unidades_proyectadas")
                notas.append(f"El escenario {e.get('nombre')!r} usa una variación de unidades y requiere "
                             "'unidades_proyectadas' en el caso base.")
                break
    return faltan, notas


def _mensaje_faltantes(faltan: list[str], notas: list[str]) -> str:
    lista = "; ".join(ETIQUETAS_PARAMETRO[k] for k in faltan)
    return (f"Faltan datos para analizar el negocio: {lista}. No se estimó ninguna cifra; indíquelos "
            f"explícitamente. " + " ".join(notas)).strip()


def _llamar_motor(parametros: dict, escenarios: list | None) -> dict:
    """Invoca al motor y unifica su excepción de entrada en la frontera.

    `analizador_negocio` toma su `EntradaInvalidaError` de `nucleo_financiero_matematico` (módulo
    autocontenido, solo biblioteca estándar), que es una clase DISTINTA de la de `calculos_finanzas`
    que usa el resto del proyecto. Sin esta conversión, quien captura `EntradaInvalidaError` de
    `calculos_finanzas` (este agente, la interfaz y las pruebas) no vería los errores del motor.
    El mensaje y la causa original se conservan.
    """
    try:
        return analizar_negocio(
            parametros["precio_unitario"], parametros["costo_variable_unitario"], parametros["costos_fijos"],
            unidades_proyectadas=parametros.get("unidades_proyectadas"), escenarios=escenarios,
        )
    except _ErrorDelMotor as exc:
        if isinstance(exc, EntradaInvalidaError):      # ya es la clase del proyecto: se propaga igual
            raise
        raise EntradaInvalidaError(str(exc)) from exc


# ---------------------------------------------------------------------------
# Función principal
# ---------------------------------------------------------------------------

def asistir_negocio(
    consulta: str = "",
    *,
    nivel: str = "intermedio",
    precio_unitario: float | None = None,
    costo_variable_unitario: float | None = None,
    costos_fijos: float | None = None,
    unidades_proyectadas: float | None = None,
    escenarios: list[dict] | None = None,
    habilitar_online: bool = False,
    hay_conexion: bool | Callable[[], bool] | None = None,
    proveedor_ia: ProveedorNegocioIA | None = None,
) -> dict:
    """Analiza un negocio delegando todo cálculo en `analizar_negocio`.

    Los parámetros explícitos (mismos nombres que en el motor) tienen prioridad; después van
    las cifras escritas literalmente en `consulta`; la IA solo completa lo que aún falta y solo
    con cifras citadas en la consulta. Si faltan datos obligatorios NO se lanza error ni se
    inventa nada: se devuelve `estado='datos_faltantes'` con la lista `faltantes`.

    Devuelve un diccionario con:
      `modo` ('hibrido' si se usó la redacción de la IA; 'local' en otro caso), `motivo_fallback`,
      `nivel`, `estado` ('completo' | 'datos_faltantes'), `faltantes`, `mensaje_faltantes`,
      `intenciones`, `parametros`, `escenarios`, `origen_parametros` ('usuario' | 'consulta' | 'ia'),
      `evaluacion` (resultado EXACTO de `analizar_negocio`, o None si faltan datos),
      `respuesta_directa`, `indicadores_clave`, `explicacion` (texto final), `explicacion_local`,
      `avisos` y `aviso` (AVISO_EDUCATIVO).

    Lanza EntradaInvalidaError si algún dato presente no es válido (incluidos los que rechaza el
    motor). Los errores del proveedor nunca se propagan.
    """
    if not isinstance(consulta, str):
        raise EntradaInvalidaError(f"'consulta' debe ser texto; se recibió {consulta!r}.")
    nivel_ok = _validar_nivel(nivel)

    explicitos = {k: v for k, v in {
        "precio_unitario": precio_unitario, "costo_variable_unitario": costo_variable_unitario,
        "costos_fijos": costos_fijos, "unidades_proyectadas": unidades_proyectadas,
    }.items() if v is not None}
    interpretacion = interpretar_consulta_negocio(consulta)
    local, esc_local = interpretacion["parametros"], interpretacion["escenarios"]
    intenciones = list(interpretacion["intenciones"])        # solo salen de la consulta, no de los campos
    avisos = list(interpretacion["avisos"])

    motivo = _motivo_local(habilitar_online, hay_conexion, proveedor_ia)

    # --- Fase 1 (online): proponer datos; solo se aceptan si están citados en la consulta ---
    ia: dict[str, Any] = {}
    esc_ia: list[dict] | None = None
    if motivo is None and consulta.strip():
        try:
            ia, esc_ia = _validar_propuesta(proveedor_ia.interpretar_negocio(consulta, nivel_ok), consulta)
        except Exception as exc:  # noqa: BLE001 — cualquier fallo del proveedor => modo local
            ia, esc_ia = {}, None
            motivo = f"Fallo o propuesta inconsistente del proveedor de IA al interpretar ({_describir(exc)})."

    # --- Datos y motor: SIEMPRE decide el cálculo --------------------------------------
    parametros, esc, origen = _combinar(explicitos, escenarios, local, esc_local, ia, esc_ia)
    faltan, notas = _faltantes(parametros, esc)
    ev = None
    if not faltan:
        try:
            ev = _llamar_motor(parametros, esc)
        except EntradaInvalidaError:
            if "ia" not in origen.values():
                raise
            # El motor rechazó datos propuestos por la IA: se descartan y se reintenta sin ellos.
            motivo = motivo or "El motor rechazó los parámetros propuestos por la IA."
            parametros, esc, origen = _combinar(explicitos, escenarios, local, esc_local, {}, None)
            faltan, notas = _faltantes(parametros, esc)
            if not faltan:
                ev = _llamar_motor(parametros, esc)

    base = {
        "nivel": nivel_ok, "intenciones": intenciones, "parametros": parametros, "escenarios": esc or [],
        "origen_parametros": origen, "avisos": avisos, "aviso": AVISO_EDUCATIVO,
    }
    if ev is None:
        mensaje = _mensaje_faltantes(faltan, notas)
        texto = f"{mensaje}\n{AVISO_EDUCATIVO}"
        return {**base, "modo": "local", "estado": "datos_faltantes", "faltantes": faltan,
                "mensaje_faltantes": mensaje, "evaluacion": None, "respuesta_directa": None,
                "indicadores_clave": [], "explicacion": texto, "explicacion_local": texto,
                "motivo_fallback": motivo or ("Faltan datos para calcular: no hay resultado que redactar."
                                              if habilitar_online is True else None)}

    if "proyeccion" in intenciones and "unidades_proyectadas" not in parametros:
        avisos.append("Se pidió una proyección operativa pero falta 'unidades_proyectadas'; "
                      "no se estimó ninguna cifra de proyección.")
    respuesta = _respuesta_directa(ev["resultado"], intenciones)
    explicacion_local = _explicar(ev, respuesta, nivel_ok)

    # --- Fase 2 (online): redactar, verificando que no se alteró ninguna cifra ----------
    explicacion, modo = explicacion_local, "local"
    if motivo is None:
        try:
            contexto = copy.deepcopy({
                "tema": "negocio", "nivel": nivel_ok, "consulta": consulta, "entradas": ev["entradas"],
                "resultado": ev["resultado"], "respuesta_directa": respuesta,
                "explicacion_local": explicacion_local, "aviso": AVISO_EDUCATIVO,
                "instrucciones": INSTRUCCIONES_REDACCION,
            })
            texto = proveedor_ia.redactar_negocio(contexto)
            explicacion = _validar_texto(texto, {"entradas": ev["entradas"], "resultado": ev["resultado"]}, consulta)
            modo = "hibrido"
        except Exception as exc:  # noqa: BLE001
            motivo = f"Fallo o cifras inconsistentes del proveedor de IA al redactar ({_describir(exc)})."

    return {**base, "modo": modo, "motivo_fallback": motivo, "estado": "completo", "faltantes": [],
            "mensaje_faltantes": None, "evaluacion": ev, "respuesta_directa": respuesta,
            "indicadores_clave": _indicadores_clave(ev), "explicacion": explicacion,
            "explicacion_local": explicacion_local}


if __name__ == "__main__":
    # Demostración (datos ilustrativos, modo 100 % local).
    for n in NIVELES:
        out = asistir_negocio(
            "Vendo a precio 50 con costo variable 30 y costos fijos 4000; espero vender 300 unidades. "
            "¿Cuál es mi punto de equilibrio? ¿Qué pasa si el precio sube 10 %?", nivel=n)
        print(f"\n===== Nivel: {n} =====\n{out['explicacion']}")
