"""功能：验证后台真实宿主加载规范基础设施，旧操作库不丢失去重与崩溃状态。
注册参数：共享源码由McpAdapter实际文件定位；仅使用临时SQLite，无真实设备或模型。
"""
import hashlib
import inspect
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from microServices.McpAdapter import McpAdapter
from microServices.ArtifactStore import ArtifactStore
from kernel.storage.OperationRepository import OperationRepository
from microServices.BoundedHttpServer import BoundedHttpServer
from kernel.storage.SqlDatabase import SqlDatabase


class CanonicalRuntimeTests(unittest.TestCase):
    """跨仓删除后不能靠残留文件或另一份SQL实现通过测试。"""

    def test_real_module_sources_are_canonical(self):
        """无参数；后台宿主所导入的三个类均来自规范源码，旧文件必须不存在。"""
        canonical = Path(inspect.getfile(McpAdapter)).resolve().parents[1]
        for cls in (ArtifactStore, BoundedHttpServer):
            self.assertEqual(Path(inspect.getfile(cls)).resolve(), canonical / 'microServices' / (cls.__name__ + '.py'))
            self.assertFalse((ROOT / 'microServices' / (cls.__name__ + '.py')).exists())
        self.assertEqual(Path(inspect.getfile(OperationRepository)).resolve(),
                         canonical / 'kernel/storage/OperationRepository.py')
        self.assertFalse((canonical / 'microServices/OperationStore.py').exists())
        for name in ('ServiceManager', 'ServiceCli', 'ServiceHost', 'ServiceHttpHandler'):
            self.assertEqual(Path(importlib.util.find_spec('microServices.' + name).origin).resolve(),
                             canonical / 'microServices' / (name + '.py'))
            self.assertFalse((ROOT / 'microServices' / (name + '.py')).exists())
        self.assertFalse((ROOT / 'microServices/FeatureReadiness.py').exists())
        self.assertFalse((canonical / 'microServices/ServiceMcpBridge.py').exists())

    def test_legacy_database_keeps_hashes_and_uncertain_state(self):
        """无参数；旧表中的完成结果保留、running变unknown、冲突ID拒绝，正文过期后仍不重放。"""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'operations.sqlite'
            payload = {'method': 'tools/call', 'params': {'name': 'remind_add', 'arguments': {'text': '旧记录'}}}
            digest = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            reply = {'result': {'content': [{'type': 'text', 'text': '旧结果'}]}}
            with SqlDatabase(path).session() as conn:
                conn.execute('CREATE TABLE operations(id TEXT PRIMARY KEY,hash TEXT NOT NULL,state TEXT NOT NULL,result TEXT,created REAL NOT NULL)')
                conn.execute('INSERT INTO operations VALUES(?,?,?,?,?)', ('done', digest, 'done', json.dumps(reply), 0))
                conn.execute('INSERT INTO operations VALUES(?,?,?,?,?)', ('interrupted', digest, 'running', None, 0))
            store = OperationRepository(path)
            self.assertEqual(store.begin('done', payload), {'id': 'done', 'state': 'done', 'result': reply})
            self.assertEqual(store.get('interrupted')['state'], 'unknown')
            with self.assertRaisesRegex(ValueError, 'requestId'):
                store.begin('done', {'method': 'different'})
            store.expire_results(1)
            self.assertEqual(store.begin('done', payload), {'id': 'done', 'state': 'expired', 'result': None})
            with SqlDatabase(path, read_only=True).snapshot() as conn:
                rows = conn.execute('SELECT id,hash,state FROM operations ORDER BY id').fetchall()
            self.assertEqual(rows, [('done', digest, 'expired'), ('interrupted', digest, 'unknown')])
