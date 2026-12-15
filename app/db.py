"""SQLite database layer with WAL mode, atomic reservations, and webhook idempotency."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any


class DBError(Exception):
    """Base database exception."""


class PuestoNotFoundError(DBError):
    """Raised when a puesto does not exist."""


class ItemNotFoundError(DBError):
    """Raised when an item does not exist."""


class ForbiddenEditError(DBError):
    """Raised when edit_token does not match."""


class ItemUnavailableError(DBError):
    """Raised when one or more items are not available to reserve."""


class InvalidAmountError(DBError):
    """Raised when computed amount is outside CoDi bounds."""


class PhotoLimitError(DBError):
    """Raised when a puesto has reached the maximum number of photos."""


MAX_FOTOS_PER_PUESTO = 6


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS puestos (
    id TEXT PRIMARY KEY,
    nombre TEXT NOT NULL,
    imagen_path TEXT NOT NULL,
    imagen_width INTEGER NOT NULL DEFAULT 1200,
    imagen_height INTEGER NOT NULL DEFAULT 900,
    edit_token TEXT NOT NULL,
    publicado INTEGER NOT NULL DEFAULT 0,
    es_ejemplo INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS puesto_fotos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    puesto_id TEXT NOT NULL REFERENCES puestos(id) ON DELETE CASCADE,
    imagen_path TEXT NOT NULL,
    imagen_width INTEGER NOT NULL DEFAULT 1200,
    imagen_height INTEGER NOT NULL DEFAULT 900,
    orden INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_puesto_fotos_puesto ON puesto_fotos(puesto_id, orden, id);

CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    puesto_id TEXT NOT NULL REFERENCES puestos(id) ON DELETE CASCADE,
    foto_id INTEGER REFERENCES puesto_fotos(id),
    nombre TEXT NOT NULL,
    precio_centavos INTEGER NOT NULL CHECK(precio_centavos >= 1 AND precio_centavos <= 800000),
    stock INTEGER NOT NULL DEFAULT 1 CHECK(stock = 1),
    polygon_json TEXT NOT NULL,
    estado TEXT NOT NULL DEFAULT 'disponible' CHECK(estado IN ('disponible', 'apartado', 'vendido')),
    apartado_hasta INTEGER,
    apartado_cobro_id INTEGER
);

CREATE INDEX IF NOT EXISTS idx_items_puesto_estado ON items(puesto_id, estado);

CREATE TABLE IF NOT EXISTS cobros (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    puesto_id TEXT NOT NULL REFERENCES puestos(id),
    num_ref TEXT NOT NULL,
    pey_id TEXT,
    qr_string TEXT,
    monto_visual_centavos INTEGER NOT NULL,
    monto_cobrado_centavos INTEGER NOT NULL,
    metodo TEXT NOT NULL CHECK(metodo IN ('qr', 'pn')),
    estado TEXT NOT NULL CHECK(estado IN ('creando', 'pendiente', 'pagado', 'expirado', 'conflicto', 'fallido')),
    expira_en INTEGER NOT NULL,
    last_reconcile_at INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_cobros_pey_id ON cobros(pey_id);
CREATE INDEX IF NOT EXISTS idx_cobros_num_ref ON cobros(num_ref);
CREATE INDEX IF NOT EXISTS idx_cobros_puesto ON cobros(puesto_id);

CREATE TABLE IF NOT EXISTS cobro_items (
    cobro_id INTEGER NOT NULL REFERENCES cobros(id) ON DELETE CASCADE,
    item_id INTEGER NOT NULL REFERENCES items(id),
    precio_centavos INTEGER NOT NULL,
    PRIMARY KEY (cobro_id, item_id)
);

CREATE TABLE IF NOT EXISTS pagos_webhook (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    transaction_id TEXT NOT NULL UNIQUE,
    webhook_id TEXT UNIQUE,
    cobro_id INTEGER REFERENCES cobros(id),
    amount_centavos INTEGER NOT NULL,
    date_paid INTEGER,
    resultado TEXT NOT NULL CHECK(resultado IN ('aplicado', 'duplicado_qr', 'tardio_conflicto', 'monto_invalido')),
    created_at INTEGER NOT NULL
);
"""


def get_connection(db_path: Path) -> sqlite3.Connection:
    """Open a configured SQLite connection with WAL, busy_timeout, and foreign_keys."""
    conn = sqlite3.connect(
        str(db_path),
        timeout=5.0,
        isolation_level=None,
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn


@contextmanager
def open_db(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Context manager that opens and closes a configured SQLite connection."""
    conn = get_connection(db_path)
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def immediate_tx(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Explicit BEGIN IMMEDIATE transaction with guaranteed COMMIT or ROLLBACK."""
    conn.execute("BEGIN IMMEDIATE;")
    try:
        yield conn
        conn.execute("COMMIT;")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise


def init_db(db_path: Path) -> None:
    """Initialize parent directories, SQLite schema, and idempotent multi-photo migration."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with open_db(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        item_cols = {
            str(r["name"])
            for r in conn.execute("PRAGMA table_info(items);").fetchall()
        }
        if "foto_id" not in item_cols:
            conn.execute("ALTER TABLE items ADD COLUMN foto_id INTEGER REFERENCES puesto_fotos(id);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_items_foto ON items(foto_id);")

        with immediate_tx(conn):
            conn.execute(
                """
                INSERT INTO puesto_fotos (puesto_id, imagen_path, imagen_width, imagen_height, orden, created_at)
                SELECT p.id, p.imagen_path, p.imagen_width, p.imagen_height, 0, p.created_at
                FROM puestos p
                WHERE NOT EXISTS (
                    SELECT 1 FROM puesto_fotos pf WHERE pf.puesto_id = p.id
                );
                """
            )
            conn.execute(
                """
                UPDATE items
                SET foto_id = (
                    SELECT pf.id
                    FROM puesto_fotos pf
                    WHERE pf.puesto_id = items.puesto_id
                    ORDER BY pf.orden ASC, pf.id ASC
                    LIMIT 1
                )
                WHERE foto_id IS NULL;
                """
            )


def check_db_health(db_path: Path) -> dict[str, Any]:
    """Run SELECT 1 and verify journal mode."""
    with open_db(db_path) as conn:
        conn.execute("SELECT 1;").fetchone()
        mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
    return {"ok": True, "journal_mode": str(mode).lower()}


def _release_expired_in_tx(conn: sqlite3.Connection, now_ts: int) -> None:
    """Release expired item holds and mark expired pending cobros within an active tx."""
    conn.execute(
        """
        UPDATE items
        SET estado = 'disponible',
            apartado_hasta = NULL,
            apartado_cobro_id = NULL
        WHERE estado = 'apartado'
          AND apartado_hasta IS NOT NULL
          AND apartado_hasta <= ?;
        """,
        (now_ts,),
    )
    conn.execute(
        """
        UPDATE cobros
        SET estado = 'expirado'
        WHERE estado = 'pendiente'
          AND expira_en <= ?;
        """,
        (now_ts,),
    )


def release_expired_if_needed(db_path: Path, now_ts: int | None = None) -> None:
    """Check without write lock if expired holds/cobros exist, then release them."""
    now = int(now_ts if now_ts is not None else time.time())
    with open_db(db_path) as conn:
        has_expired_items = conn.execute(
            """
            SELECT 1 FROM items
            WHERE estado = 'apartado'
              AND apartado_hasta IS NOT NULL
              AND apartado_hasta <= ?
            LIMIT 1;
            """,
            (now,),
        ).fetchone()
        has_expired_cobros = conn.execute(
            """
            SELECT 1 FROM cobros
            WHERE estado = 'pendiente'
              AND expira_en <= ?
            LIMIT 1;
            """,
            (now,),
        ).fetchone()
        if not has_expired_items and not has_expired_cobros:
            return
        with immediate_tx(conn):
            _release_expired_in_tx(conn, now)


def _format_foto_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "puesto_id": row["puesto_id"],
        "imagen_url": f"/uploads/{row['imagen_path']}",
        "imagen_width": int(row["imagen_width"]),
        "imagen_height": int(row["imagen_height"]),
        "orden": int(row["orden"]),
    }


def _get_puesto_fotos(conn: sqlite3.Connection, puesto_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM puesto_fotos WHERE puesto_id = ? ORDER BY orden ASC, id ASC;",
        (puesto_id,),
    ).fetchall()
    return [_format_foto_row(r) for r in rows]


def _format_item_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "puesto_id": row["puesto_id"],
        "foto_id": int(row["foto_id"]) if row["foto_id"] is not None else None,
        "nombre": row["nombre"],
        "precio_centavos": int(row["precio_centavos"]),
        "stock": int(row["stock"]),
        "polygon": json.loads(row["polygon_json"]),
        "estado": row["estado"],
        "apartado_hasta": row["apartado_hasta"],
    }


AUTO_RESET_EXAMPLE_GRACE_SECONDS = 30
STALE_EXAMPLE_HOLD_SECONDS = 90


def reset_example_puestos(
    db_path: Path,
    *,
    puesto_id: str | None = None,
    only_if_all_sold: bool = False,
    now_ts: int | None = None,
) -> dict[str, Any]:
    """
    Restore preloaded example puestos back to 'disponible' in place without deleting
    cobros or pagos_webhook audit/idempotency records.
    """
    now = int(now_ts if now_ts is not None else time.time())
    reset_puestos = 0
    restored_items = 0

    with open_db(db_path) as conn:
        with immediate_tx(conn):
            _release_expired_in_tx(conn, now)

            if puesto_id is not None:
                row = conn.execute(
                    "SELECT id FROM puestos WHERE id = ? AND es_ejemplo = 1;",
                    (puesto_id,),
                ).fetchone()
                if row is None:
                    raise PuestoNotFoundError("Puesto de ejemplo no encontrado")
                target_ids = [row["id"]]
            else:
                rows = conn.execute(
                    "SELECT id FROM puestos WHERE es_ejemplo = 1 AND publicado = 1 ORDER BY created_at ASC;"
                ).fetchall()
                target_ids = [r["id"] for r in rows]

            for pid in target_ids:
                if only_if_all_sold:
                    counts = conn.execute(
                        """
                        SELECT
                            COUNT(*) AS total,
                            SUM(CASE WHEN estado = 'vendido' THEN 1 ELSE 0 END) AS vendidos
                        FROM items
                        WHERE puesto_id = ?;
                        """,
                        (pid,),
                    ).fetchone()
                    total = int(counts["total"] or 0)
                    vendidos = int(counts["vendidos"] or 0)
                    if total == 0 or vendidos != total:
                        continue

                    last_paid_row = conn.execute(
                        """
                        SELECT COALESCE(MAX(pw.created_at), 0) AS last_paid
                        FROM pagos_webhook pw
                        JOIN cobros c ON c.id = pw.cobro_id
                        WHERE c.puesto_id = ? AND pw.resultado = 'aplicado';
                        """,
                        (pid,),
                    ).fetchone()
                    last_paid = int(last_paid_row["last_paid"] or 0)
                    if last_paid > 0 and (now - last_paid) < AUTO_RESET_EXAMPLE_GRACE_SECONDS:
                        continue

                    cur = conn.execute(
                        """
                        UPDATE items
                        SET estado = 'disponible',
                            apartado_hasta = NULL,
                            apartado_cobro_id = NULL
                        WHERE puesto_id = ? AND estado = 'vendido';
                        """,
                        (pid,),
                    )
                    if cur.rowcount > 0:
                        reset_puestos += 1
                        restored_items += cur.rowcount
                else:
                    changed_for_puesto = 0
                    cur = conn.execute(
                        """
                        UPDATE items
                        SET estado = 'disponible',
                            apartado_hasta = NULL,
                            apartado_cobro_id = NULL
                        WHERE puesto_id = ? AND estado = 'vendido';
                        """,
                        (pid,),
                    )
                    changed_for_puesto += cur.rowcount

                    stale_cobros = conn.execute(
                        """
                        SELECT id FROM cobros
                        WHERE puesto_id = ? AND estado = 'pendiente' AND created_at <= ?;
                        """,
                        (pid, now - STALE_EXAMPLE_HOLD_SECONDS),
                    ).fetchall()
                    for sc in stale_cobros:
                        sc_id = int(sc["id"])
                        conn.execute(
                            "UPDATE cobros SET estado = 'expirado' WHERE id = ? AND estado = 'pendiente';",
                            (sc_id,),
                        )
                        cur_hold = conn.execute(
                            """
                            UPDATE items
                            SET estado = 'disponible',
                                apartado_hasta = NULL,
                                apartado_cobro_id = NULL
                            WHERE apartado_cobro_id = ? AND estado = 'apartado';
                            """,
                            (sc_id,),
                        )
                        changed_for_puesto += cur_hold.rowcount

                    if changed_for_puesto > 0:
                        reset_puestos += 1
                        restored_items += changed_for_puesto

    return {
        "reset_puestos": reset_puestos,
        "restored_items": restored_items,
    }


def list_example_puestos(db_path: Path) -> list[dict[str, Any]]:
    """Return published example puestos for the home screen without edit_token."""
    reset_example_puestos(db_path, only_if_all_sold=True)
    with open_db(db_path) as conn:
        rows = conn.execute(
            """
            SELECT
                p.id,
                p.nombre,
                p.imagen_path,
                p.imagen_width,
                p.imagen_height,
                p.created_at,
                COUNT(i.id) AS total_items,
                SUM(CASE WHEN i.estado = 'disponible' THEN 1 ELSE 0 END) AS disponibles,
                SUM(CASE WHEN i.estado = 'vendido' THEN 1 ELSE 0 END) AS vendidos
            FROM puestos p
            LEFT JOIN items i ON i.puesto_id = p.id
            WHERE p.es_ejemplo = 1 AND p.publicado = 1
            GROUP BY p.id
            ORDER BY p.created_at ASC;
            """
        ).fetchall()
    return [
        {
            "id": r["id"],
            "nombre": r["nombre"],
            "imagen_url": f"/uploads/{r['imagen_path']}",
            "imagen_width": int(r["imagen_width"]),
            "imagen_height": int(r["imagen_height"]),
            "total_items": int(r["total_items"] or 0),
            "disponibles": int(r["disponibles"] or 0),
            "vendidos": int(r["vendidos"] or 0),
        }
        for r in rows
    ]


def create_puesto(
    db_path: Path,
    *,
    puesto_id: str,
    nombre: str,
    imagen_path: str,
    imagen_width: int,
    imagen_height: int,
    edit_token: str,
    initial_polygons: list[list[list[float]]],
    publicado: bool = False,
    es_ejemplo: bool = False,
) -> dict[str, Any]:
    """Insert a new puesto and any initial detected polygons."""
    now = int(time.time())
    created_items: list[dict[str, Any]] = []
    with open_db(db_path) as conn:
        with immediate_tx(conn):
            conn.execute(
                """
                INSERT INTO puestos (
                    id, nombre, imagen_path, imagen_width, imagen_height,
                    edit_token, publicado, es_ejemplo, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    puesto_id,
                    nombre,
                    imagen_path,
                    imagen_width,
                    imagen_height,
                    edit_token,
                    1 if publicado else 0,
                    1 if es_ejemplo else 0,
                    now,
                ),
            )
            cur_foto = conn.execute(
                """
                INSERT INTO puesto_fotos (
                    puesto_id, imagen_path, imagen_width, imagen_height, orden, created_at
                ) VALUES (?, ?, ?, ?, 0, ?);
                """,
                (puesto_id, imagen_path, imagen_width, imagen_height, now),
            )
            foto_id = int(cur_foto.lastrowid)
            foto_row = conn.execute("SELECT * FROM puesto_fotos WHERE id = ?;", (foto_id,)).fetchone()

            for idx, poly in enumerate(initial_polygons, start=1):
                cur = conn.execute(
                    """
                    INSERT INTO items (puesto_id, foto_id, nombre, precio_centavos, stock, polygon_json, estado)
                    VALUES (?, ?, ?, ?, 1, ?, 'disponible');
                    """,
                    (puesto_id, foto_id, f"Articulo {idx}", 10000, json.dumps(poly)),
                )
                row = conn.execute("SELECT * FROM items WHERE id = ?;", (cur.lastrowid,)).fetchone()
                created_items.append(_format_item_row(row))

    return {
        "id": puesto_id,
        "nombre": nombre,
        "imagen_url": f"/uploads/{imagen_path}",
        "imagen_width": imagen_width,
        "imagen_height": imagen_height,
        "publicado": publicado,
        "edit_token": edit_token,
        "fotos": [_format_foto_row(foto_row)],
        "items": created_items,
    }


def _verify_puesto_token(conn: sqlite3.Connection, puesto_id: str, edit_token: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM puestos WHERE id = ?;", (puesto_id,)).fetchone()
    if row is None:
        raise PuestoNotFoundError("Puesto no encontrado")
    if not edit_token or row["edit_token"] != edit_token:
        raise ForbiddenEditError("edit_token inválido")
    return row


def update_puesto(
    db_path: Path,
    *,
    puesto_id: str,
    edit_token: str,
    nombre: str | None = None,
    publicado: bool | None = None,
) -> dict[str, Any]:
    """Update puesto name and/or published state after validating edit_token."""
    with open_db(db_path) as conn:
        with immediate_tx(conn):
            row = _verify_puesto_token(conn, puesto_id, edit_token)
            new_nombre = nombre.strip() if nombre is not None else row["nombre"]
            if not new_nombre:
                new_nombre = row["nombre"]
            new_pub = (1 if publicado else 0) if publicado is not None else int(row["publicado"])
            conn.execute(
                "UPDATE puestos SET nombre = ?, publicado = ? WHERE id = ?;",
                (new_nombre, new_pub, puesto_id),
            )
    return get_puesto_public(db_path, puesto_id)


def verify_puesto_edit_access(
    db_path: Path,
    *,
    puesto_id: str,
    edit_token: str,
    check_foto_limit: bool = False,
) -> None:
    """Validate puesto existence, edit_token, and optionally remaining photo capacity."""
    with open_db(db_path) as conn:
        _verify_puesto_token(conn, puesto_id, edit_token)
        if check_foto_limit:
            count = int(
                conn.execute(
                    "SELECT COUNT(*) FROM puesto_fotos WHERE puesto_id = ?;",
                    (puesto_id,),
                ).fetchone()[0]
            )
            if count >= MAX_FOTOS_PER_PUESTO:
                raise PhotoLimitError(f"Máximo {MAX_FOTOS_PER_PUESTO} fotos por puesto")


def add_foto_to_puesto(
    db_path: Path,
    *,
    puesto_id: str,
    edit_token: str,
    imagen_path: str,
    imagen_width: int,
    imagen_height: int,
    initial_polygons: list[list[list[float]]],
) -> dict[str, Any]:
    """Attach an additional photo and its segmented items to an existing puesto."""
    now = int(time.time())
    created_items: list[dict[str, Any]] = []
    with open_db(db_path) as conn:
        with immediate_tx(conn):
            _verify_puesto_token(conn, puesto_id, edit_token)
            count = int(
                conn.execute(
                    "SELECT COUNT(*) FROM puesto_fotos WHERE puesto_id = ?;",
                    (puesto_id,),
                ).fetchone()[0]
            )
            if count >= MAX_FOTOS_PER_PUESTO:
                raise PhotoLimitError(f"Máximo {MAX_FOTOS_PER_PUESTO} fotos por puesto")

            cur_foto = conn.execute(
                """
                INSERT INTO puesto_fotos (
                    puesto_id, imagen_path, imagen_width, imagen_height, orden, created_at
                ) VALUES (?, ?, ?, ?, ?, ?);
                """,
                (puesto_id, imagen_path, imagen_width, imagen_height, count, now),
            )
            foto_id = int(cur_foto.lastrowid)
            foto_row = conn.execute("SELECT * FROM puesto_fotos WHERE id = ?;", (foto_id,)).fetchone()

            base_idx = int(
                conn.execute(
                    "SELECT COUNT(*) FROM items WHERE puesto_id = ?;",
                    (puesto_id,),
                ).fetchone()[0]
            )
            for idx, poly in enumerate(initial_polygons, start=1):
                cur = conn.execute(
                    """
                    INSERT INTO items (puesto_id, foto_id, nombre, precio_centavos, stock, polygon_json, estado)
                    VALUES (?, ?, ?, ?, 1, ?, 'disponible');
                    """,
                    (puesto_id, foto_id, f"Articulo {base_idx + idx}", 10000, json.dumps(poly)),
                )
                row = conn.execute("SELECT * FROM items WHERE id = ?;", (cur.lastrowid,)).fetchone()
                created_items.append(_format_item_row(row))

    return {
        "foto": _format_foto_row(foto_row),
        "items": created_items,
        "total_fotos": count + 1,
    }


def add_item_to_puesto(
    db_path: Path,
    *,
    puesto_id: str,
    edit_token: str,
    nombre: str,
    precio_centavos: int,
    polygon: list[list[float]],
    foto_id: int | None = None,
) -> dict[str, Any]:
    """Add a manual item (4-vertex or arbitrary normalized polygon) to a puesto."""
    with open_db(db_path) as conn:
        with immediate_tx(conn):
            _verify_puesto_token(conn, puesto_id, edit_token)
            if foto_id is not None:
                foto_row = conn.execute(
                    "SELECT id FROM puesto_fotos WHERE id = ? AND puesto_id = ?;",
                    (foto_id, puesto_id),
                ).fetchone()
                if foto_row is None:
                    raise PuestoNotFoundError("Foto no encontrada en este puesto")
                resolved_foto_id = int(foto_row["id"])
            else:
                first_foto = conn.execute(
                    "SELECT id FROM puesto_fotos WHERE puesto_id = ? ORDER BY orden ASC, id ASC LIMIT 1;",
                    (puesto_id,),
                ).fetchone()
                resolved_foto_id = int(first_foto["id"]) if first_foto is not None else None

            cur = conn.execute(
                """
                INSERT INTO items (puesto_id, foto_id, nombre, precio_centavos, stock, polygon_json, estado)
                VALUES (?, ?, ?, ?, 1, ?, 'disponible');
                """,
                (puesto_id, resolved_foto_id, nombre, precio_centavos, json.dumps(polygon)),
            )
            row = conn.execute("SELECT * FROM items WHERE id = ?;", (cur.lastrowid,)).fetchone()
    return _format_item_row(row)


def update_or_delete_item(
    db_path: Path,
    *,
    item_id: int,
    edit_token: str,
    nombre: str | None = None,
    precio_centavos: int | None = None,
    eliminar: bool = False,
) -> dict[str, Any]:
    """Update item metadata or delete it when not sold/actively reserved."""
    now = int(time.time())
    with open_db(db_path) as conn:
        with immediate_tx(conn):
            _release_expired_in_tx(conn, now)
            row = conn.execute(
                """
                SELECT i.*, p.edit_token
                FROM items i
                JOIN puestos p ON p.id = i.puesto_id
                WHERE i.id = ?;
                """,
                (item_id,),
            ).fetchone()
            if row is None:
                raise ItemNotFoundError("Artículo no encontrado")
            if not edit_token or row["edit_token"] != edit_token:
                raise ForbiddenEditError("edit_token inválido")

            if eliminar:
                if row["estado"] == "vendido":
                    raise ItemUnavailableError("No se puede eliminar un artículo vendido")
                if row["estado"] == "apartado":
                    raise ItemUnavailableError("No se puede eliminar un artículo con cobro activo")
                has_cobro_ref = conn.execute(
                    "SELECT 1 FROM cobro_items WHERE item_id = ? LIMIT 1;",
                    (item_id,),
                ).fetchone()
                if has_cobro_ref:
                    raise ItemUnavailableError("El artículo ya tiene historial de cobros")
                conn.execute("DELETE FROM items WHERE id = ?;", (item_id,))
                return {"deleted": True, "id": item_id}

            new_nombre = nombre.strip() if nombre is not None else row["nombre"]
            if not new_nombre:
                new_nombre = row["nombre"]
            new_precio = int(precio_centavos) if precio_centavos is not None else int(row["precio_centavos"])
            conn.execute(
                "UPDATE items SET nombre = ?, precio_centavos = ? WHERE id = ?;",
                (new_nombre, new_precio, item_id),
            )
            updated = conn.execute("SELECT * FROM items WHERE id = ?;", (item_id,)).fetchone()
    return _format_item_row(updated)


def get_puesto_public(db_path: Path, puesto_id: str) -> dict[str, Any]:
    """Fetch public puesto view without exposing edit_token, releasing expired holds."""
    now = int(time.time())
    release_expired_if_needed(db_path, now)
    with open_db(db_path) as conn:
        puesto = conn.execute(
            """
            SELECT id, nombre, imagen_path, imagen_width, imagen_height, publicado, es_ejemplo, created_at
            FROM puestos
            WHERE id = ?;
            """,
            (puesto_id,),
        ).fetchone()
        if puesto is None:
            raise PuestoNotFoundError("Puesto no encontrado")
        fotos = _get_puesto_fotos(conn, puesto_id)
        items = conn.execute(
            "SELECT * FROM items WHERE puesto_id = ? ORDER BY id ASC;",
            (puesto_id,),
        ).fetchall()

    if bool(puesto["es_ejemplo"]) and items and all(r["estado"] == "vendido" for r in items):
        reset_res = reset_example_puestos(
            db_path,
            puesto_id=puesto_id,
            only_if_all_sold=True,
            now_ts=now,
        )
        if reset_res["restored_items"] > 0:
            with open_db(db_path) as conn:
                items = conn.execute(
                    "SELECT * FROM items WHERE puesto_id = ? ORDER BY id ASC;",
                    (puesto_id,),
                ).fetchall()

    return {
        "id": puesto["id"],
        "nombre": puesto["nombre"],
        "imagen_url": f"/uploads/{puesto['imagen_path']}",
        "imagen_width": int(puesto["imagen_width"]),
        "imagen_height": int(puesto["imagen_height"]),
        "publicado": bool(puesto["publicado"]),
        "es_ejemplo": bool(puesto["es_ejemplo"]),
        "server_now": now,
        "fotos": fotos,
        "items": [_format_item_row(r) for r in items],
    }


def tx1_reserve_and_create_cobro(
    db_path: Path,
    *,
    puesto_id: str,
    item_ids: list[int],
    metodo: str,
    demo_mode: bool,
    expiration_seconds: int,
) -> dict[str, Any]:
    """
    tx1 (BEGIN IMMEDIATE):
    1. Release expired holds.
    2. Validate items belong to puesto and reserve each atomically.
    3. Insert cobro in estado='creando' + cobro_items and COMMIT.
    """
    if not item_ids:
        raise ItemUnavailableError("Selecciona al menos un artículo")
    unique_ids = list(dict.fromkeys(item_ids))
    if len(unique_ids) != len(item_ids):
        raise ItemUnavailableError("Lista de artículos duplicada")

    now = int(time.time())
    expira_en = now + max(360, int(expiration_seconds))

    with open_db(db_path) as conn:
        with immediate_tx(conn):
            _release_expired_in_tx(conn, now)

            puesto = conn.execute(
                "SELECT id, nombre FROM puestos WHERE id = ?;",
                (puesto_id,),
            ).fetchone()
            if puesto is None:
                raise PuestoNotFoundError("Puesto no encontrado")

            placeholders = ",".join("?" for _ in unique_ids)
            rows = conn.execute(
                f"SELECT * FROM items WHERE puesto_id = ? AND id IN ({placeholders}) ORDER BY id ASC;",
                (puesto_id, *unique_ids),
            ).fetchall()
            if len(rows) != len(unique_ids):
                raise ItemUnavailableError("Uno o más artículos no pertenecen a este puesto")

            monto_visual = sum(int(r["precio_centavos"]) for r in rows)
            if not (1 <= monto_visual <= 800_000):
                raise InvalidAmountError("El total visual debe estar entre $0.01 y $8,000.00 MXN")

            monto_cobrado = 1 if demo_mode else monto_visual
            if not (1 <= monto_cobrado <= 800_000):
                raise InvalidAmountError("El monto a cobrar está fuera del límite CoDi")

            for item_id in unique_ids:
                cur = conn.execute(
                    """
                    UPDATE items
                    SET estado = 'apartado',
                        apartado_hasta = ?
                    WHERE id = ?
                      AND puesto_id = ?
                      AND estado = 'disponible';
                    """,
                    (expira_en, item_id, puesto_id),
                )
                if cur.rowcount != 1:
                    raise ItemUnavailableError(
                        "Uno o más artículos ya fueron apartados o vendidos"
                    )

            cur_cobro = conn.execute(
                """
                INSERT INTO cobros (
                    puesto_id, num_ref, monto_visual_centavos, monto_cobrado_centavos,
                    metodo, estado, expira_en, created_at
                ) VALUES (?, '0', ?, ?, ?, 'creando', ?, ?);
                """,
                (puesto_id, monto_visual, monto_cobrado, metodo, expira_en, now),
            )
            cobro_id = int(cur_cobro.lastrowid)
            num_ref = str(cobro_id)
            if len(num_ref) > 7:
                raise InvalidAmountError("numRef excede 7 dígitos")

            conn.execute("UPDATE cobros SET num_ref = ? WHERE id = ?;", (num_ref, cobro_id))
            conn.execute(
                f"UPDATE items SET apartado_cobro_id = ? WHERE id IN ({placeholders});",
                (cobro_id, *unique_ids),
            )
            for r in rows:
                conn.execute(
                    "INSERT INTO cobro_items (cobro_id, item_id, precio_centavos) VALUES (?, ?, ?);",
                    (cobro_id, int(r["id"]), int(r["precio_centavos"])),
                )

    return {
        "cobro_id": cobro_id,
        "puesto_id": puesto_id,
        "puesto_nombre": puesto["nombre"],
        "num_ref": num_ref,
        "monto_visual_centavos": monto_visual,
        "monto_cobrado_centavos": monto_cobrado,
        "metodo": metodo,
        "estado": "creando",
        "expira_en": expira_en,
        "created_at": now,
        "items": [
            {
                "id": int(r["id"]),
                "nombre": r["nombre"],
                "precio_centavos": int(r["precio_centavos"]),
            }
            for r in rows
        ],
    }


def tx2_confirm_cobro(
    db_path: Path,
    *,
    cobro_id: int,
    pey_id: str,
    qr_string: str | None = None,
) -> dict[str, Any]:
    """tx2 success path: persist pey_id/qr_string and transition creando -> pendiente."""
    with open_db(db_path) as conn:
        with immediate_tx(conn):
            conn.execute(
                """
                UPDATE cobros
                SET pey_id = ?,
                    qr_string = COALESCE(?, qr_string),
                    estado = CASE WHEN estado = 'creando' THEN 'pendiente' ELSE estado END
                WHERE id = ?;
                """,
                (pey_id, qr_string, cobro_id),
            )
    return get_cobro_status(db_path, cobro_id)


def tx2_fail_and_release_cobro(db_path: Path, *, cobro_id: int) -> None:
    """tx2 failure path: mark cobro fallido and release its reserved items."""
    with open_db(db_path) as conn:
        with immediate_tx(conn):
            conn.execute(
                """
                UPDATE cobros
                SET estado = 'fallido'
                WHERE id = ? AND estado = 'creando';
                """,
                (cobro_id,),
            )
            conn.execute(
                """
                UPDATE items
                SET estado = 'disponible',
                    apartado_hasta = NULL,
                    apartado_cobro_id = NULL
                WHERE apartado_cobro_id = ?
                  AND estado = 'apartado';
                """,
                (cobro_id,),
            )


def get_cobro_status(db_path: Path, cobro_id: int) -> dict[str, Any] | None:
    """Return cobro state and its items after releasing expired holds if needed."""
    now = int(time.time())
    release_expired_if_needed(db_path, now)
    with open_db(db_path) as conn:
        cobro = conn.execute("SELECT * FROM cobros WHERE id = ?;", (cobro_id,)).fetchone()
        if cobro is None:
            return None
        items = conn.execute(
            """
            SELECT i.id, i.nombre, ci.precio_centavos, i.estado
            FROM cobro_items ci
            JOIN items i ON i.id = ci.item_id
            WHERE ci.cobro_id = ?
            ORDER BY i.id ASC;
            """,
            (cobro_id,),
        ).fetchall()
    return {
        "id": int(cobro["id"]),
        "puesto_id": cobro["puesto_id"],
        "num_ref": cobro["num_ref"],
        "pey_id": cobro["pey_id"],
        "qr_string": cobro["qr_string"],
        "monto_visual_centavos": int(cobro["monto_visual_centavos"]),
        "monto_cobrado_centavos": int(cobro["monto_cobrado_centavos"]),
        "metodo": cobro["metodo"],
        "estado": cobro["estado"],
        "expira_en": int(cobro["expira_en"]),
        "last_reconcile_at": int(cobro["last_reconcile_at"]),
        "created_at": int(cobro["created_at"]),
        "server_now": now,
        "items": [
            {
                "id": int(r["id"]),
                "nombre": r["nombre"],
                "precio_centavos": int(r["precio_centavos"]),
                "estado": r["estado"],
            }
            for r in items
        ],
    }


def get_cobros_pending_qr_reconcile(
    db_path: Path,
    *,
    puesto_id: str | None = None,
    cobro_id: int | None = None,
    now_ts: int | None = None,
) -> list[dict[str, Any]]:
    """Return pending QR cobros eligible for active reconciliation without expiring them first."""
    now = int(now_ts if now_ts is not None else time.time())
    clauses = [
        "estado = 'pendiente'",
        "metodo = 'qr'",
        "pey_id IS NOT NULL",
        "pey_id != ''",
        "((? - created_at >= 5 AND ? - last_reconcile_at >= 8) OR ? >= expira_en)",
    ]
    params: list[Any] = [now, now, now]
    if puesto_id is not None:
        clauses.append("puesto_id = ?")
        params.append(puesto_id)
    if cobro_id is not None:
        clauses.append("id = ?")
        params.append(cobro_id)

    sql = (
        "SELECT id, puesto_id, num_ref, pey_id FROM cobros WHERE "
        + " AND ".join(clauses)
        + " ORDER BY id ASC LIMIT 5;"
    )
    with open_db(db_path) as conn:
        rows = conn.execute(sql, tuple(params)).fetchall()
    return [
        {
            "id": int(r["id"]),
            "puesto_id": r["puesto_id"],
            "num_ref": r["num_ref"],
            "pey_id": r["pey_id"],
        }
        for r in rows
    ]


def mark_reconcile_attempt(db_path: Path, cobro_id: int, now_ts: int) -> None:
    """Update last_reconcile_at timestamp to throttle active Pey queries."""
    with open_db(db_path) as conn:
        with immediate_tx(conn):
            conn.execute(
                "UPDATE cobros SET last_reconcile_at = ? WHERE id = ?;",
                (now_ts, cobro_id),
            )


def apply_verified_payment(
    db_path: Path,
    *,
    transaction_id: str,
    webhook_id: str | None,
    amount_centavos: int,
    date_paid: int | None,
    cobro_id_hint: str | int | None = None,
    pey_id_hint: str | None = None,
    num_ref_hint: str | None = None,
) -> dict[str, Any]:
    """
    Idempotently apply a verified payment (from webhook or active QR reconciliation).
    Handles valid payment, duplicate QR payment, invalid amount, and late conflict.
    """
    now = int(time.time())
    with open_db(db_path) as conn:
        with immediate_tx(conn):
            if webhook_id:
                existing = conn.execute(
                    """
                    SELECT id, resultado, cobro_id
                    FROM pagos_webhook
                    WHERE transaction_id = ? OR webhook_id = ?
                    LIMIT 1;
                    """,
                    (transaction_id, webhook_id),
                ).fetchone()
            else:
                existing = conn.execute(
                    """
                    SELECT id, resultado, cobro_id
                    FROM pagos_webhook
                    WHERE transaction_id = ?
                    LIMIT 1;
                    """,
                    (transaction_id,),
                ).fetchone()

            if existing is not None:
                return {
                    "idempotent": True,
                    "resultado": existing["resultado"],
                    "cobro_id": existing["cobro_id"],
                }

            cobro: sqlite3.Row | None = None
            if cobro_id_hint is not None and str(cobro_id_hint).strip().isdigit():
                cobro = conn.execute(
                    "SELECT * FROM cobros WHERE id = ?;",
                    (int(str(cobro_id_hint).strip()),),
                ).fetchone()

            if cobro is None and pey_id_hint:
                cobro = conn.execute(
                    "SELECT * FROM cobros WHERE pey_id = ? ORDER BY id DESC LIMIT 1;",
                    (str(pey_id_hint),),
                ).fetchone()

            if cobro is None and num_ref_hint:
                cobro = conn.execute(
                    "SELECT * FROM cobros WHERE num_ref = ? ORDER BY id DESC LIMIT 1;",
                    (str(num_ref_hint),),
                ).fetchone()

            if cobro is None:
                return {"idempotent": False, "unmatched": True, "cobro_id": None}

            cobro_id = int(cobro["id"])

            if int(amount_centavos) != int(cobro["monto_cobrado_centavos"]):
                conn.execute(
                    """
                    INSERT INTO pagos_webhook (
                        transaction_id, webhook_id, cobro_id, amount_centavos, date_paid, resultado, created_at
                    ) VALUES (?, ?, ?, ?, ?, 'monto_invalido', ?);
                    """,
                    (transaction_id, webhook_id, cobro_id, int(amount_centavos), date_paid, now),
                )
                return {
                    "idempotent": False,
                    "resultado": "monto_invalido",
                    "cobro_id": cobro_id,
                }

            if cobro["estado"] == "pagado":
                conn.execute(
                    """
                    INSERT INTO pagos_webhook (
                        transaction_id, webhook_id, cobro_id, amount_centavos, date_paid, resultado, created_at
                    ) VALUES (?, ?, ?, ?, ?, 'duplicado_qr', ?);
                    """,
                    (transaction_id, webhook_id, cobro_id, int(amount_centavos), date_paid, now),
                )
                return {
                    "idempotent": False,
                    "resultado": "duplicado_qr",
                    "cobro_id": cobro_id,
                }

            item_rows = conn.execute(
                """
                SELECT i.id, i.estado, i.apartado_cobro_id
                FROM cobro_items ci
                JOIN items i ON i.id = ci.item_id
                WHERE ci.cobro_id = ?;
                """,
                (cobro_id,),
            ).fetchall()

            has_conflict = cobro["estado"] in ("expirado", "fallido", "conflicto") or not item_rows
            if not has_conflict:
                for it in item_rows:
                    if it["estado"] == "vendido":
                        has_conflict = True
                        break
                    if it["estado"] == "apartado" and it["apartado_cobro_id"] != cobro_id:
                        has_conflict = True
                        break

            if has_conflict:
                conn.execute(
                    "UPDATE cobros SET estado = 'conflicto' WHERE id = ? AND estado != 'pagado';",
                    (cobro_id,),
                )
                conn.execute(
                    """
                    UPDATE items
                    SET estado = 'disponible',
                        apartado_hasta = NULL,
                        apartado_cobro_id = NULL
                    WHERE apartado_cobro_id = ? AND estado = 'apartado';
                    """,
                    (cobro_id,),
                )
                conn.execute(
                    """
                    INSERT INTO pagos_webhook (
                        transaction_id, webhook_id, cobro_id, amount_centavos, date_paid, resultado, created_at
                    ) VALUES (?, ?, ?, ?, ?, 'tardio_conflicto', ?);
                    """,
                    (transaction_id, webhook_id, cobro_id, int(amount_centavos), date_paid, now),
                )
                return {
                    "idempotent": False,
                    "resultado": "tardio_conflicto",
                    "cobro_id": cobro_id,
                }

            item_ids = [int(it["id"]) for it in item_rows]
            placeholders = ",".join("?" for _ in item_ids)
            conn.execute(
                f"""
                UPDATE items
                SET estado = 'vendido',
                    apartado_hasta = NULL,
                    apartado_cobro_id = NULL
                WHERE id IN ({placeholders});
                """,
                tuple(item_ids),
            )
            conn.execute("UPDATE cobros SET estado = 'pagado' WHERE id = ?;", (cobro_id,))
            conn.execute(
                """
                INSERT INTO pagos_webhook (
                    transaction_id, webhook_id, cobro_id, amount_centavos, date_paid, resultado, created_at
                ) VALUES (?, ?, ?, ?, ?, 'aplicado', ?);
                """,
                (transaction_id, webhook_id, cobro_id, int(amount_centavos), date_paid, now),
            )
            return {
                "idempotent": False,
                "resultado": "aplicado",
                "cobro_id": cobro_id,
            }


def get_puesto_ventas(db_path: Path, *, puesto_id: str, edit_token: str) -> dict[str, Any]:
    """Return seller dashboard data (live items, confirmed sales, conflict alerts)."""
    now = int(time.time())
    release_expired_if_needed(db_path, now)
    with open_db(db_path) as conn:
        puesto = _verify_puesto_token(conn, puesto_id, edit_token)
        fotos = _get_puesto_fotos(conn, puesto_id)
        items = conn.execute(
            "SELECT * FROM items WHERE puesto_id = ? ORDER BY id ASC;",
            (puesto_id,),
        ).fetchall()

        pagos = conn.execute(
            """
            SELECT
                pw.id,
                pw.transaction_id,
                pw.cobro_id,
                pw.amount_centavos,
                pw.date_paid,
                pw.resultado,
                pw.created_at,
                c.num_ref,
                c.metodo,
                c.monto_visual_centavos,
                c.monto_cobrado_centavos
            FROM pagos_webhook pw
            JOIN cobros c ON c.id = pw.cobro_id
            WHERE c.puesto_id = ?
            ORDER BY pw.id DESC;
            """,
            (puesto_id,),
        ).fetchall()

        cobro_items_rows = conn.execute(
            """
            SELECT ci.cobro_id, i.nombre, ci.precio_centavos
            FROM cobro_items ci
            JOIN cobros c ON c.id = ci.cobro_id
            JOIN items i ON i.id = ci.item_id
            WHERE c.puesto_id = ?;
            """,
            (puesto_id,),
        ).fetchall()

    items_by_cobro: dict[int, list[dict[str, Any]]] = {}
    for ci in cobro_items_rows:
        cid = int(ci["cobro_id"])
        items_by_cobro.setdefault(cid, []).append(
            {"nombre": ci["nombre"], "precio_centavos": int(ci["precio_centavos"])}
        )

    ventas: list[dict[str, Any]] = []
    alertas: list[dict[str, Any]] = []
    for p in pagos:
        entry = {
            "id": int(p["id"]),
            "transaction_id": p["transaction_id"],
            "cobro_id": int(p["cobro_id"]),
            "num_ref": p["num_ref"],
            "metodo": p["metodo"],
            "amount_centavos": int(p["amount_centavos"]),
            "monto_visual_centavos": int(p["monto_visual_centavos"]),
            "monto_cobrado_centavos": int(p["monto_cobrado_centavos"]),
            "date_paid": p["date_paid"],
            "resultado": p["resultado"],
            "created_at": int(p["created_at"]),
            "items": items_by_cobro.get(int(p["cobro_id"]), []),
        }
        if p["resultado"] == "aplicado":
            ventas.append(entry)
        else:
            alertas.append(entry)

    formatted_items = [_format_item_row(r) for r in items]
    return {
        "puesto": {
            "id": puesto["id"],
            "nombre": puesto["nombre"],
            "imagen_url": f"/uploads/{puesto['imagen_path']}",
            "imagen_width": int(puesto["imagen_width"]),
            "imagen_height": int(puesto["imagen_height"]),
            "publicado": bool(puesto["publicado"]),
            "fotos": fotos,
        },
        "server_now": now,
        "resumen": {
            "total_items": len(formatted_items),
            "disponibles": sum(1 for i in formatted_items if i["estado"] == "disponible"),
            "apartados": sum(1 for i in formatted_items if i["estado"] == "apartado"),
            "vendidos": sum(1 for i in formatted_items if i["estado"] == "vendido"),
            "ventas_confirmadas": len(ventas),
            "alertas_count": len(alertas),
        },
        "items": formatted_items,
        "ventas": ventas,
        "alertas": alertas,
    }
