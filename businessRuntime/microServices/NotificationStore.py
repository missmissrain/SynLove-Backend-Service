"""遗留通知入队兼容。参数path为旧SQLite路径；仅保留待迁生产者写入，读取/确认已归Facts服务。"""

import hashlib
import sqlite3
import time
from pathlib import Path
from contextlib import contextmanager


class NotificationStore:
    """只保留遗留后台入队；重复ID保持原收据，不再承担通知读取或确认。"""

    def __init__(self, path):
        """path为当前个人部署专属通知库，多个服务共用同一文件。"""
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS notifications "
                       "(id TEXT PRIMARY KEY,text TEXT NOT NULL,created REAL NOT NULL,acked REAL)")

    @contextmanager
    def connect(self):
        """无参数；返回独立事务连接，最多等待10秒。"""
        db = sqlite3.connect(str(self.path), timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    def enqueue(self, text, key):
        """text为通知正文，key为业务稳定ID；同ID不同正文拒绝而非覆盖。"""
        if not isinstance(text, str) or not text.strip() or len(text) > 30000:
            raise ValueError("通知必须为1至30000字")
        ident = hashlib.sha256(str(key).encode()).hexdigest()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT text FROM notifications WHERE id=?", (ident,)).fetchone()
            if row and row[0] != text:
                raise ValueError("同一通知ID已有不同正文")
            db.execute("INSERT OR IGNORE INTO notifications VALUES(?,?,?,NULL)",
                       (ident, text, time.time()))
        return ident
