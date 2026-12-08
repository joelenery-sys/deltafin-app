# -*- coding: utf-8 -*-
"""
app_profesional.py — Deltafin (interfaz ejecutiva, 100 % local)

Principio rector: «el cálculo decide y el lenguaje explica».
  - Todas las cifras salen de `agente_local.evaluar_mes_desde_respaldo`
    (que a su vez usa `calculos_finanzas.alerta_fin_de_mes`) y de
    `RespaldoLocal.total_gastado`.
  - Esta interfaz NO recalcula nada financiero: captura entradas, invoca el
    núcleo y presenta lo que éste devuelve. Los textos explicativos, las
    fórmulas, las unidades y los supuestos también vienen del núcleo.
  - Sin internet, sin servicios externos, sin datos inventados.

Asistencia conectada (OPCIONAL, desactivada por defecto): un interruptor en la
barra lateral activa `asistente_hibrido.asistir`. Sin proveedor de IA o sin
conexión cae sola al modo local y lo muestra en pantalla. La IA nunca calcula:
los gastos que proponga solo se guardan al pulsar el botón de confirmación.

Conexión SQLite: `sqlite3` no permite compartir una conexión entre hilos y
Streamlit ejecuta cada interacción en un hilo distinto. Por eso la conexión
se abre y se cierra dentro de CADA ejecución del script (mismo hilo). Los
datos persisten en el archivo `deltafin_local.db`, no en la conexión.

Módulos de metas y patrones (100 % locales, sin asistencia):
  - Simulador de metas y compras: todo cálculo pasa por `simulador_metas.simular_metas`.
  - Detector de gastos: todo análisis pasa por `detector_gastos.analizar_gastos`
    (solo lectura sobre `RespaldoLocal`; descriptivo, sin recomendaciones).
  - Las gráficas se construyen únicamente con cifras ya devueltas por esos módulos:
    la interfaz no calcula fórmulas financieras nuevas.

Analizador de inflación (100 % local, sin asistencia, sin respaldo):
  - Todo cálculo pasa por `analizador_inflacion.analizar_inflacion`. El dato de inflación
    lo aporta el usuario (con fuente y una única referencia temporal); la interfaz no trae
    índices precargados, no consulta la IA, no lee ni escribe en `RespaldoLocal` y no
    recalcula nada: solo presenta las cifras, fórmulas, unidades y supuestos del módulo.

Análisis de negocio (márgenes, costos, punto de equilibrio, proyección operativa y What-If):
  - La consulta y los datos pasan por `agente_negocio.asistir_negocio`, que extrae solo cifras
    explícitas, informa los datos faltantes sin inventar nada y delega TODO el cálculo en
    `analizador_negocio.analizar_negocio`. La interfaz muestra primero la respuesta directa y
    los indicadores clave y conserva fórmulas, unidades, supuestos, aviso educativo y auditoría JSON.
  - No usa `RespaldoLocal` (ni lee ni escribe). Con el interruptor de asistencia apagado es 100 % local.

Ejecución:  streamlit run app_profesional.py
"""

from __future__ import annotations

import base64
import calendar
import html
import os
import re
import sqlite3
import tempfile
from datetime import date
from pathlib import Path

import pandas as pd
import streamlit as st

# --- Núcleo verificado (no se modifica) --------------------------------------
from agente_local import NIVELES, evaluar_mes_desde_respaldo
from agente_negocio import MAGNITUDES_ESCENARIO, asistir_negocio
from analizador_inflacion import PERIODICIDADES, analizar_inflacion
from asistente_hibrido import asistir, guardar_gastos_propuestos
from calculos_finanzas import AVISO_EDUCATIVO, MONEDA, EntradaInvalidaError
from detector_gastos import analizar_gastos
from respaldo_local import DatoInvalidoError, ImportacionError, RespaldoLocal
from simulador_metas import MAX_HORIZONTE_MESES, simular_metas

# =============================================================================
# CONFIGURACIÓN
# =============================================================================
# Base de datos junto a este archivo (independiente del directorio de trabajo).
# La variable de entorno DELTAFIN_DB permite usar otra ruta (p. ej. en pruebas).
RUTA_DB = Path(os.environ.get("DELTAFIN_DB") or Path(__file__).resolve().parent / "deltafin_local.db")

# Asistencia conectada (opcional). Todo apagado por defecto: la app no hace llamadas
# de red por cuenta propia. Para usarla, inyecte un proveedor y declare la conexión,
# ya sea aquí o en `st.session_state["proveedor_ia"]` / `st.session_state["hay_conexion"]`.
PROVEEDOR_IA = None     # objeto con interpretar(consulta, nivel) y redactar(contexto); None = sin proveedor
HAY_CONEXION = None     # True / False / función sin argumentos; None = sin conexión


def _config_asistencia():
    """(proveedor, hay_conexion): `st.session_state` tiene prioridad sobre las constantes."""
    return (st.session_state.get("proveedor_ia", PROVEEDOR_IA),
            st.session_state.get("hay_conexion", HAY_CONEXION))


# Variaciones porcentuales del ritmo diario para la tabla de sensibilidad.
VARIACIONES_PCT = [-20, -10, 10, 20]

# Etiquetas visibles de los niveles. Los valores internos (claves) son los de
# `NIVELES` y se envían sin cambios al núcleo; aquí solo cambia la presentación.
ETIQUETAS_NIVEL = {
    "principiante": "Esencial",
    "intermedio": "Analítico",
    "experto": "Técnico",
}
DESCRIPCIONES_NIVEL = {
    "principiante": "Decisión directa y clara, sin fórmulas pesadas.",
    "intermedio": "Modelo, fórmulas y comparación de escenarios.",
    "experto": "Detalle completo: unidades, supuestos, sensibilidad y auditoría.",
}
# Etiquetas legibles de los estados que devuelve el núcleo (solo presentación).
ETIQUETAS_ESTADO = {
    "agotado": "Presupuesto agotado",
    "sin_dias_restantes": "Último día del mes",
    "en_riesgo": "En riesgo",
    "ajustado": "Ajustado",
    "holgado": "Holgado",
}
NOMBRES_ESCENARIO = {"ritmo_actual": "Ritmo actual", "ritmo_permitido": "Ritmo permitido"}


def etiqueta_nivel(valor: str) -> str:
    """Etiqueta visible de un nivel; si no está mapeado, muestra el valor tal cual."""
    return ETIQUETAS_NIVEL.get(valor, str(valor))


st.set_page_config(page_title="Deltafin · Análisis Financiero",
                   page_icon=None, layout="wide")

# Paleta alineada con el logo DELTA FIN: azul marino (#16324f), turquesa (#2ea9a0) y dorado (#cfa03a).
st.markdown(
    """
    <style>
      .block-container {padding-top: 2rem; max-width: 1300px;}
      h1, h2, h3 {font-family: Georgia, 'Times New Roman', serif;
                  letter-spacing: .2px; font-weight: 600;}
      .tarjeta {border: 1px solid #c9d6e2; border-left: 4px solid #2ea9a0;
                border-top: 2px solid #cfa03a;
                border-radius: 6px; padding: .8rem 1rem; background: #f8fbfc;}
      .tarjeta .et {font-size: .72rem; text-transform: uppercase;
                    letter-spacing: .08em; color: #2b547e;}
      .tarjeta .val {font-size: 1.45rem; font-weight: 600; color: #16324f;
                     font-variant-numeric: tabular-nums;}
      .tarjeta .uni {font-size: .72rem; color: #5b6d82;}
      [data-testid="stSidebar"] {background: linear-gradient(180deg, #16324f 0%, #10253b 100%);
                                 border-right: 2px solid #cfa03a;}
      [data-testid="stSidebar"] * {color: #eef4f8 !important;}
      [data-testid="stSidebar"] .stButton > button[kind="primary"] {
        background-color: #2ea9a0 !important;
        border-color: #cfa03a !important;
        color: #0e2236 !important;
        font-weight: 600;
      }
      [data-testid="stSidebar"] .stButton > button[kind="secondary"] {
        background-color: rgba(255, 255, 255, 0.06) !important;
        border-color: rgba(207, 160, 58, 0.45) !important;
      }
      [data-testid="stSidebar"] .stButton > button[kind="secondary"]:hover {
        border-color: #2ea9a0 !important;
        background-color: rgba(46, 169, 160, 0.22) !important;
      }
    </style>
    """,
    unsafe_allow_html=True,
)


# =============================================================================
# PRESENTACIÓN (formato únicamente; no hay lógica financiera)
# =============================================================================
def _fmt(x: float) -> str:
    """Formato español 1.234,56 (el mismo que usa el núcleo en sus mensajes)."""
    return f"{x:,.2f}".replace(",", "§").replace(".", ",").replace("§", ".")


def _bs(x: float | None) -> str:
    return "n/d" if x is None else f"{MONEDA} {_fmt(x)}"


def _tarjeta(etiqueta: str, valor: str, unidad: str = "") -> str:
    return (f'<div class="tarjeta"><div class="et">{etiqueta}</div>'
            f'<div class="val">{valor}</div><div class="uni">{unidad}</div></div>')


def _dia_texto(dia_estimado: float | None) -> str:
    """Texto del día estimado de agotamiento tal como lo entrega el núcleo."""
    return "No se agota" if dia_estimado is None else _fmt(dia_estimado)


# =============================================================================
# MÓDULO 1 · EVALUACIÓN Y SENSIBILIDAD MENSUAL
# =============================================================================
def _evaluar(respaldo: RespaldoLocal, nivel: str, presupuesto: float,
             anio_mes: str, dia: int, ritmo: float | None) -> dict:
    """Delegación pura en el agente local (firma real de `agente_local`)."""
    return evaluar_mes_desde_respaldo(
        respaldo,
        presupuesto_total=presupuesto,
        anio_mes=anio_mes,
        dia_actual=dia,
        ritmo_diario_actual=ritmo,
        nivel=nivel,
    )


def _tarjeta_dia_agotamiento(r: dict, dias_mes: int) -> tuple[str, str]:
    """(valor, unidad) de la tarjeta de agotamiento según lo que devolvió el núcleo."""
    if r["estado"] == "agotado":
        return "Ya agotado", "saldo ≤ 0"
    if r["estado"] == "sin_dias_restantes":
        return "No aplica", "último día del mes"
    dia_est, dia_cal = r["dia_estimado_agotamiento"], r["dia_calendario_agotamiento"]
    if dia_est is None:
        return "No se agota", f"ritmo 0 · mes de {dias_mes} días"
    complemento = "posterior al fin de mes" if dia_cal > dias_mes else f"mes de {dias_mes} días"
    return f"Día {dia_cal}", f"día {_fmt(dia_est)} · {complemento}"


def _tabla_escenarios(respaldo, nivel, presupuesto, anio_mes, dia, r) -> pd.DataFrame:
    """Escenarios: los dos que entrega el núcleo + variaciones % reevaluadas por el núcleo."""
    filas = []  # (ritmo para ordenar, fila)
    for esc in r["escenarios"]:
        filas.append((esc["ritmo_diario"], {
            "Escenario": NOMBRES_ESCENARIO.get(esc["nombre"], esc["nombre"]),
            f"Ritmo ({MONEDA}/día)": _fmt(esc["ritmo_diario"]),
            "Día estimado de agotamiento": _dia_texto(esc["dia_estimado_agotamiento"]),
            f"Saldo proyectado ({MONEDA})": _fmt(esc["saldo_proyectado_fin_de_mes"]),
            "Estado": ETIQUETAS_ESTADO.get(r["estado"], r["estado"]) if esc["nombre"] == "ritmo_actual" else "—",
        }))
    if r["ritmo_actual"] > 0:
        for pct in VARIACIONES_PCT:
            ritmo = round(r["ritmo_actual"] * (1 + pct / 100), 2)
            try:
                v = _evaluar(respaldo, nivel, presupuesto, anio_mes, dia, ritmo)["resultado"]
            except EntradaInvalidaError as exc:
                filas.append((ritmo, {"Escenario": f"Ritmo actual {pct:+d} %",
                                      f"Ritmo ({MONEDA}/día)": _fmt(ritmo),
                                      "Estado": f"Rechazado: {exc}"}))
                continue
            filas.append((ritmo, {
                "Escenario": f"Ritmo actual {pct:+d} %",
                f"Ritmo ({MONEDA}/día)": _fmt(ritmo),
                "Día estimado de agotamiento": _dia_texto(v["dia_estimado_agotamiento"]),
                f"Saldo proyectado ({MONEDA})": _fmt(v["saldo_proyectado_fin_de_mes"]),
                "Estado": ETIQUETAS_ESTADO.get(v["estado"], v["estado"]),
            }))
    filas.sort(key=lambda t: t[0])           # de menor a mayor ritmo diario
    return pd.DataFrame([f for _, f in filas]).fillna("—")


def _firma_lote(gastos: list[dict]) -> tuple:
    """Firma estable e independiente del orden de un lote de gastos propuestos."""
    return tuple(sorted((g["fecha"], g["monto"], g["categoria"], g["tipo"], g.get("observacion", ""))
                        for g in gastos))


# Claves de `st.session_state` propias de la asistencia; se limpian al apagar el interruptor.
_CLAVES_ASISTENCIA = ("lote_guardado", "gastos_vistos", "aviso_asistente")


def _panel_asistencia(respaldo: RespaldoLocal, out: dict, consulta: str) -> None:
    """Trazabilidad de la asistencia y confirmación de gastos propuestos (solo con el interruptor activo)."""
    st.subheader("Asistencia conectada")
    st.markdown(f"**Modo activo:** `{out['modo']}`")
    st.caption("Origen de los parámetros: " +
               "; ".join(f"{k}: {v}" for k, v in out["origen_parametros"].items()) + ".")
    motivo = out["motivo_fallback"]
    if motivo:
        # Warning si el proveedor falló o fue inconsistente; info si simplemente no está disponible.
        aviso = st.warning if motivo.startswith(("Fallo", "El núcleo rechazó")) else st.info
        aviso(f"Se usa el modo local. Motivo: {motivo}")

    # --- Gastos propuestos: vista previa y confirmación explícita --------------
    gastos = out["gastos_propuestos"]
    lote = st.session_state.get("lote_guardado")
    if lote and lote["consulta"] != consulta:
        st.session_state.pop("lote_guardado")
        lote = None
    if gastos and lote and lote["firma"] == _firma_lote(gastos):
        st.caption("Este lote de gastos propuestos ya se guardó.")
        if st.button("Volver a ofrecer estos gastos",
                     help="Quita la marca de guardado; seguirá sin guardarse nada hasta que confirme."):
            st.session_state.pop("lote_guardado", None)
            st.rerun()
        gastos = []
    vistos = st.session_state.get("gastos_vistos") or []     # lo que el usuario vio al pulsar
    if gastos:
        st.markdown("**Gastos propuestos (vista previa; aún NO están guardados)**")
        st.dataframe(pd.DataFrame(gastos), hide_index=True,
                     column_config={"monto": st.column_config.NumberColumn(f"monto ({MONEDA})", format="%.2f")})
        if st.button("Confirmar y guardar gastos propuestos"):
            a_guardar = vistos or gastos
            try:
                ids = guardar_gastos_propuestos(respaldo, a_guardar)
            except DatoInvalidoError as exc:
                st.error(f"No se guardó todo: {exc}. Revise el Libro de gastos por si se guardó una parte.")
            else:
                st.session_state.pop("csv_bytes", None)
                st.session_state["lote_guardado"] = {"consulta": consulta, "firma": _firma_lote(a_guardar)}
                st.session_state["gastos_vistos"] = []
                st.session_state["aviso_asistente"] = (
                    "success", f"Se guardaron {len(ids)} gasto(s) propuesto(s) tras su confirmación.")
                st.rerun()                                     # refresca el gasto acumulado
    st.session_state["gastos_vistos"] = gastos


def modulo_evaluacion(respaldo: RespaldoLocal, nivel: str, asistencia: bool = False) -> None:
    st.header("Evaluación y sensibilidad mensual")
    if asistencia:
        pendiente = st.session_state.pop("aviso_asistente", None)
        if pendiente:
            getattr(st, pendiente[0])(pendiente[1])

    hoy = date.today()
    c1, c2, c3, c4 = st.columns(4)
    with c1:
        presupuesto = st.number_input(f"Presupuesto total ({MONEDA})", min_value=0.0,
                                      value=0.0, step=100.0, format="%.2f")
    with c2:
        anio_mes = st.text_input("Periodo (AAAA-MM)", value=hoy.strftime("%Y-%m")).strip()

    partes = re.fullmatch(r"(\d{4})-(0[1-9]|1[0-2])", anio_mes)
    if not partes or int(partes.group(1)) < 1:
        st.error("El periodo debe tener formato AAAA-MM (p. ej. 2026-12).")
        return
    anio, mes = int(partes.group(1)), int(partes.group(2))
    dias_mes_ui = calendar.monthrange(anio, mes)[1]
    mismo_mes = (hoy.year, hoy.month) == (anio, mes)
    with c3:
        dia = st.number_input("Día actual", min_value=1, max_value=dias_mes_ui,
                              value=min(hoy.day, dias_mes_ui) if mismo_mes else 1, step=1)
    with c4:
        usar_promedio = st.checkbox("Ritmo = promedio del respaldo", value=True)
        ritmo_in = None
        if not usar_promedio:
            ritmo_in = st.number_input(f"Ritmo diario ({MONEDA}/día)", min_value=0.0,
                                       value=0.0, step=1.0, format="%.2f")

    consulta = ""
    if asistencia:
        consulta = st.text_input(
            "Consulta (opcional, lenguaje natural)",
            placeholder="Ej.: Tengo un presupuesto de 1500 Bs y gasto 60 por día; gasté 25,50 en transporte el 2026-11-03",
            help="La IA solo propone datos citados en su texto; el cálculo siempre lo hace el núcleo "
                 "y los gastos propuestos requieren su confirmación.",
        ).strip()

    if presupuesto <= 0 and not (asistencia and consulta):
        st.info("Ingrese un presupuesto total mayor que cero para evaluar.")
        return

    out = None
    try:
        if asistencia:
            proveedor, conexion = _config_asistencia()
            out = asistir(
                respaldo, consulta, nivel=nivel,
                presupuesto_total=float(presupuesto) if presupuesto > 0 else None,
                anio_mes=anio_mes, dia_actual=int(dia),
                ritmo_diario_actual=None if ritmo_in is None else float(ritmo_in),
                habilitar_online=True, hay_conexion=conexion, proveedor_ia=proveedor,
            )
            res = out["evaluacion"]
        else:
            res = _evaluar(respaldo, nivel, float(presupuesto), anio_mes, int(dia),
                           None if ritmo_in is None else float(ritmo_in))
    except EntradaInvalidaError as exc:
        st.error(f"Entrada inválida: {exc}")
        return

    r, per = res["resultado"], res["periodo"]
    dias_mes = per["dias_mes"]

    if res["num_gastos"] == 0 and ritmo_in is None:
        st.warning("No hay gastos registrados en este periodo: el ritmo promedio es 0. "
                   "Registre gastos en el Libro o indique un ritmo diario.")

    valor_agot, unidad_agot = _tarjeta_dia_agotamiento(r, dias_mes)
    tarjetas = [
        ("Saldo restante", _bs(r["saldo_restante"]), MONEDA),
        ("Ritmo actual", _bs(r["ritmo_actual"]), f"{MONEDA}/día"),
        ("Ritmo permitido",
         "No aplica" if r["ritmo_permitido"] is None else _bs(r["ritmo_permitido"]), f"{MONEDA}/día"),
        ("Día estimado de agotamiento", valor_agot, unidad_agot),
        ("Saldo proyectado a fin de mes", _bs(r["saldo_proyectado_fin_de_mes"]), MONEDA),
    ]
    for col, (et, val, uni) in zip(st.columns(5), tarjetas):
        col.markdown(_tarjeta(et, val, uni), unsafe_allow_html=True)

    st.markdown(f"**Estado:** {ETIQUETAS_ESTADO.get(r['estado'], r['estado'])}")
    st.caption(f"Gasto acumulado según el respaldo local: {_bs(res['gastado_hasta_hoy'])} en "
               f"{res['num_gastos']} gasto(s), del {per['desde']} al {per['hasta']}. "
               f"Origen del ritmo actual: {r['origen_ritmo_actual']}.")

    if out is not None:
        _panel_asistencia(respaldo, out, consulta)

    st.subheader("Escenarios de sensibilidad")
    if not r["escenarios"]:
        st.info("No hay escenarios para este estado "
                f"({ETIQUETAS_ESTADO.get(r['estado'], r['estado']).lower()}): el núcleo no los genera.")
    else:
        st.caption("Ritmo actual y ritmo permitido los entrega el núcleo. Las variaciones porcentuales "
                   "reevalúan el núcleo con ritmo = ritmo actual × (1 ± p); la interfaz no calcula por su cuenta.")
        st.dataframe(_tabla_escenarios(respaldo, nivel, res["entradas"]["presupuesto_total"], anio_mes, int(dia), r),
                     hide_index=True)

    st.subheader("Transparencia y auditoría")
    with st.expander("Explicación adaptada al nivel de análisis", expanded=True):
        st.markdown(f"**Nivel de análisis:** {etiqueta_nivel(nivel)}")
        st.caption(DESCRIPCIONES_NIVEL.get(nivel, ""))
        st.text(out["explicacion"] if out is not None else res["explicacion"])

    if out is not None and out["modo"] == "hibrido":
        with st.expander("Explicación del núcleo (referencia local)"):
            st.text(res["explicacion"])

    with st.expander("Fórmulas y unidades"):
        magnitudes = list(dict.fromkeys([*res["formula"], *res["unidades"]]))
        st.dataframe(pd.DataFrame({
            "Magnitud": magnitudes,
            "Fórmula": [res["formula"].get(m, "—") for m in magnitudes],
            "Unidad": [res["unidades"].get(m, "—") for m in magnitudes],
        }), hide_index=True)

    with st.expander("Supuestos explícitos"):
        for supuesto in res["supuestos"]:
            st.markdown(f"- {supuesto}")

    with st.expander("Entradas y resultado crudo del núcleo (auditoría)"):
        st.json({"entradas": res["entradas"], "periodo": per, "resultado": r}, expanded=False)

    st.caption(AVISO_EDUCATIVO)


# =============================================================================
# PRESENTACIÓN COMÚN DE LOS MÓDULOS NUEVOS (formato únicamente)
# =============================================================================
MODULOS = ("Evaluación y sensibilidad", "Simulador de metas", "Detector de gastos",
           "Analizador de inflación", "Análisis de negocio", "Libro de gastos")

ETIQUETAS_ESTADO_META = {
    "meta_ya_alcanzada": "Meta ya alcanzada",
    "alcanzable": "Alcanzable dentro del horizonte",
    "alcanzable_fuera_del_horizonte": "Alcanzable fuera del horizonte",
    "sin_avance": "Sin avance (aporte <= 0)",
}
MODOS_ESCENARIO = {"Aporte mensual": "aporte_mensual", "Ajuste de gasto": "variacion_gasto_mensual"}


def _etiqueta_estado_meta(e: dict) -> str:
    estado = e["estado"]
    if estado == "alcanzable" and not e["alcanza_en_horizonte"]:
        estado = "alcanzable_fuera_del_horizonte"
    return ETIQUETAS_ESTADO_META.get(estado, estado)


MAX_ESCENARIOS_UI = 4


def _num(x: float | None) -> str:
    return "—" if x is None else _fmt(x)


def _pct_texto(x: float | None) -> str:
    return "n/d" if x is None else f"{_fmt(x)} %"


def _meses_texto(meses: int | None) -> str:
    return "No se alcanza" if meses is None else str(meses)


def _tabla_formulas(res: dict) -> pd.DataFrame:
    magnitudes = list(dict.fromkeys([*res["formula"], *res["unidades"]]))
    return pd.DataFrame({
        "Magnitud": magnitudes,
        "Fórmula": [res["formula"].get(m, "—") for m in magnitudes],
        "Unidad": [res["unidades"].get(m, "—") for m in magnitudes],
    })


def _transparencia(res: dict, titulo_crudo: str) -> None:
    st.subheader("Transparencia y auditoría")
    with st.expander("Fórmulas y unidades"):
        st.dataframe(_tabla_formulas(res), hide_index=True)
    with st.expander("Supuestos explícitos"):
        for supuesto in res["supuestos"]:
            st.markdown(f"- {supuesto}")
    with st.expander(titulo_crudo):
        st.json({"entradas": res["entradas"], "resultado": res["resultado"]}, expanded=False)
    st.caption(AVISO_EDUCATIVO)


# =============================================================================
# MÓDULO 2 · SIMULADOR DE METAS Y COMPRAS (cálculo: simulador_metas.simular_metas)
# =============================================================================
def modulo_metas() -> None:
    st.header("Simulador de metas y compras")
    st.caption("Compara escenarios de ahorro para una meta. Todas las cifras salen de `simular_metas`; "
               "la interfaz solo captura datos y presenta lo que devuelve. La comparación es descriptiva "
               "y no es una recomendación.")

    c1, c2, c3 = st.columns(3)
    with c1:
        objetivo = st.number_input(f"Objetivo ({MONEDA})", min_value=0.0, value=0.0, step=100.0,
                                   format="%.2f", key="meta_objetivo")
    with c2:
        ahorro = st.number_input(f"Ahorro inicial ({MONEDA})", min_value=0.0, value=0.0, step=100.0,
                                 format="%.2f", key="meta_ahorro")
    with c3:
        horizonte = st.number_input("Horizonte (meses)", min_value=1, max_value=MAX_HORIZONTE_MESES,
                                    value=12, step=1, key="meta_horizonte")

    excedente = None
    if st.checkbox("Indicar excedente mensual disponible (necesario para los escenarios de ajuste de gasto)",
                   value=False, key="meta_usa_excedente"):
        excedente = float(st.number_input(f"Excedente mensual ({MONEDA}/mes)", value=0.0, step=50.0,
                                          format="%.2f", key="meta_excedente"))

    n_esc = int(st.number_input("Cantidad de escenarios", min_value=1, max_value=MAX_ESCENARIOS_UI,
                                value=2, step=1, key="meta_n_esc"))
    escenarios = []
    for i in range(n_esc):
        a, b, c = st.columns(3)
        nombre = a.text_input(f"Nombre del escenario {i + 1}", value=f"Escenario {chr(65 + i)}",
                              key=f"meta_nombre_{i}")
        modo = b.selectbox(f"Tipo del escenario {i + 1}", list(MODOS_ESCENARIO), key=f"meta_modo_{i}",
                           help="Aporte mensual: monto directo. Ajuste de gasto: variación mensual del gasto; "
                                "el aporte es excedente - variación (positivo = se gasta más, "
                                "negativo = se gasta menos).")
        valor = c.number_input(f"Monto del escenario {i + 1} ({MONEDA}/mes)", value=0.0, step=50.0,
                               format="%.2f", key=f"meta_valor_{i}")
        escenarios.append({"nombre": nombre, MODOS_ESCENARIO[modo]: float(valor)})

    if objetivo <= 0:
        st.info("Ingrese un objetivo mayor que cero para simular.")
        return

    try:
        res = simular_metas(float(objetivo), escenarios, saldo_inicial=float(ahorro),
                            horizonte_meses=int(horizonte), excedente_mensual=excedente)
    except EntradaInvalidaError as exc:
        st.error(f"Entrada inválida: {exc}")
        return

    r = res["resultado"]
    tarjetas = [
        ("Objetivo", _bs(r["meta"]), MONEDA),
        ("Ahorro inicial", _bs(r["saldo_inicial"]), MONEDA),
        ("Horizonte", f"{r['horizonte_meses']} meses", "meses"),
        ("Escenarios comparados", str(len(r["escenarios"])), "escenarios"),
    ]
    for col, (et, val, uni) in zip(st.columns(4), tarjetas):
        col.markdown(_tarjeta(et, val, uni), unsafe_allow_html=True)
    st.markdown(r["mensaje"])

    st.subheader("Escenarios")
    st.dataframe(pd.DataFrame([{
        "Escenario": e["nombre"],
        f"Aporte ({MONEDA}/mes)": _fmt(e["aporte_mensual"]),
        "Estado": _etiqueta_estado_meta(e),
        "Meses estimados": _meses_texto(e["meses_estimados"]),
        f"Total al alcanzar ({MONEDA})": _num(e["total_al_alcanzar"]),
        f"Sobrante al alcanzar ({MONEDA})": _num(e["sobrante_al_alcanzar"]),
        f"Total al horizonte ({MONEDA})": _fmt(e["total_acumulado_horizonte"]),
        f"Diferencia vs meta ({MONEDA})": _fmt(e["diferencia_vs_meta_horizonte"]),
    } for e in r["escenarios"]]), hide_index=True)

    comp = r["comparacion"]
    por_nombre = {e["nombre"]: e for e in r["escenarios"]}
    st.subheader("Comparación descriptiva")
    st.caption(f"Escenario de referencia para las diferencias: {comp['referencia']}. "
               f"Criterio: {comp['criterio_referencia']}.")
    st.dataframe(pd.DataFrame([{
        "Posición": pos, "Escenario": nombre,
        "Meses estimados": _meses_texto(por_nombre[nombre]["meses_estimados"]),
    } for pos, nombre in enumerate(comp["orden_por_meses"], start=1)]), hide_index=True)
    st.caption("El orden va por meses estimados (los escenarios sin avance quedan al final); es descriptivo.")
    if comp["diferencias"]:
        st.dataframe(pd.DataFrame([{
            "Escenario": d["nombre"],
            "Diferencia en meses": "n/d" if d["delta_meses"] is None else f"{d['delta_meses']:+d}",
            f"Diferencia de aporte ({MONEDA}/mes)": _fmt(d["delta_aporte_mensual"]),
            f"Diferencia de total al horizonte ({MONEDA})": _fmt(d["delta_total_horizonte"]),
        } for d in comp["diferencias"]]), hide_index=True)
    else:
        st.caption("Con un solo escenario no hay diferencias que comparar.")

    st.subheader("Gráficas")
    col_meta = "Meta (objetivo)"
    while col_meta in {e["nombre"] for e in r["escenarios"]}:
        col_meta += "*"
    tray = pd.DataFrame({e["nombre"]: [r["saldo_inicial"], e["total_acumulado_horizonte"]]
                         for e in r["escenarios"]}, index=[0, r["horizonte_meses"]])
    tray[col_meta] = r["meta"]
    tray.index.name = "Mes"
    st.line_chart(tray)
    st.caption("Cada línea une el ahorro inicial (mes 0) con el total proyectado al horizonte, ambos entregados "
               "por el simulador; la interfaz no calcula puntos intermedios.")
    meses = {e["nombre"]: e["meses_estimados"] for e in r["escenarios"] if e["meses_estimados"] is not None}
    if meses:
        st.bar_chart(pd.Series(meses, name="Meses estimados"))
    else:
        st.caption("Ningún escenario alcanza la meta: no hay meses estimados que graficar.")
    with st.expander("Datos de las gráficas (cifras devueltas por el simulador)"):
        st.dataframe(tray.reset_index(), hide_index=True)

    _transparencia(res, "Entradas y resultado crudo del simulador (auditoría)")


# =============================================================================
# MÓDULO 3 · DETECTOR DE GASTOS (análisis: detector_gastos.analizar_gastos; solo lectura)
# =============================================================================
def _tabla_distribucion(filas: list[dict], campo: str, etiqueta: str) -> pd.DataFrame:
    return pd.DataFrame([{
        etiqueta: f[campo],
        "Gastos": f["num_gastos"],
        f"Total ({MONEDA})": _fmt(f["total"]),
        "% del total": _pct_texto(f["porcentaje_del_total"]),
        "% de registros": _pct_texto(f["porcentaje_de_registros"]),
    } for f in filas])


def modulo_detector(respaldo: RespaldoLocal) -> None:
    st.header("Detector de gastos y patrones")
    st.caption("Describe patrones observables en los gastos del respaldo local. Todas las cifras salen de "
               "`analizar_gastos` (solo lectura: no modifica el respaldo). Es una descripción, no una recomendación.")

    c1, c2, c3 = st.columns(3)
    with c1:
        umbral = st.number_input(f"Umbral de gasto pequeño ({MONEDA})", min_value=0.0, value=0.0, step=1.0,
                                 format="%.2f", key="det_umbral",
                                 help="Obligatorio y mayor que 0. Un gasto es pequeño si su monto es menor o "
                                      "igual a este valor.")
    with c2:
        top_n = st.number_input("Top N (registros y categorías)", min_value=1, value=3, step=1, key="det_top_n")
    with c3:
        filtrar = st.checkbox("Filtrar por fechas", value=False, key="det_filtrar")
    desde = hasta = None
    if filtrar:
        fechas = [g["fecha"] for g in respaldo.listar_gastos()]
        f_min = date.fromisoformat(min(fechas)) if fechas else date.today()
        f_max = date.fromisoformat(max(fechas)) if fechas else date.today()
        d1, d2 = st.columns(2)
        desde = d1.date_input("Desde", value=f_min, key="det_desde")
        hasta = d2.date_input("Hasta", value=f_max, key="det_hasta")

    if umbral <= 0:
        st.info("Ingrese un umbral de gasto pequeño mayor que cero para analizar.")
        return

    try:
        res = analizar_gastos(respaldo, umbral_pequeno=float(umbral), desde=desde, hasta=hasta, top_n=int(top_n))
    except EntradaInvalidaError as exc:
        st.error(f"Entrada inválida: {exc}")
        return

    r = res["resultado"]
    if r["estado"] == "sin_gastos":
        st.info(r["mensaje"])
        st.caption(AVISO_EDUCATIVO)
        return

    p, c = r["gastos_pequenos"], r["concentracion"]
    tarjetas = [
        ("Total gastado", _bs(r["total_gastado"]), MONEDA),
        ("Gastos analizados", str(r["num_gastos"]), "registros"),
        ("Gastos pequeños", str(p["num_gastos"]), f"{_pct_texto(p['porcentaje_de_registros'])} de los registros"),
        ("Peso de los pequeños", _pct_texto(p["porcentaje_del_total"]),
         f"{_bs(p['total'])} · umbral ≤ {_bs(r['umbral_pequeno'])}"),
        ("Categoría principal", html.escape(str(c["categoria_principal"])),
         f"{_pct_texto(c['porcentaje_categoria_principal'])} del total"),
    ]
    for col, (et, val, uni) in zip(st.columns(5), tarjetas):
        col.markdown(_tarjeta(et, val, uni), unsafe_allow_html=True)
    st.markdown(r["mensaje"])

    st.subheader("Gastos pequeños: peso y frecuencia")
    st.dataframe(pd.DataFrame({
        "Magnitud": ["Cantidad", "% de registros", f"Total ({MONEDA})", "% del total",
                     f"Promedio por gasto ({MONEDA})", "Días con gastos pequeños", "Gastos por día con gasto"],
        "Valor": [str(p["num_gastos"]), _pct_texto(p["porcentaje_de_registros"]), _fmt(p["total"]),
                  _pct_texto(p["porcentaje_del_total"]), _num(p["promedio_por_gasto"]),
                  str(p["dias_con_gastos_pequenos"]), _num(p["gastos_por_dia_con_gasto"])],
    }), hide_index=True)

    st.subheader("Distribución por categoría y por tipo")
    a, b = st.columns(2)
    a.dataframe(_tabla_distribucion(r["por_categoria"], "categoria", "Categoría"), hide_index=True)
    b.dataframe(_tabla_distribucion(r["por_tipo"], "tipo", "Tipo"), hide_index=True)

    st.subheader("Concentración")
    hhi = c["indice_herfindahl_categorias"]
    st.markdown(
        f"- Los {c['registros_considerados']} registro(s) de mayor monto suman "
        f"{_pct_texto(c['porcentaje_top_registros'])} del total.\n"
        f"- Las {c['categorias_consideradas']} categoría(s) de mayor total suman "
        f"{_pct_texto(c['porcentaje_top_categorias'])} del total.\n"
        f"- Índice de Herfindahl por categorías: {'n/d' if hhi is None else f'{hhi:.4f}'.replace('.', ',')}.")
    st.dataframe(pd.DataFrame([{
        "Fecha": g["fecha"], f"Monto ({MONEDA})": _fmt(g["monto"]), "Categoría": g["categoria"],
        "Tipo": g["tipo"], "% del total": _pct_texto(g["porcentaje_del_total"]),
    } for g in c["top_registros"]]), hide_index=True)

    st.subheader("Gráficas")
    g1, g2 = st.columns(2)
    g1.caption(f"Total por categoría ({MONEDA})")
    g1.bar_chart(pd.Series({f["categoria"]: f["total"] for f in r["por_categoria"]}, name=f"Total ({MONEDA})"))
    g2.caption(f"Total por tipo ({MONEDA})")
    g2.bar_chart(pd.Series({f["tipo"]: f["total"] for f in r["por_tipo"]}, name=f"Total ({MONEDA})"))

    _transparencia(res, "Entradas y resultado crudo del detector (auditoría)")


# =============================================================================
# MÓDULO 4 · ANALIZADOR DE INFLACIÓN (cálculo: analizador_inflacion.analizar_inflacion)
# =============================================================================
TIPOS_DATO_UI = {
    "Variación acumulada del período": "variacion_acumulada",
    "Tasa periódica": "tasa_periodica",
    "Serie de índices": "serie_indices",
}
REFERENCIAS_UI = {"Periodo (AAAA-MM o AAAA)": "periodo", "Fecha (AAAA-MM-DD)": "fecha"}
ETIQUETAS_ESTADO_INFLACION = {
    "perdida_de_poder_adquisitivo": "Pérdida de poder adquisitivo",
    "sin_cambio": "Sin cambio",
    "ganancia_de_poder_adquisitivo": "Ganancia de poder adquisitivo",
}
MAX_INDICES_UI = 12
FILAS_FACTORES = (
    ("factor_precios_acumulado", "Factor de precios acumulado (F)", "f6"),
    ("factor_poder_adquisitivo", "Factor de poder adquisitivo (1/F)", "f6"),
    ("meses_del_periodo", "Meses del período", "f2"),
    ("tasa_mensual_equivalente_pct", "Tasa mensual equivalente", "f2"),
    ("tasa_anual_equivalente_pct", "Tasa anual equivalente", "f2"),
)
FILAS_OBJETIVO = (
    ("objetivo_a_precios_de_inicio", "Objetivo a precios de inicio", "bs"),
    ("objetivo_a_precios_de_final", "Objetivo a precios de final", "bs"),
    ("variacion_objetivo_bs", "Variación del objetivo", "bs"),
    ("variacion_objetivo_pct", "Variación del objetivo (%)", "pct"),
    ("diferencia_nominal", "Diferencia nominal (monto - objetivo a precios de final)", "bs"),
    ("diferencia_real", "Diferencia real (monto real - objetivo)", "bs"),
    ("sobrante_nominal", "Sobrante nominal", "bs"),
    ("faltante_nominal", "Faltante nominal", "bs"),
    ("porcentaje_cubierto", "Porcentaje del objetivo cubierto", "pct"),
)


def _fmt6(x: float) -> str:
    return f"{x:.6f}".replace(".", ",")


def _formato_inflacion(x: float, tipo: str) -> str:
    return {"f6": _fmt6, "f2": _fmt, "bs": _bs, "pct": _pct_texto}[tipo](x)


def _datos_inflacion_desde_widgets(tipo: str) -> dict:
    datos: dict = {"tipo": tipo}
    if tipo == "variacion_acumulada":
        datos["variacion_pct"] = float(st.number_input(
            "Variación acumulada del período (%)", value=0.0, step=1.0, format="%.4f", key="inf_variacion"))
        if st.checkbox("Indicar la duración del período en meses (permite tasas equivalentes)",
                       value=False, key="inf_usa_meses"):
            datos["meses"] = float(st.number_input("Meses del período", min_value=0.0, value=12.0, step=1.0,
                                                   format="%.2f", key="inf_meses"))
    elif tipo == "tasa_periodica":
        a, b, c = st.columns(3)
        datos["tasa_pct"] = float(a.number_input("Tasa por período (%)", value=0.0, step=0.1,
                                                 format="%.4f", key="inf_tasa"))
        datos["periodicidad"] = b.selectbox("Periodicidad", list(PERIODICIDADES), key="inf_periodicidad")
        datos["periodos"] = float(c.number_input("Número de períodos", min_value=0.0, value=1.0, step=1.0,
                                                 format="%.2f", key="inf_periodos"))
    else:
        n = int(st.number_input("Cantidad de índices", min_value=2, max_value=MAX_INDICES_UI,
                                value=2, step=1, key="inf_n_indices"))
        indices = []
        for i in range(n):
            a, b = st.columns(2)
            periodo = a.text_input(f"Periodo del índice {i + 1} (AAAA-MM)", key=f"inf_periodo_{i}")
            valor = b.number_input(f"Valor del índice {i + 1}", value=0.0, step=1.0,
                                   format="%.4f", key=f"inf_valor_{i}")
            indices.append({"periodo": periodo.strip(), "valor": float(valor)})
        datos["indices"] = indices
        d, e = st.columns(2)
        datos["periodo_inicial"] = d.text_input("Periodo inicial (AAAA-MM)", key="inf_periodo_inicial").strip()
        datos["periodo_final"] = e.text_input("Periodo final (AAAA-MM)", key="inf_periodo_final").strip()
    return datos


def modulo_inflacion() -> None:
    st.header("Analizador de inflación")
    st.caption("Describe el efecto de una variación de precios sobre un monto y, si se indica, sobre un objetivo. "
               "El dato de inflación lo aporta usted: no hay índices precargados ni consultas externas. "
               "Todas las cifras salen de `analizar_inflacion`; este módulo no usa el respaldo local ni la "
               "asistencia conectada, y es una descripción, no una recomendación.")

    c1, c2 = st.columns(2)
    with c1:
        monto = st.number_input(f"Monto disponible al final del período ({MONEDA})", min_value=0.0, value=0.0,
                                step=100.0, format="%.2f", key="inf_monto")
    with c2:
        objetivo = None
        if st.checkbox("Indicar un objetivo (opcional)", value=False, key="inf_usa_objetivo"):
            objetivo = float(st.number_input(f"Objetivo a precios del inicio del período ({MONEDA})",
                                             min_value=0.0, value=0.0, step=100.0, format="%.2f",
                                             key="inf_objetivo"))

    st.subheader("Dato de inflación aportado por usted")
    etiqueta_tipo = st.selectbox("Tipo de dato", list(TIPOS_DATO_UI), key="inf_tipo")
    datos = _datos_inflacion_desde_widgets(TIPOS_DATO_UI[etiqueta_tipo])

    f1, f2, f3 = st.columns([2, 1, 1])
    fuente = f1.text_input("Fuente del dato (obligatoria)", key="inf_fuente",
                           help="Quién publica el dato (institución, informe, etc.). Sin fuente no se calcula.")
    etiqueta_ref = f2.selectbox("Tipo de referencia temporal", list(REFERENCIAS_UI), key="inf_ref_tipo",
                                help="Se admite exactamente una: fecha o periodo.")
    referencia = f3.text_input("Referencia temporal (obligatoria)", key="inf_ref",
                               placeholder="Ej.: 2026-11 o 2026-11-30")
    if fuente.strip():
        datos["fuente"] = fuente.strip()
    if referencia.strip():
        datos[REFERENCIAS_UI[etiqueta_ref]] = referencia.strip()

    if not fuente.strip() and not referencia.strip():
        st.info("Indique la fuente del dato y su referencia temporal (fecha o periodo) para analizar.")
        return

    try:
        res = analizar_inflacion(float(monto), datos, objetivo=objetivo)
    except EntradaInvalidaError as exc:
        st.error(f"Entrada inválida: {exc}")
        return

    r, m, uni = res["resultado"], res["resultado"]["monto"], res["unidades"]
    tarjetas = [
        ("Monto nominal", _bs(m["monto_nominal"]), uni["monto_nominal"]),
        ("Monto real a precios de inicio", _bs(m["monto_real_a_precios_de_inicio"]),
         uni["monto_real_a_precios_de_inicio"]),
        ("Monto equivalente al final", _bs(m["monto_nominal_equivalente_al_final"]),
         uni["monto_nominal_equivalente_al_final"]),
        ("Variación acumulada de precios", _pct_texto(r["variacion_acumulada_pct"]),
         uni["variacion_acumulada_pct"]),
        ("Pérdida (+) o ganancia (−) de poder adquisitivo", _pct_texto(r["perdida_poder_adquisitivo_pct"]),
         uni["perdida_poder_adquisitivo_pct"]),
    ]
    for col, (et, val, un) in zip(st.columns(5), tarjetas):
        col.markdown(_tarjeta(et, val, un), unsafe_allow_html=True)

    st.markdown(f"**Estado:** {ETIQUETAS_ESTADO_INFLACION.get(r['estado'], r['estado'])}")
    st.markdown(r["mensaje"])
    ref = r["referencia"]
    ref_texto = f"fecha {ref['fecha']}" if "fecha" in ref else f"período {ref['periodo']}"
    st.caption(f"Dato aportado por el usuario · tipo: {etiqueta_tipo} · fuente declarada: {ref['fuente']} · "
               f"referencia: {ref_texto}.")

    st.subheader("Factores y tasas equivalentes")
    st.dataframe(pd.DataFrame([{
        "Magnitud": etiqueta, "Valor": _formato_inflacion(r[clave], fmt), "Unidad": uni.get(clave, "—"),
    } for clave, etiqueta, fmt in FILAS_FACTORES if r[clave] is not None]), hide_index=True)
    if r["tasa_mensual_equivalente_pct"] is None:
        st.caption("No se indicó la duración del período en meses: el módulo no entrega tasas equivalentes.")

    if r["objetivo"] is not None:
        st.subheader("Efecto sobre el objetivo")
        st.dataframe(pd.DataFrame([{
            "Concepto": etiqueta, "Valor": _formato_inflacion(r["objetivo"][clave], fmt),
        } for clave, etiqueta, fmt in FILAS_OBJETIVO]), hide_index=True)
        st.caption("El objetivo se expresa a precios del inicio del período y el monto se entiende disponible "
                   "al final; las diferencias son descriptivas.")

    _transparencia(res, "Entradas y resultado crudo del analizador (auditoría)")


# =============================================================================
# MÓDULO 5 · ANÁLISIS DE NEGOCIO (agente: agente_negocio.asistir_negocio; motor: analizar_negocio)
# =============================================================================
ETIQUETAS_EQUILIBRIO = {
    "alcanzable": "Alcanzable",
    "sin_costos_fijos": "Sin costos fijos (equilibrio en 0 unidades)",
    "no_alcanzable": "No alcanzable (margen de contribución unitario <= 0)",
}
ETIQUETAS_PROYECCION = {"utilidad": "Utilidad", "equilibrio": "Resultado en equilibrio", "perdida": "Pérdida"}
ETIQUETAS_MAGNITUD_ESCENARIO = {
    "precio_unitario": "Precio unitario",
    "costo_variable_unitario": "Costo variable unitario",
    "costos_fijos": "Costos fijos",
    "unidades_proyectadas": "Unidades proyectadas",
}
TIPOS_CAMBIO_ESCENARIO = {"Variación porcentual (%)": "variacion_pct", "Valor absoluto": "absoluto"}
VARIACION_DE = dict(MAGNITUDES_ESCENARIO)
MAX_ESCENARIOS_NEGOCIO_UI = 4
FORMATO_INDICADOR = {
    "margen_contribucion_unitario": "bs",
    "margen_contribucion_pct": "pct",
    "punto_equilibrio_unidades_enteras": "n",
    "punto_equilibrio_ingresos": "bs",
    "utilidad_operativa": "bs",
    "margen_seguridad_pct": "pct",
}
FILAS_CASO_NEGOCIO = (
    ("precio_unitario", "Precio unitario", "bs"),
    ("costo_variable_unitario", "Costo variable unitario", "bs"),
    ("costos_fijos", "Costos fijos", "bs"),
    ("margen_contribucion_unitario", "Margen de contribución unitario", "bs"),
    ("margen_contribucion_pct", "Margen de contribución (%)", "pct"),
    ("punto_equilibrio_unidades", "Punto de equilibrio (unidades, con decimales)", "f2"),
    ("punto_equilibrio_unidades_enteras", "Punto de equilibrio (unidades enteras)", "n"),
    ("punto_equilibrio_ingresos", "Punto de equilibrio en ingresos", "bs"),
)
FILAS_PROYECCION_NEGOCIO = (
    ("unidades_proyectadas", "Unidades proyectadas", "f2"),
    ("ingresos", "Ingresos", "bs"),
    ("costos_variables_totales", "Costos variables totales", "bs"),
    ("costos_totales", "Costos totales", "bs"),
    ("utilidad_operativa", "Utilidad operativa", "bs"),
    ("margen_operativo_pct", "Margen operativo (%)", "pct"),
    ("margen_seguridad_unidades", "Margen de seguridad (unidades)", "f2"),
    ("margen_seguridad_ingresos", "Margen de seguridad en ingresos", "bs"),
    ("margen_seguridad_pct", "Margen de seguridad (%)", "pct"),
)


def _formato_negocio(valor, tipo: str) -> str:
    if valor is None:
        return "n/d"
    return {"bs": _bs, "pct": _pct_texto, "f2": _fmt, "n": str}[tipo](valor)


def _dif_texto(x: float | None) -> str:
    return "—" if x is None else ("+" if x > 0 else "") + _fmt(x)


def _panel_asistencia_negocio(out: dict) -> None:
    st.subheader("Asistencia conectada")
    st.markdown(f"**Modo activo:** `{out['modo']}`")
    motivo = out["motivo_fallback"]
    if motivo:
        aviso = st.warning if motivo.startswith(("Fallo", "El motor rechazó")) else st.info
        aviso(f"Se usa el modo local. Motivo: {motivo}")


def _transparencia_negocio(out: dict, nivel: str) -> None:
    ev = out["evaluacion"]
    st.subheader("Transparencia y auditoría")
    with st.expander("Explicación adaptada al nivel de análisis", expanded=True):
        st.markdown(f"**Nivel de análisis:** {etiqueta_nivel(nivel)}")
        st.caption(DESCRIPCIONES_NIVEL.get(nivel, ""))
        st.text(out["explicacion"])
    if out["modo"] == "hibrido":
        with st.expander("Explicación del agente local (referencia)"):
            st.text(out["explicacion_local"])
    with st.expander("Fórmulas y unidades"):
        st.dataframe(_tabla_formulas(ev), hide_index=True)
    with st.expander("Supuestos explícitos"):
        for supuesto in ev["supuestos"]:
            st.markdown(f"- {supuesto}")
    aud = ev["auditoria"]
    with st.expander("Verificaciones del motor"):
        st.caption(f"Todas las verificaciones OK: {'sí' if aud['todas_las_verificaciones_ok'] else 'no'} · "
                   f"huella de entradas (SHA-256): {aud['huella_entradas_sha256']}")
        st.dataframe(pd.DataFrame(aud["verificaciones"]), hide_index=True)
    with st.expander("Entradas, resultado y auditoría crudos del motor (auditoría JSON)"):
        st.json({"entradas": ev["entradas"], "resultado": ev["resultado"], "auditoria": aud}, expanded=False)
    st.caption(AVISO_EDUCATIVO)


def modulo_negocio(nivel: str, asistencia: bool = False, titulo: str = "Análisis de negocio") -> None:
    st.header(titulo)
    st.caption("Márgenes, punto de equilibrio, proyección operativa y escenarios What-If. Todas las cifras salen de "
               "`analizar_negocio` (a través del agente de negocio); la interfaz solo captura datos y presenta lo "
               "que devuelve. No usa el respaldo local. Es una descripción, no una recomendación.")

    consulta = st.text_input(
        "Consulta de negocio (opcional, lenguaje natural)", key="neg_consulta",
        placeholder="Ej.: Precio 50, costo variable 30 y costos fijos 4000; espero vender 300 unidades. "
                    "¿Qué pasa si el precio sube 10 %?",
        help="El agente solo toma cifras escritas en el texto y nunca estima las que faltan. Los campos de abajo "
             "tienen prioridad sobre la consulta.",
    ).strip()

    c1, c2, c3, c4 = st.columns(4)
    with c1:
        precio = st.number_input(f"Precio unitario ({MONEDA}/unidad)", min_value=0.0, value=None, step=1.0,
                                 format="%.2f", key="neg_precio")
    with c2:
        costo_variable = st.number_input(f"Costo variable unitario ({MONEDA}/unidad)", min_value=0.0, value=None,
                                         step=1.0, format="%.2f", key="neg_costo_variable")
    with c3:
        costos_fijos = st.number_input(f"Costos fijos del periodo ({MONEDA})", min_value=0.0, value=None,
                                       step=100.0, format="%.2f", key="neg_costos_fijos")
    with c4:
        unidades = st.number_input("Unidades proyectadas (opcional)", min_value=0.0, value=None, step=10.0,
                                   format="%.2f", key="neg_unidades")

    n_esc = int(st.number_input("Cantidad de escenarios What-If", min_value=0, max_value=MAX_ESCENARIOS_NEGOCIO_UI,
                                value=0, step=1, key="neg_n_esc"))
    escenarios = []
    for i in range(n_esc):
        a, b, c, d = st.columns(4)
        nombre = a.text_input(f"Nombre del escenario {i + 1}", value=f"Escenario {chr(65 + i)}", key=f"neg_nombre_{i}")
        base = b.selectbox(f"Magnitud del escenario {i + 1}", list(ETIQUETAS_MAGNITUD_ESCENARIO),
                           format_func=ETIQUETAS_MAGNITUD_ESCENARIO.get, key=f"neg_magnitud_{i}")
        tipo = c.selectbox(f"Tipo del escenario {i + 1}", list(TIPOS_CAMBIO_ESCENARIO), key=f"neg_tipo_{i}",
                           help="Variación porcentual: cambio % respecto al caso base. Valor absoluto: nuevo valor.")
        valor = d.number_input(f"Valor del escenario {i + 1}", value=0.0, step=1.0, format="%.2f",
                               key=f"neg_valor_{i}")
        clave = base if TIPOS_CAMBIO_ESCENARIO[tipo] == "absoluto" else VARIACION_DE[base]
        escenarios.append({"nombre": nombre, clave: float(valor)})

    proveedor, conexion = _config_asistencia() if asistencia else (None, None)
    try:
        out = asistir_negocio(
            consulta, nivel=nivel,
            precio_unitario=None if precio is None else float(precio),
            costo_variable_unitario=None if costo_variable is None else float(costo_variable),
            costos_fijos=None if costos_fijos is None else float(costos_fijos),
            unidades_proyectadas=None if unidades is None else float(unidades),
            escenarios=escenarios or None,
            habilitar_online=bool(asistencia), hay_conexion=conexion, proveedor_ia=proveedor,
        )
    except EntradaInvalidaError as exc:
        st.error(f"Entrada inválida: {exc}")
        return

    if out["estado"] == "datos_faltantes":
        st.info(out["mensaje_faltantes"])
        for aviso in out["avisos"]:
            st.info(aviso)
        if asistencia:
            _panel_asistencia_negocio(out)
        return

    cb = out["evaluacion"]["resultado"]["caso_base"]
    st.markdown(f"**Respuesta directa:** {out['respuesta_directa']}")
    indicadores = out["indicadores_clave"]
    for col, ind in zip(st.columns(len(indicadores)), indicadores):
        valor_txt = ("No alcanzable" if ind["valor"] is None
                     else _formato_negocio(ind["valor"], FORMATO_INDICADOR[ind["clave"]]))
        col.markdown(_tarjeta(ind["etiqueta"], valor_txt, ind["unidad"]), unsafe_allow_html=True)

    estado = f"**Equilibrio:** {ETIQUETAS_EQUILIBRIO.get(cb['estado_equilibrio'], cb['estado_equilibrio'])}"
    if cb["proyeccion"] is not None:
        est_p = cb["proyeccion"]["estado_proyeccion"]
        estado += f" · **Proyección:** {ETIQUETAS_PROYECCION.get(est_p, est_p)}"
    st.markdown(estado)
    st.caption("Origen de los datos: " + "; ".join(f"{k}: {v}" for k, v in out["origen_parametros"].items()) + ".")
    for aviso in out["avisos"]:
        st.info(aviso)
    if asistencia:
        _panel_asistencia_negocio(out)

    uni = out["evaluacion"]["unidades"]
    st.subheader("Caso base")
    filas = [(c, e, f, cb[c]) for c, e, f in FILAS_CASO_NEGOCIO]
    if cb["proyeccion"] is not None:
        filas += [(c, e, f, cb["proyeccion"][c]) for c, e, f in FILAS_PROYECCION_NEGOCIO]
    st.dataframe(pd.DataFrame([{
        "Magnitud": etiqueta, "Valor": _formato_negocio(valor, fmt), "Unidad": uni.get(clave, "—"),
    } for clave, etiqueta, fmt, valor in filas]), hide_index=True)

    esc = out["evaluacion"]["resultado"]["escenarios"]
    if esc:
        st.subheader("Escenarios What-If")
        st.dataframe(pd.DataFrame([{
            "Escenario": e["nombre"],
            "Cambios": ", ".join(f"{k}: {v}" for k, v in e["origen_parametros"].items() if v != "base"),
            f"Margen de contribución unitario ({MONEDA}/unidad)": _fmt(e["caso"]["margen_contribucion_unitario"]),
            "Punto de equilibrio (unidades enteras)": _formato_negocio(
                e["caso"]["punto_equilibrio_unidades_enteras"], "n"),
            f"Utilidad operativa ({MONEDA})": _formato_negocio(
                (e["caso"]["proyeccion"] or {}).get("utilidad_operativa"), "f2"),
            "Dif. margen de contribución unitario": _dif_texto(
                e["diferencias_vs_base"]["margen_contribucion_unitario"]),
            "Dif. utilidad operativa": _dif_texto(e["diferencias_vs_base"]["utilidad_operativa"]),
        } for e in esc]), hide_index=True)
        st.caption("Las diferencias las entrega el motor (escenario − caso base); son descriptivas, no una "
                   "recomendación.")

    _transparencia_negocio(out, nivel)


# =============================================================================
# MÓDULO 6 · LIBRO DE GASTOS
# =============================================================================
def modulo_libro(respaldo: RespaldoLocal) -> None:
    st.header("Libro de gastos")

    pendiente = st.session_state.pop("aviso_libro", None)
    if pendiente:
        getattr(st, pendiente[0])(pendiente[1])

    st.subheader("Registrar gasto")
    with st.form("form_gasto"):
        a, b, c = st.columns(3)
        fecha = a.date_input("Fecha", value=date.today())
        monto = b.number_input(f"Monto ({MONEDA})", min_value=0.0, step=1.0, format="%.2f")
        categoria = c.text_input("Categoría")
        d, e = st.columns([1, 2])
        tipo = d.text_input("Tipo", help="Texto libre, p. ej. fijo o variable.")
        observacion = e.text_input("Observación")
        confirmar_guardado = st.checkbox("Confirmo que deseo guardar este gasto en RespaldoLocal.")
        enviar = st.form_submit_button("Confirmar y guardar registro", disabled=not confirmar_guardado)

    if enviar:
        try:
            nuevo_id = respaldo.agregar_gasto(fecha, monto, categoria, tipo, observacion)
            st.session_state.pop("csv_bytes", None)
            st.success(f"Gasto #{nuevo_id} guardado en el respaldo local.")
        except DatoInvalidoError as exc:
            st.error(f"Dato inválido: {exc}")

    st.subheader("Registros guardados")
    todos = respaldo.listar_gastos()
    if not todos:
        st.info("Aún no hay registros en el respaldo.")
    else:
        categorias = sorted({g["categoria"] for g in todos})
        tipos = sorted({g["tipo"] for g in todos})
        f1, f2, f3 = st.columns(3)
        sel_cat = f1.selectbox("Categoría", ["(todas)", *categorias])
        sel_tipo = f2.selectbox("Tipo", ["(todos)", *tipos])
        desde = hasta = None
        if f3.checkbox("Filtrar por fechas"):
            fechas = [g["fecha"] for g in todos]
            rango = f3.date_input("Rango", value=(date.fromisoformat(min(fechas)),
                                                  date.fromisoformat(max(fechas))))
            if isinstance(rango, (tuple, list)) and len(rango) == 2:
                desde, hasta = rango

        filtro = dict(desde=desde, hasta=hasta,
                      categoria=None if sel_cat == "(todas)" else sel_cat,
                      tipo=None if sel_tipo == "(todos)" else sel_tipo)
        filas = respaldo.listar_gastos(**filtro)
        if filas:
            st.dataframe(pd.DataFrame(filas), hide_index=True,
                         column_config={"monto": st.column_config.NumberColumn(f"monto ({MONEDA})", format="%.2f")})
        else:
            st.info("Ningún registro coincide con los filtros.")
        st.caption(f"{len(filas)} registro(s) · total filtrado: {_bs(respaldo.total_gastado(**filtro))}")

    st.subheader("Intercambio CSV")
    x, y = st.columns(2)
    with x:
        st.caption("Exporta todos los gastos del respaldo (sin aplicar los filtros).")
        if st.button("Preparar exportación CSV"):
            with tempfile.TemporaryDirectory() as carpeta:
                destino = Path(carpeta) / "deltafin_gastos.csv"
                n = respaldo.exportar_gastos_csv(destino)
                st.session_state["csv_bytes"] = destino.read_bytes()
                st.session_state["csv_filas"] = n
        if "csv_bytes" in st.session_state:
            st.download_button(f"Descargar CSV ({st.session_state.get('csv_filas', 0)} filas)",
                               st.session_state["csv_bytes"],
                               file_name="deltafin_gastos.csv", mime="text/csv")
    with y:
        subido = st.file_uploader("Importar CSV de gastos", type=["csv"])
        omitir = st.checkbox("Omitir filas duplicadas", value=True,
                             help="Evita repetir gastos idénticos al reimportar un respaldo.")
        if subido is not None and st.button("Importar al respaldo"):
            try:
                with tempfile.TemporaryDirectory() as carpeta:
                    origen = Path(carpeta) / "importar.csv"
                    origen.write_bytes(subido.getvalue())
                    n = respaldo.importar_gastos_csv(origen, omitir_duplicados=omitir)
                st.session_state.pop("csv_bytes", None)
                st.session_state["aviso_libro"] = ("success", f"Importación completada: {n} fila(s) nueva(s).")
                st.rerun()
            except ImportacionError as exc:
                st.error(f"No se importó nada. {exc}")


# =============================================================================
# MARCA Y NAVEGACIÓN DE VISTAS SEPARADAS
# =============================================================================
SVG_DELTA = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 120">
<polygon points="60,8 106,34 106,86 60,112 14,86 14,34" fill="#ffffff" stroke="#16324f" stroke-width="6"/>
<path d="M22,56 L22,38 L60,16 L98,38 L98,56" fill="none" stroke="#16324f" stroke-width="7" stroke-linecap="round"/>
<path d="M22,66 L22,82 L56,102" fill="none" stroke="#2ea9a0" stroke-width="7" stroke-linecap="round"/>
<path d="M64,102 L98,82 L98,66" fill="none" stroke="#cfa03a" stroke-width="7" stroke-linecap="round"/>
<circle cx="60" cy="60" r="14" fill="none" stroke="#16324f" stroke-width="4"/>
<text x="60" y="65" text-anchor="middle" font-family="Georgia, serif" font-size="16" font-weight="bold" fill="#16324f">&#931;</text>
</svg>"""
SVG_DATA_URI = "data:image/svg+xml;base64," + base64.b64encode(SVG_DELTA.encode("utf-8")).decode("ascii")


def _buscar_logo_local() -> Path | None:
    """Busca primero nombres habituales del logo y luego otras imágenes locales de marca."""
    bases = [Path(__file__).resolve().parent]
    cwd = Path.cwd().resolve()
    if cwd not in bases:
        bases.append(cwd)
    extensiones = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".ico"}
    preferidos = (
        "logo_deltafin",
        "deltafin_logo",
        "logo",
        "delta_fin_logo",
        "deltafin",
        "whatsapp image 2026-11-30 at 22.28.08",
    )
    ignorar = {".git", ".pytest_cache", "__pycache__", ".venv", "venv", "node_modules", "dist", "build"}
    archivos: list[Path] = []
    vistos: set[Path] = set()
    for base in bases:
        try:
            for p in base.rglob("*"):
                if not p.is_file() or p.suffix.lower() not in extensiones:
                    continue
                if any(parte in ignorar for parte in p.parts):
                    continue
                rp = p.resolve()
                if rp not in vistos:
                    vistos.add(rp)
                    archivos.append(rp)
        except OSError:
            continue

    archivos.sort(key=lambda p: (len(p.parts), str(p).lower()))
    for nombre in preferidos:
        for p in archivos:
            if p.stem.lower() == nombre:
                return p
    for p in archivos:
        if any(k in p.stem.lower() for k in ("logo", "marca", "deltafin", "whatsapp")):
            return p
    return archivos[0] if archivos else None


def _mostrar_marca(contenedor, logo: Path | None, ancho: int = 116) -> None:
    if logo is not None:
        try:
            contenedor.image(str(logo), width=ancho)
            return
        except Exception:
            pass
    contenedor.markdown(
        f'<img src="{SVG_DATA_URI}" alt="Emblema DELTA FIN" '
        f'style="width:{ancho}px;height:auto;display:block;"/>',
        unsafe_allow_html=True,
    )


VISTAS = (
    "Chat",
    "Simulador de negocios",
    "Simulador de metas",
    "Analizador de negocios",
    "Evaluación y sensibilidad",
    "Detector de gastos",
    "Analizador de inflación",
    "Libro de gastos",
    "Punto de equilibrio",
    "Proponer gasto",
)


def _vista_chat(respaldo: RespaldoLocal, nivel: str) -> None:
    """Chat local. Los resultados financieros se delegan a los motores existentes."""
    st.markdown("## ¿Qué te gustaría comprender hoy?")
    st.caption("Puedes conversar sobre tus finanzas o tu negocio. Las cifras solo se presentan cuando el motor las valida.")
    with st.expander("Borrador de cifras sueltas (no se guarda)", expanded=False):
        borrador_cifras = st.text_area(
            "Anota montos, fechas o conceptos que quieras ordenar antes de analizarlos",
            placeholder="Ej.: 120 Bs transporte · 450 Bs alquiler · 2026-12",
            key="delta_borrador_cifras",
            help="Este espacio es temporal: no calcula ni escribe datos en RespaldoLocal.",
        )
        if st.button("Añadir borrador a la conversación", key="delta_add_borrador"):
            if borrador_cifras.strip():
                st.session_state.setdefault("delta_chat_mensajes", []).append(
                    {"role": "user", "content": "Borrador de cifras (pendiente de validar):\n" + borrador_cifras.strip()}
                )
                st.rerun()

    with st.expander("Datos para evaluar tu presupuesto personal", expanded=False):
        a, b, c = st.columns(3)
        presupuesto = a.number_input(f"Presupuesto mensual ({MONEDA})", min_value=0.0, value=0.0,
                                     step=100.0, key="chat_presupuesto")
        periodo = b.text_input("Periodo (AAAA-MM)", value=date.today().strftime("%Y-%m"), key="chat_periodo")
        dia = c.number_input("Día actual", min_value=1, max_value=31, value=date.today().day, key="chat_dia")
        st.caption("Completa estos datos si tu consulta requiere una evaluación presupuestaria.")

    if "delta_chat_mensajes" not in st.session_state:
        st.session_state.delta_chat_mensajes = [{
            "role": "assistant",
            "content": "Hola. Soy DELTA FIN. Puedo ayudarte a revisar tu presupuesto, analizar un negocio o abrir un módulo específico. ¿Qué situación quieres comprender?",
        }]
    for msg in st.session_state.delta_chat_mensajes:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])

    try:
        entrada_chat = st.chat_input(
            "Escribe tu consulta financiera…",
            key="delta_chat_input",
            accept_audio=True,
            accept_file="multiple",
        )
    except TypeError:
        entrada_chat = st.chat_input("Escribe tu consulta financiera…", key="delta_chat_input")

    consulta = ""
    adjuntos = []
    audio_recibido = None
    if entrada_chat is not None:
        if hasattr(entrada_chat, "text") or hasattr(entrada_chat, "files") or hasattr(entrada_chat, "audio"):
            consulta = (getattr(entrada_chat, "text", None) or "").strip()
            adjuntos = list(getattr(entrada_chat, "files", None) or [])
            audio_recibido = getattr(entrada_chat, "audio", None)
        elif isinstance(entrada_chat, dict):
            consulta = (entrada_chat.get("text") or "").strip()
            adjuntos = list(entrada_chat.get("files") or [])
            audio_recibido = entrada_chat.get("audio")
        else:
            consulta = str(entrada_chat).strip()

    if audio_recibido is not None:
        st.session_state.setdefault("delta_chat_mensajes", []).append({
            "role": "assistant",
            "content": "Se recibió una nota de audio en el chat local. Escribe o confirma el monto y concepto en texto para que el motor calcule sin estimar cifras.",
        })

    if adjuntos:
        nombres_adj = ", ".join(getattr(f, "name", "archivo") for f in adjuntos)
        st.session_state.setdefault("delta_chat_mensajes", []).append({
            "role": "assistant",
            "content": f"Archivos recibidos en el chat: {nombres_adj}. Para importarlos al respaldo local de forma segura, revisa el Libro de gastos.",
        })

    if consulta:
        st.session_state.delta_chat_mensajes.append({"role": "user", "content": consulta})
        palabras_negocio = ("negocio", "emprend", "precio", "costo variable", "costos fijos",
                            "punto de equilibrio", "margen", "ventas", "producto", "unidades")
        try:
            if any(p in consulta.lower() for p in palabras_negocio):
                out = asistir_negocio(consulta, nivel=nivel, habilitar_online=False,
                                      hay_conexion=False, proveedor_ia=None)
                if out["estado"] == "datos_faltantes":
                    respuesta = out["mensaje_faltantes"]
                else:
                    respuesta = out["respuesta_directa"]
                    st.session_state.delta_chat_ultimo_negocio = out
            else:
                if presupuesto <= 0:
                    respuesta = ("Para evaluar tu presupuesto necesito que completes el presupuesto mensual "
                                 "en el panel superior y envíes nuevamente tu consulta. También puedes abrir "
                                 "«Evaluación y sensibilidad» para trabajar con todos los parámetros.")
                else:
                    out = asistir(respaldo, consulta, nivel=nivel, presupuesto_total=float(presupuesto),
                                  anio_mes=periodo, dia_actual=int(dia), habilitar_online=False,
                                  hay_conexion=False, proveedor_ia=None)
                    respuesta = out["explicacion"]
                    st.session_state.delta_chat_ultimo_personal = out
                    if out.get("gastos_propuestos"):
                        st.session_state.delta_chat_gastos = out["gastos_propuestos"]
        except (EntradaInvalidaError, ValueError, TypeError) as exc:
            respuesta = f"No puedo validar esa consulta todavía: {exc}"
        except Exception as exc:
            respuesta = f"No se pudo completar el análisis: {type(exc).__name__}: {exc}"
        st.session_state.delta_chat_mensajes.append({"role": "assistant", "content": respuesta})
        st.rerun()

    if st.session_state.get("delta_chat_gastos"):
        st.divider()
        st.subheader("Gastos propuestos · todavía no guardados")
        st.dataframe(pd.DataFrame(st.session_state.delta_chat_gastos), hide_index=True)
        st.caption("Esta propuesta no modifica el respaldo local. Usa «Proponer gasto» o confirma el guardado desde el panel correspondiente.")


def _vista_proponer_gasto(respaldo: RespaldoLocal) -> None:
    st.header("Proponer gasto")
    st.caption("Primero se prepara un borrador. El respaldo local solo cambia después de una confirmación explícita.")
    with st.form("delta_proponer_gasto_form"):
        a, b, c = st.columns(3)
        fecha = a.date_input("Fecha", value=date.today(), key="proponer_fecha")
        monto = b.number_input(f"Monto ({MONEDA})", min_value=0.01, value=1.0, step=1.0, key="proponer_monto")
        categoria = c.text_input("Categoría", key="proponer_categoria")
        d, e = st.columns(2)
        tipo = d.text_input("Tipo", value="variable", key="proponer_tipo")
        observacion = e.text_input("Observación", key="proponer_observacion")
        preparar = st.form_submit_button("Preparar borrador")
    if preparar:
        if not categoria.strip() or not tipo.strip():
            st.error("Completa la categoría y el tipo antes de preparar el borrador.")
        else:
            st.session_state.delta_gasto_borrador = {
                "fecha": fecha, "monto": float(monto), "categoria": categoria.strip(),
                "tipo": tipo.strip(), "observacion": observacion.strip(),
            }
    borrador = st.session_state.get("delta_gasto_borrador")
    if borrador:
        st.subheader("Revisión del borrador")
        st.dataframe(pd.DataFrame([{**borrador, "fecha": borrador["fecha"].isoformat()}]), hide_index=True)
        confirmar = st.checkbox("Confirmo que deseo escribir este gasto en RespaldoLocal.", key="confirmar_gasto_borrador")
        guardar, descartar = st.columns(2)
        if guardar.button("Confirmar y guardar en RespaldoLocal", type="primary", disabled=not confirmar,
                          use_container_width=True):
            try:
                nuevo_id = respaldo.agregar_gasto(**borrador)
                st.session_state.pop("delta_gasto_borrador", None)
                st.session_state["confirmar_gasto_borrador"] = False
                st.success(f"Gasto #{nuevo_id} guardado tras tu confirmación.")
            except DatoInvalidoError as exc:
                st.error(f"No se guardó el gasto: {exc}")
        if descartar.button("Descartar borrador", use_container_width=True):
            st.session_state.pop("delta_gasto_borrador", None)
            st.session_state["confirmar_gasto_borrador"] = False
            st.info("Borrador descartado. No se escribió ningún dato.")


def _vista_negocio(nivel: str, asistencia: bool, vista: str) -> None:
    if vista == "Simulador de negocios":
        st.caption("Prueba valores y escenarios What-If sin escribir en el respaldo local.")
    elif vista == "Punto de equilibrio":
        st.caption("Introduce precio, costo variable y costos fijos. El resultado procede del analizador de negocio.")
    modulo_negocio(nivel, asistencia, titulo=vista)


# =============================================================================
# PRINCIPAL
# =============================================================================
def main() -> None:
    logo = _buscar_logo_local()
    try:
        respaldo = RespaldoLocal(str(RUTA_DB))
    except (sqlite3.Error, OSError) as exc:
        st.error(f"No se pudo abrir el respaldo local: {exc}")
        st.stop()

    try:
        if "delta_vista_activa" not in st.session_state:
            st.session_state.delta_vista_activa = "Chat"
        with st.sidebar:
            _mostrar_marca(st, logo, 104)
            st.markdown("### DELTA FIN")
            st.caption("El cálculo decide y el lenguaje explica.")
            st.divider()
            st.markdown("**Nivel de explicación**")
            nivel = st.selectbox(
                "Profundidad", list(NIVELES), index=min(1, len(NIVELES) - 1),
                format_func=etiqueta_nivel, key="delta_nivel_vistas",
                help="Esencial: directo. Analítico: escenarios. Técnico: trazabilidad completa.",
                label_visibility="collapsed",
            )
            st.caption(DESCRIPCIONES_NIVEL.get(nivel, ""))
            asistencia = st.toggle(
                "Asistencia conectada (opcional)", value=False, key="delta_asistencia_vistas",
                help="Desactivada por defecto. El cálculo siempre lo realizan los módulos locales.",
            )
            if asistencia:
                proveedor, _ = _config_asistencia()
                st.caption("Proveedor configurado." if proveedor is not None else "Sin proveedor: modo local.")
            else:
                st.caption("Modo local · sin consultas externas.")
                for clave in _CLAVES_ASISTENCIA:
                    st.session_state.pop(clave, None)
            st.divider()
            st.markdown("**Vistas**")
            for opcion in VISTAS:
                if st.button(
                    opcion, key=f"nav_{opcion}", use_container_width=True,
                    type="primary" if st.session_state.delta_vista_activa == opcion else "secondary",
                ):
                    st.session_state.delta_vista_activa = opcion
                    st.rerun()
            st.divider()
            st.caption(f"Respaldo local: {RUTA_DB.name}")
            st.caption(f"Gastos registrados: {len(respaldo.listar_gastos())}")

        hlogo, htitle = st.columns([1, 5], vertical_alignment="center")
        _mostrar_marca(hlogo, logo, 82)
        with htitle:
            st.markdown("# DELTA FIN")
            st.caption("Centro de análisis financiero · «el cálculo decide y el lenguaje explica»")
        st.divider()

        vista = st.session_state.delta_vista_activa
        if vista == "Chat":
            _vista_chat(respaldo, nivel)
        elif vista == "Simulador de negocios":
            _vista_negocio(nivel, asistencia, vista)
        elif vista == "Simulador de metas":
            modulo_metas()
        elif vista == "Analizador de negocios":
            _vista_negocio(nivel, asistencia, vista)
        elif vista == "Evaluación y sensibilidad":
            modulo_evaluacion(respaldo, nivel, asistencia)
        elif vista == "Detector de gastos":
            modulo_detector(respaldo)
        elif vista == "Analizador de inflación":
            modulo_inflacion()
        elif vista == "Libro de gastos":
            modulo_libro(respaldo)
        elif vista == "Punto de equilibrio":
            _vista_negocio(nivel, asistencia, vista)
        elif vista == "Proponer gasto":
            _vista_proponer_gasto(respaldo)
    finally:
        respaldo.cerrar()


main()
