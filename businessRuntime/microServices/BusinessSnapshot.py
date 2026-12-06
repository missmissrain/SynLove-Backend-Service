"""业务只读展示。BusinessSnapshot(name,root) 在服务端读取提醒/新闻库，返回有界GUI数据，不返回密钥。"""

import os
import sqlite3
from pathlib import Path


class BusinessSnapshot:
    """数据库读取留在所属业务服务内，GUI不再打开这些数据库文件。"""

    def __init__(self, name, root):
        """name仅支持尚未迁移的reminders，root为后台根；新闻快照已由规范插件提供。"""
        self.name, self.root = name, Path(root)

    def read_rows(self, path, sql):
        """path为固定服务库，sql为内部常量查询；缺库不创建，锁等待最多2秒。"""
        path = Path(path).resolve()
        if not path.is_file():
            return []
        with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2) as conn:
            conn.row_factory = sqlite3.Row
            return [dict(row) for row in conn.execute(sql)]

    def read_snapshot(self):
        """无参数；返回提醒列表/投递元数据，或新闻推送元数据与每日计划。"""
        if self.name == "reminders":
            path = Path(os.environ.get("SYNLOVE_REMINDERS_DB") or self.root / "runtime" / "reminders.db")
            rows = self.read_rows(path, "SELECT id,text,next_at,daily_at FROM reminders "
                                  "WHERE status='pending' ORDER BY next_at LIMIT 20")
            count = self.read_rows(path, "SELECT COUNT(*) AS n FROM reminders WHERE status='pending'")
            events = self.read_rows(path, "SELECT id,fired_at FROM reminders "
                                    "WHERE fired_at IS NOT NULL ORDER BY fired_at DESC LIMIT 4")
            return {"total": count[0]["n"] if count else 0, "rows": rows, "events": events}
        raise ValueError("该服务不提供业务展示快照")
