"""Respaldo local (sin internet) para el Agente Financiero Matemático.

Guarda en el propio equipo:
  * `gastos`: registro de gastos (fecha, monto, categoría, tipo, observación).
  * `referencias`: datos de referencia (por ejemplo, inflación o tasas) con
    su fecha de actualización, para poder trabajar sin conexión y saber qué
    tan viejo es cada dato.

Usa solo la biblioteca estándar (sqlite3, csv): no hay llamadas de red.

IMPORTANTE: este módulo NO trae cifras precargadas. Los valores de referencia
los carga el usuario o se importan desde un CSV con su fuente y fecha.
"""

from __future__ import annotations

import csv
import math
import os
import sqlite3
import tempfile
from datetime import date, datetime
from pathlib import Path
from typing import Any

# Columnas de los CSV (el orden es el que se escribe al exportar).
COLUMNAS_GASTOS = ("fecha", "monto", "categoria", "tipo", "observacion")
COLUMNAS_REFERENCIAS = ("clave", "valor", "unidad", "fuente", "fecha_actualizacion")


class DatoInvalidoError(ValueError):
    """Un dato (fecha, monto, texto...) no es válido."""


class ImportacionError(ValueError):
    """Un CSV no se pudo importar (no se guarda nada si falla)."""


# ---------------------------------------------------------------------------
# Validación y normalización
# ---------------------------------------------------------------------------

def _normalizar_fecha(valor: Any, nombre: str = "fecha") -> str:
    """Devuelve la fecha en formato ISO 'AAAA-MM-DD'. Acepta date, datetime o texto ISO."""
    if isinstance(valor, datetime):
        return valor.date().isoformat()
    if isinstance(valor, date):
        return valor.isoformat()
    if isinstance(valor, str):
        try:
            return date.fromisoformat(valor.strip()).isoformat()
        except ValueError:
            pass
    raise DatoInvalidoError(f"'{nombre}' debe ser una fecha válida 'AAAA-MM-DD' (se recibió {valor!r}).")


def _normalizar_numero(valor: Any, nombre: str) -> float:
    """Convierte a float finito. Si es texto acepta coma decimal ('12,5') cuando no hay punto."""
    if isinstance(valor, bool):
        raise DatoInvalidoError(f"'{nombre}' debe ser un número.")
    if isinstance(valor, str):
        texto = valor.strip()
        if "," in texto and "." not in texto:
            texto = texto.replace(",", ".")
        try:
            valor = float(texto)
        except ValueError:
            raise DatoInvalidoError(f"'{nombre}' debe ser un número (se recibió {valor!r}).") from None
    if not isinstance(valor, (int, float)) or not math.isfinite(valor):
        raise DatoInvalidoError(f"'{nombre}' debe ser un número finito (se recibió {valor!r}).")
    return float(valor)


def _normalizar_monto(valor: Any) -> float:
    monto = _normalizar_numero(valor, "monto")
    if monto < 0:
        raise DatoInvalidoError("'monto' no puede ser negativo.")
    return round(monto, 2)


def _texto_obligatorio(valor: Any, nombre: str) -> str:
    if not isinstance(valor, str) or not valor.strip():
        raise DatoInvalidoError(f"'{nombre}' es obligatorio y no puede estar vacío.")
    return valor.strip()


# ---------------------------------------------------------------------------
# Clase principal
# ---------------------------------------------------------------------------

class RespaldoLocal:
    """Acceso a la base SQLite local. Se puede usar con `with`.

    Ejemplo:
        with RespaldoLocal("finanzas.db") as r:
            r.agregar_gasto("2026-11-03", 12.5, "transporte", "variable", "micro")
            total = r.total_gastado("2026-11-01", "2026-11-30")
    """

    def __init__(self, ruta_db: str | os.PathLike = "finanzas_local.db") -> None:
        ruta = str(ruta_db)
        if ruta != ":memory:":
            Path(ruta).parent.mkdir(parents=True, exist_ok=True)
        self.ruta_db = ruta
        self.conn = sqlite3.connect(ruta)
        self.conn.row_factory = sqlite3.Row
        self._crear_tablas()

    # -- ciclo de vida -------------------------------------------------------
    def __enter__(self) -> "RespaldoLocal":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.cerrar()

    def cerrar(self) -> None:
        self.conn.close()

    def _crear_tablas(self) -> None:
        with self.conn:  # confirma (commit) al salir, o revierte si hay error
            self.conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS gastos (
                    id            INTEGER PRIMARY KEY AUTOINCREMENT,
                    fecha         TEXT NOT NULL,                 -- AAAA-MM-DD
                    monto         REAL NOT NULL CHECK (monto >= 0),
                    categoria     TEXT NOT NULL,
                    tipo          TEXT NOT NULL,                 -- texto libre (p. ej. fijo/variable)
                    observacion   TEXT NOT NULL DEFAULT '',
                    creado_en     TEXT NOT NULL DEFAULT (datetime('now'))
                );
                CREATE INDEX IF NOT EXISTS idx_gastos_fecha ON gastos (fecha);

                CREATE TABLE IF NOT EXISTS referencias (
                    clave                TEXT PRIMARY KEY,       -- p. ej. 'inflacion_mensual'
                    valor                REAL NOT NULL,
                    unidad               TEXT NOT NULL DEFAULT '',
                    fuente               TEXT NOT NULL DEFAULT '',
                    fecha_actualizacion  TEXT NOT NULL           -- AAAA-MM-DD
                );
                """
            )

    # -- gastos --------------------------------------------------------------
    def agregar_gasto(self, fecha: Any, monto: Any, categoria: str, tipo: str,
                      observacion: str = "") -> int:
        """Guarda un gasto y devuelve su id. Valida todos los campos."""
        fila = (
            _normalizar_fecha(fecha),
            _normalizar_monto(monto),
            _texto_obligatorio(categoria, "categoria"),
            _texto_obligatorio(tipo, "tipo"),
            (observacion or "").strip(),
        )
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO gastos (fecha, monto, categoria, tipo, observacion) VALUES (?, ?, ?, ?, ?)",
                fila,
            )
        return int(cur.lastrowid)

    def _filtro(self, desde: Any, hasta: Any, categoria: str | None, tipo: str | None) -> tuple[str, list]:
        """Arma el WHERE con parámetros (nunca se pega texto del usuario en el SQL)."""
        condiciones, params = [], []
        if desde is not None:
            condiciones.append("fecha >= ?"); params.append(_normalizar_fecha(desde, "desde"))
        if hasta is not None:
            condiciones.append("fecha <= ?"); params.append(_normalizar_fecha(hasta, "hasta"))
        if categoria is not None:
            condiciones.append("categoria = ?"); params.append(categoria.strip())
        if tipo is not None:
            condiciones.append("tipo = ?"); params.append(tipo.strip())
        where = (" WHERE " + " AND ".join(condiciones)) if condiciones else ""
        return where, params

    def listar_gastos(self, desde: Any = None, hasta: Any = None,
                      categoria: str | None = None, tipo: str | None = None) -> list[dict]:
        where, params = self._filtro(desde, hasta, categoria, tipo)
        filas = self.conn.execute(
            f"SELECT id, fecha, monto, categoria, tipo, observacion FROM gastos{where} ORDER BY fecha, id",
            params,
        ).fetchall()
        return [dict(f) for f in filas]

    def total_gastado(self, desde: Any = None, hasta: Any = None,
                      categoria: str | None = None, tipo: str | None = None) -> float:
        """Suma de montos del período (ambos extremos incluidos). Sirve como
        `gastado_hasta_hoy` para `alerta_fin_de_mes`."""
        where, params = self._filtro(desde, hasta, categoria, tipo)
        total = self.conn.execute(f"SELECT COALESCE(SUM(monto), 0) FROM gastos{where}", params).fetchone()[0]
        return round(float(total), 2)

    # -- referencias ---------------------------------------------------------
    def guardar_referencia(self, clave: str, valor: Any, fecha_actualizacion: Any,
                           unidad: str = "", fuente: str = "") -> None:
        """Crea o actualiza un dato de referencia. Los valores los aporta el usuario."""
        fila = (
            _texto_obligatorio(clave, "clave"),
            _normalizar_numero(valor, "valor"),
            (unidad or "").strip(),
            (fuente or "").strip(),
            _normalizar_fecha(fecha_actualizacion, "fecha_actualizacion"),
        )
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO referencias (clave, valor, unidad, fuente, fecha_actualizacion) "
                "VALUES (?, ?, ?, ?, ?)",
                fila,
            )

    def obtener_referencia(self, clave: str) -> dict | None:
        fila = self.conn.execute(
            "SELECT clave, valor, unidad, fuente, fecha_actualizacion FROM referencias WHERE clave = ?",
            (clave.strip(),),
        ).fetchone()
        return dict(fila) if fila else None

    def listar_referencias(self) -> list[dict]:
        filas = self.conn.execute(
            "SELECT clave, valor, unidad, fuente, fecha_actualizacion FROM referencias ORDER BY clave"
        ).fetchall()
        return [dict(f) for f in filas]

    def dias_desde_actualizacion(self, clave: str, hoy: Any = None) -> int | None:
        """Días transcurridos desde la última actualización (None si la clave no existe).
        Útil para avisar al usuario que un dato offline puede estar desactualizado."""
        ref = self.obtener_referencia(clave)
        if ref is None:
            return None
        hoy_d = date.fromisoformat(_normalizar_fecha(hoy)) if hoy is not None else date.today()
        return (hoy_d - date.fromisoformat(ref["fecha_actualizacion"])).days

    # -- CSV: gastos ---------------------------------------------------------
    def exportar_gastos_csv(self, ruta: str | os.PathLike) -> int:
        """Escribe todos los gastos en un CSV. Devuelve la cantidad de filas."""
        filas = [[g[c] for c in COLUMNAS_GASTOS] for g in self.listar_gastos()]
        _escribir_csv(ruta, COLUMNAS_GASTOS, filas)
        return len(filas)

    def importar_gastos_csv(self, ruta: str | os.PathLike, omitir_duplicados: bool = False) -> int:
        """Importa gastos desde un CSV. Todo o nada: si una fila es inválida no se guarda ninguna.

        `omitir_duplicados=True` ignora filas idénticas (los 5 campos) a las ya
        guardadas o repetidas en el archivo; úsalo al reimportar un respaldo.
        Devuelve cuántas filas se guardaron.
        """
        nuevas: list[tuple] = []
        vistos: set[tuple] = set()
        if omitir_duplicados:
            vistos = {(g["fecha"], g["monto"], g["categoria"], g["tipo"], g["observacion"])
                      for g in self.listar_gastos()}
        for n, fila in _leer_csv(ruta, COLUMNAS_GASTOS):
            try:
                registro = (
                    _normalizar_fecha(fila["fecha"]),
                    _normalizar_monto(fila["monto"]),
                    _texto_obligatorio(fila["categoria"], "categoria"),
                    _texto_obligatorio(fila["tipo"], "tipo"),
                    (fila["observacion"] or "").strip(),
                )
            except DatoInvalidoError as e:
                raise ImportacionError(f"Fila {n} del CSV: {e}") from None
            if omitir_duplicados:
                if registro in vistos:
                    continue
                vistos.add(registro)
            nuevas.append(registro)
        with self.conn:
            self.conn.executemany(
                "INSERT INTO gastos (fecha, monto, categoria, tipo, observacion) VALUES (?, ?, ?, ?, ?)",
                nuevas,
            )
        return len(nuevas)

    # -- CSV: referencias ----------------------------------------------------
    def exportar_referencias_csv(self, ruta: str | os.PathLike) -> int:
        filas = [[r[c] for c in COLUMNAS_REFERENCIAS] for r in self.listar_referencias()]
        _escribir_csv(ruta, COLUMNAS_REFERENCIAS, filas)
        return len(filas)

    def importar_referencias_csv(self, ruta: str | os.PathLike) -> int:
        """Importa referencias (todo o nada). Si la clave ya existe se reemplaza."""
        nuevas: list[tuple] = []
        for n, fila in _leer_csv(ruta, COLUMNAS_REFERENCIAS):
            try:
                nuevas.append((
                    _texto_obligatorio(fila["clave"], "clave"),
                    _normalizar_numero(fila["valor"], "valor"),
                    (fila["unidad"] or "").strip(),
                    (fila["fuente"] or "").strip(),
                    _normalizar_fecha(fila["fecha_actualizacion"], "fecha_actualizacion"),
                ))
            except DatoInvalidoError as e:
                raise ImportacionError(f"Fila {n} del CSV: {e}") from None
        with self.conn:
            self.conn.executemany(
                "INSERT OR REPLACE INTO referencias (clave, valor, unidad, fuente, fecha_actualizacion) "
                "VALUES (?, ?, ?, ?, ?)",
                nuevas,
            )
        return len(nuevas)


# ---------------------------------------------------------------------------
# Utilidades CSV (UTF-8 con BOM para que Excel respete las tildes)
# ---------------------------------------------------------------------------

def _escribir_csv(ruta: str | os.PathLike, columnas: tuple[str, ...], filas: list[list]) -> None:
    """Escribe de forma atómica: primero a un archivo temporal y luego lo renombra."""
    destino = Path(ruta)
    destino.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=destino.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(columnas)
            w.writerows(filas)
        os.replace(tmp, destino)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def _leer_csv(ruta: str | os.PathLike, columnas: tuple[str, ...]):
    """Genera (número_de_fila, dict). Exige que estén todas las columnas esperadas."""
    try:
        f = open(ruta, newline="", encoding="utf-8-sig")
    except OSError as e:
        raise ImportacionError(f"No se pudo abrir '{ruta}': {e.strerror or e}") from None
    with f:
        lector = csv.DictReader(f)
        faltan = [c for c in columnas if c not in (lector.fieldnames or [])]
        if faltan:
            raise ImportacionError(f"Al CSV le faltan las columnas: {', '.join(faltan)}.")
        for n, fila in enumerate(lector, start=2):  # la fila 1 es el encabezado
            # Los campos ausentes en una fila corta llegan como None.
            yield n, {c: (fila.get(c) if fila.get(c) is not None else "") for c in columnas}
