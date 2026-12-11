"""功能：验证终端完成通知和主动通知经 Channels 持久入队。
实现：临时 DeviceStore 与可控发布器，不写旧收件箱、不访问真实QQ。注册参数：无。
"""

import json
import tempfile
import time
import unittest
from pathlib import Path

from fleetService.TerminalManager import TerminalManager


class TerminalNotificationPublisherTests(unittest.TestCase):
    """验证终端服务只在 Channels 确认入队后标记事件已消费。"""

    def setUp(self):
        """无参数；创建带独立发布器的临时终端管理器。"""
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.sent = []

        def publish(text, key):
            """text 为通知正文，key 为稳定业务键；记录并返回持久入队回执。"""
            self.sent.append((text, key))
            return {"id": "a" * 64, "state": "queued"}

        self.manager = TerminalManager({
            "runtimeDir": str(self.root / "server"),
            "keyPath": str(self.root / "server.pem"),
            "voiceGatewayURL": "http://127.0.0.1:8812",
        }, notification_publisher=publish)
        self.device = self.manager.store.reserve_device({"id": "device", "name": "测试设备",
                                                         "kind": "windows", "transport": "direct"})
        self.manager.store.update_device(self.device["id"], {"settings": {"codex": True}})

    def tearDown(self):
        """无参数；关闭数据库并删除临时目录。"""
        self.manager.close()
        self.temp.cleanup()

    def test_completion_is_published_and_marked_after_ack(self):
        """无参数；发布器返回入队ID后，事件才标记为已消费且不重复发布。"""
        event = {"id": "b" * 64, "source": "codex", "title": "完成", "text": "结果"}
        with self.manager.store.db:
            self.manager.store.db.execute(
                "INSERT INTO messages(id,deviceId,body,delivered) VALUES(?,?,?,0)",
                ("device:" + event["id"], self.device["id"], json.dumps(event, ensure_ascii=False)))
        self.manager.deliver_notifications()
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0][1], "terminal:device:" + event["id"])
        self.assertEqual(self.manager.store.pending_messages(), [])
        self.manager.deliver_notifications()
        self.assertEqual(len(self.sent), 1)

    def test_initiative_text_uses_same_publisher(self):
        """无参数；主动文字使用稳定键进入同一 Channels 发布器。"""
        result = self.manager.queue_initiative_text({"id": "c" * 32, "text": "看一下屏幕",
                                                     "expiresAt": time.time() + 60})
        self.assertEqual((result["queued"], self.sent[0][1]),
                         (True, "screenInitiative:" + "c" * 32))


if __name__ == "__main__":
    unittest.main()
