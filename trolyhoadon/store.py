"""Lưu trạng thái: hóa đơn đã xử lý, phiên đăng nhập, điện thoại được phép dùng bot."""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS invoices (
    key TEXT PRIMARY KEY,
    nbmst TEXT, khmshdon INTEGER, khhdon TEXT, shdon INTEGER,
    seller_name TEXT, ngay_lap TEXT, tong_tien INTEGER,
    status TEXT,
    xml_path TEXT, source_path TEXT, origin TEXT,
    notes TEXT, beec_status TEXT, beec_note TEXT,
    created_at TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS chats (chat_id INTEGER PRIMARY KEY, name TEXT, added_at TEXT);
"""


@dataclass
class InvoiceRecord:
    key: str
    nbmst: str
    khmshdon: int
    khhdon: str
    shdon: int
    seller_name: Optional[str]
    ngay_lap: Optional[str]
    tong_tien: Optional[int]
    status: str
    xml_path: Optional[str]
    source_path: Optional[str]
    origin: Optional[str]
    notes: Optional[str]
    beec_status: Optional[str]
    beec_note: Optional[str]
    created_at: str
    updated_at: str


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._db.executescript(SCHEMA)
            self._db.commit()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # ---------------- meta

    def get_meta(self, key: str) -> Optional[str]:
        with self._lock:
            row = self._db.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()
        return row["v"] if row else None

    def set_meta(self, key: str, value: Optional[str]) -> None:
        with self._lock:
            if value is None:
                self._db.execute("DELETE FROM meta WHERE k=?", (key,))
            else:
                self._db.execute("INSERT INTO meta(k, v) VALUES(?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (key, value))
            self._db.commit()

    # ---------------- chats

    def allowed_chats(self) -> set[int]:
        with self._lock:
            return {r["chat_id"] for r in self._db.execute("SELECT chat_id FROM chats")}

    def add_chat(self, chat_id: int, name: str) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO chats(chat_id, name, added_at) VALUES(?, ?, ?)", (chat_id, name, _now())
            )
            self._db.commit()

    def remove_chat(self, chat_id: int) -> None:
        with self._lock:
            self._db.execute("DELETE FROM chats WHERE chat_id=?", (chat_id,))
            self._db.commit()

    # ---------------- invoices

    def get_invoice(self, key: str) -> Optional[InvoiceRecord]:
        with self._lock:
            row = self._db.execute("SELECT * FROM invoices WHERE key=?", (key,)).fetchone()
        return InvoiceRecord(**dict(row)) if row else None

    def upsert_invoice(self, **fields) -> None:
        fields.setdefault("updated_at", _now())
        key = fields["key"]
        existing = self.get_invoice(key)
        with self._lock:
            if existing is None:
                fields.setdefault("created_at", fields["updated_at"])
                cols = ", ".join(fields)
                marks = ", ".join("?" for _ in fields)
                self._db.execute(f"INSERT INTO invoices({cols}) VALUES({marks})", tuple(fields.values()))
            else:
                sets = ", ".join(f"{k}=?" for k in fields if k != "key")
                values = tuple(v for k, v in fields.items() if k != "key")
                self._db.execute(f"UPDATE invoices SET {sets} WHERE key=?", values + (key,))
            self._db.commit()

    def recent_invoices(self, limit: int = 10) -> list[InvoiceRecord]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM invoices ORDER BY updated_at DESC LIMIT ?", (limit,)).fetchall()
        return [InvoiceRecord(**dict(r)) for r in rows]
