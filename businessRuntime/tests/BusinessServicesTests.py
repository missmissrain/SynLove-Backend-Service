"""后台业务隔离回归。临时SQLite、伪网络；不调用真实模型、不向消息平台发消息。"""

import concurrent.futures
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from contextlib import closing

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.append(str(ROOT.parent))
from channels.NotificationPublisher import NotificationPublisher
from channels.GatewayService import GatewayService
from facts.FactsService import FactsService
from facts.notifications.NotificationApi import NotificationApi
from facts.NotificationClient import NotificationClient
from kernel.transport.HttpText import HttpText
from pluginService.plugins.news.NewsSchedule import NewsSchedule
from kernel.process.ServiceLease import ServiceLease
from BusinessDataImport import BusinessDataImport
from BackendSupervisor import BackendSupervisor


class BusinessServicesTests(unittest.TestCase):
    """验证通知去重、故障恢复、单实例与迁移边界，不使用正式数据库。"""

    def setUp(self):
        """无参数；真实Channels和Facts使用临时库，后台业务只能通过HTTP入队。"""
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.facts = FactsService(root, port=0, notifications=NotificationApi(root, {}))
        self.start_service(self.facts)
        cfg = {"version": 1, "services": {
            "facts": {"baseURL": "http://127.0.0.1:%d/v1" % self.facts.server.server_port,
                      "management": "external", "timeoutSeconds": 15}}}
        path = root / "serviceConfig.json"
        path.write_text(json.dumps(cfg), encoding="utf-8")
        self.env = patch.dict(os.environ, {"SYNLOVE_SERVICE_CONFIG": str(path)})
        self.env.start()
        self.notifications = NotificationClient(config=cfg["services"]["facts"])
        self.gateway = GatewayService(root, port=0, notification_config={})
        self.gateway.gateway.relay.notifications = self.notifications
        self.start_service(self.gateway)
        cfg["services"]["channels"] = {
            "baseURL": "http://127.0.0.1:%d/v1" % self.gateway.server.server_port,
            "management": "external", "timeoutSeconds": 15}
        path.write_text(json.dumps(cfg), encoding="utf-8")

    def start_service(self, service):
        """service为本测试HTTP宿主；等待其绑定随机端口。"""
        threading.Thread(target=service.serve_forever, daemon=True).start()
        for _ in range(500):
            if service.server is not None:
                return
            time.sleep(.01)
        self.fail("测试服务未建立监听")

    def tearDown(self):
        """无参数；只关闭测试拥有的服务、环境覆盖和临时库。"""
        for service in (self.gateway, self.facts):
            service.server.shutdown()
            service.server.server_close()
        self.env.stop()
        self.temp.cleanup()

    def test_concurrent_notifications_and_receipts(self):
        """并发HTTP重复入队，确认后重新构造生产者仍保留同一收据。"""
        publisher = NotificationPublisher()
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            ids = list(pool.map(lambda _: publisher.push("测试新闻", "news-1")["id"], range(30)))
        self.assertEqual(len(set(ids)), 1)
        self.assertEqual(len(self.notifications.pending()), 1)
        self.notifications.acknowledge(ids[0])
        self.assertEqual(NotificationPublisher().push("测试新闻", "news-1")["id"], ids[0])
        self.assertEqual(self.notifications.pending(), [])
        with self.assertRaisesRegex(RuntimeError, "400"):
            publisher.push("被篡改的消息", "news-1")

    def test_reminder_crash_after_enqueue(self):
        """模拟通知已落库但提醒未确认，下一轮不得生成第二条消息，最终更新提醒为done。"""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            env = {"SYNLOVE_REMINDERS_DB": str(path / "reminders.db"),
                   "SYNLOVE_REMINDERS_CONFIG": str(path / "absent.json")}
            with patch.dict(os.environ, env):
                from pluginService.plugins.reminders.ReminderTick import ReminderTick
                module = ReminderTick()
                plugin = module.app.plugin('reminders')
                plugin.add({'text': '到点测试', 'inSeconds': 10})
                with plugin.repo.db.session() as db:
                    db.execute("UPDATE reminders SET next_at='2020-01-01 00:00:00'")
                from channels.NotificationPublisher import NotificationPublisher
                push = NotificationPublisher.push

                def crash_after_write(pusher, text, event_key=None):
                    """先真实写入通知，再模拟进程在业务确认前失败。"""
                    push(pusher, text, event_key)
                    raise RuntimeError("simulated_crash")

                with patch.object(NotificationPublisher, "push", crash_after_write):
                    self.assertEqual(module.fire_due(), 0)
                self.assertEqual(module.fire_due(), 1)
                self.assertEqual(module.fire_due(), 0)
                self.assertEqual(len(self.notifications.pending()), 1)
                self.assertFalse((path / "notifications.sqlite").exists())

    def test_reminder_canonical_worker_preserves_disabled_and_custom_paths(self):
        """无参数；真实Worker使用后台自定义库与独立开关，启用后仅经Channels/Facts入队一次。"""
        from kernel.registry.ServiceCatalog import ServiceCatalog
        from kernel.storage.SqlDatabase import SqlDatabase
        from microServices.McpAdapter import McpAdapter
        from pluginService.service.PluginRuntime import PluginRuntime
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            old = root / 'newsDigest/config/newsDigest.json'
            old.parent.mkdir(parents=True)
            old.write_text('{"push":{"enabled":false}}', encoding='utf-8')
            config = root / 'services.json'
            settings = json.loads(Path(os.environ['SYNLOVE_SERVICE_CONFIG']).read_text(encoding='utf-8'))
            settings['services']['reminders'] = {'baseURL': 'http://127.0.0.1:1/v1',
                'management': 'external', 'background': False, 'databasePath': 'custom/reminders.sqlite',
                'businessConfigPath': 'custom/reminders.json'}
            config.write_text(json.dumps(settings), encoding='utf-8')
            host = PluginRuntime.create_host('reminders', ServiceCatalog(config), root=root)
            try:
                self.assertNotEqual(host.worker_root, root)
                env = host.worker_environment()
                db = root / 'custom/reminders.sqlite'
                flag = root / 'custom/reminders.json'
                self.assertEqual(Path(env['SYNLOVE_REMINDERS_DB']), db)
                self.assertEqual(Path(env['SYNLOVE_REMINDERS_CONFIG']), flag)
                def call(message):
                    """message为MCP请求；每次使用新的单次Worker适配器，不复用已关闭实例。"""
                    return McpAdapter(host.worker_root, 'reminders', 15, env).call(message)
                result = call({'id': 1, 'method': 'tools/call', 'params': {
                    'name': 'remind_add', 'arguments': {'text': '禁用测试', 'inSeconds': 60}}})
                self.assertFalse(result['result'].get('isError'), result)
                with SqlDatabase(db).session() as conn:
                    conn.execute("UPDATE reminders SET next_at='2020-01-01 00:00:00'")
                self.assertEqual(call({'id': 2, 'method': 'service/tick'})['result']['fired'], 0)
                self.assertEqual(host.business_snapshot()['total'], 1)
                self.assertEqual(self.notifications.pending(), [])
                old.unlink()
                flag.write_text('{"push":{"enabled":true}}', encoding='utf-8')
                self.assertEqual(call({'id': 3, 'method': 'service/tick'})['result']['fired'], 1)
                self.assertEqual(call({'id': 4, 'method': 'service/tick'})['result']['fired'], 0)
                self.assertEqual(len(self.notifications.pending()), 1)
                self.assertFalse((root / 'runtime/reminders.db').exists())
            finally:
                host.close()

    def test_backend_setup_preserves_legacy_disabled_settings(self):
        """无参数；真实部署初始化快照旧禁用设置，重复初始化不覆盖独立配置或创建提醒库。"""
        from BackendSetup import BackendSetup
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / 'businessRuntime'
            for name in ('config/serviceConfig.example.json', 'newsDigest/config/newsDigest.example.json',
                         'videoDigest/config/videoDigest.example.json'):
                dest = root / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / name, dest)
            node = root.parent / 'relayNode/config'
            node.mkdir(parents=True)
            shutil.copy2(ROOT.parent / 'relayNode/config/node.example.json', node / 'node.example.json')
            old = root / 'newsDigest/config/newsDigest.json'
            old.write_text('{"push":{"enabled":false}}', encoding='utf-8')
            BackendSetup(root).initialize_files()
            flag = root / 'reminders/config/reminderConfig.json'
            self.assertFalse(json.loads(flag.read_text(encoding='utf-8'))['push']['enabled'])
            flag.write_text('{"push":{"enabled":true}}', encoding='utf-8')
            BackendSetup(root).initialize_files()
            self.assertTrue(json.loads(flag.read_text(encoding='utf-8'))['push']['enabled'])
            self.assertFalse((root / 'runtime/reminders.db').exists())

    def test_schedule_survives_restart(self):
        """每日计划写入后重新打开，确认领取只消费一次，禁用计划不会继续领取。"""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "schedule.sqlite"
            store = NewsSchedule(Path(folder), path)
            store.configure({"action": "set", "time": "00:00"}, None)
            key = store.claim_due()
            self.assertIsNotNone(key)
            store.confirm_enqueued(key)
            self.assertIsNone(NewsSchedule(Path(folder), path).claim_due())
            store.configure({"action": "disable"}, None)
            self.assertIsNone(store.claim_due())

    def test_canonical_news_worker_keeps_backend_paths(self):
        """规范Worker源码与后台数据根分离，默认及自定义路径都不写入主项目数据目录。"""
        from kernel.registry.ServiceCatalog import ServiceCatalog
        from pluginService.service.PluginRuntime import PluginRuntime
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for fields, database, business in [
                ({}, 'runtime/newsDigest.db', 'newsDigest/config/newsDigest.json'),
                ({'databasePath': 'custom/news.sqlite', 'businessConfigPath': 'custom/news.json'},
                 'custom/news.sqlite', 'custom/news.json'),
            ]:
                config = root / 'binding.json'
                config.write_text(json.dumps({'version': 1, 'services': {'digest': {
                    'baseURL': 'http://127.0.0.1:1/v1', 'management': 'external',
                    'background': False, **fields}}}), encoding='utf-8')
                with patch.dict(os.environ, {'SYNLOVE_DIGEST_DB': '', 'SYNLOVE_DIGEST_CONFIG': ''}):
                    host = PluginRuntime.create_host('digest', ServiceCatalog(config), root=root)
                    try:
                        env = host.worker_environment()
                        self.assertEqual(Path(env['SYNLOVE_DIGEST_DB']), root / database)
                        self.assertEqual(Path(env['SYNLOVE_DIGEST_CONFIG']), root / business)
                        self.assertNotEqual(host.worker_root, root)
                        self.assertTrue((host.worker_root / 'pluginService/plugins/news/Plugin.py').is_file())
                    finally:
                        host.close()
            blocked = root / 'missingDependency'
            with patch('pluginService.service.PluginRuntime.importlib.util.find_spec', return_value=None):
                with self.assertRaisesRegex(RuntimeError, 'jsonschema'):
                    PluginRuntime.create_host('digest', ServiceCatalog(config), root=blocked)
            self.assertFalse(blocked.exists())

    def test_exclusive_service_lock(self):
        """同一状态目录第二个调度实例必须被拒绝，释放后才能重新获得锁。"""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "lock"
            first = ServiceLease(path).acquire()
            try:
                with self.assertRaises(RuntimeError):
                    ServiceLease(path).acquire()
            finally:
                first.close()
            ServiceLease(path).acquire().close()

    def test_private_url_rejected(self):
        """通过假DNS返回私网地址，浏览器和HTTP共用的入口必须拒绝。"""
        with patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("127.0.0.1", 80))]):
            with self.assertRaises(ValueError):
                HttpText().validate_url("http://public.example/")
        with self.assertRaises(ValueError):
            HttpText().validate_url("file:///etc/passwd")

    def test_crawler_uses_canonical_worker_and_keeps_legacy_default(self):
        """无参数；真实发现来自公共清单，兼容默认browser及显式http，真实Worker拒绝私网。"""
        from kernel.registry.ServiceCatalog import ServiceCatalog
        from microServices.McpAdapter import McpAdapter
        from pluginService.service.PluginRuntime import PluginRuntime
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config = root / 'services.json'
            config.write_text(json.dumps({'version': 1, 'services': {'crawler': {
                'baseURL': 'http://127.0.0.1:1/v1', 'management': 'external',
                'background': False}}}), encoding='utf-8')
            host = PluginRuntime.create_host('crawler', ServiceCatalog(config), root=root)
            try:
                self.assertNotEqual(host.worker_root, root)
                tools = {row['name']: row for row in host.tool_catalog()['tools']}
                self.assertEqual(set(tools), {'crawler_fetch', 'crawler_text', 'crawler_feed', 'crawler_render'})
                self.assertEqual(tools['crawler_fetch']['inputSchema']['properties']['mode']['default'], 'browser')
                for index, args in enumerate(({}, {'mode': 'http'}, {'mode': 'browser', 'summarize': False})):
                    key = 'crawler-default-' + str(index)
                    with patch.object(McpAdapter, 'call', return_value={'result': {'content': []}}) as call:
                        host.submit({'requestId': key, 'message': {'id': index, 'method': 'tools/call',
                            'params': {'name': 'crawler_fetch', 'arguments': {'url': 'https://example.com', **args}}}})
                        for _ in range(500):
                            if host.store.get(key)['state'] == 'done':
                                break
                            time.sleep(.01)
                        self.assertEqual(host.store.get(key)['state'], 'done')
                        sent = call.call_args.args[0]['params']['arguments']
                        self.assertEqual(sent['mode'], args.get('mode', 'browser'))
                        if 'summarize' in args:
                            self.assertFalse(sent['summarize'])
                key = 'crawler-private-real-worker'
                host.submit({'requestId': key, 'message': {'id': 5, 'method': 'tools/call',
                    'params': {'name': 'crawler_fetch', 'arguments': {'url': 'http://127.0.0.1'}}}})
                for _ in range(500):
                    if host.store.get(key)['state'] == 'done':
                        break
                    time.sleep(.01)
                value = host.store.get(key)
                self.assertEqual(value['state'], 'done')
                self.assertTrue(value['result']['result']['isError'])
                self.assertIn('内网', str(value))
            finally:
                host.close()

    def test_migration_checks_and_no_overwrite(self):
        """已冻结且哈希正确的库可导入，旧数据、未冻结快照、路径穿越都被拒绝。"""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source, target = root / "source", root / "target"
            (source / "runtime").mkdir(parents=True)
            dbpath = source / "runtime" / "reminders.db"
            with closing(sqlite3.connect(dbpath)) as db, db:
                db.execute("CREATE TABLE test(value TEXT)")
                db.execute("INSERT INTO test VALUES('隔离测试')")
            files = {"runtime/reminders.db": hashlib.sha256(dbpath.read_bytes()).hexdigest()}
            manifest = source / "manifest.json"
            manifest.write_text(json.dumps({"version": 1, "frozen": False, "files": files}), encoding="utf-8")
            with self.assertRaises(ValueError):
                BusinessDataImport(target).import_data(source)
            manifest.write_text(json.dumps({"version": 1, "frozen": True, "files": files}), encoding="utf-8")
            result = BusinessDataImport(target).import_data(source)
            self.assertTrue(result["imported"])
            with self.assertRaises(ValueError):
                BusinessDataImport(target).import_data(source)
            files["../../outside.db"] = "fake"
            manifest.write_text(json.dumps({"version": 1, "frozen": True, "files": files}), encoding="utf-8")
            with self.assertRaises(ValueError):
                BusinessDataImport(root / "second").import_data(source)


if __name__ == "__main__":
    unittest.main()
