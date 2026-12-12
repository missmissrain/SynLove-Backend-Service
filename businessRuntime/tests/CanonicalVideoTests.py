"""功能：验证统一插件 HTTP 上传、真实视频流水线与报表下载。
实现：两套临时数据布局、真实 ffmpeg、假模型，不访问真实平台。
注册参数：共享插件源码由 PluginServiceApp 定位；运行环境需 ffmpeg 与 Pillow。
"""

import inspect
import io
import json
import os
import sys
import tempfile
import threading
import unittest
import zipfile
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kernel.process.ProcessManager import ProcessManager
from kernel.transport.ServiceTransport import ServiceTransport
from pluginService.service.ArtifactStore import ArtifactStore
from pluginService.service.PluginHttpHandler import PluginHttpHandler
from pluginService.service.PluginServiceApp import PluginServiceApp
from pluginService.service.mcp.PluginMcp import PluginMcp

CANONICAL = Path(inspect.getfile(PluginServiceApp)).resolve().parents[2]
sys.path.append(str(CANONICAL / 'tests'))
from FakeModelHandler import FakeModelHandler


class CanonicalVideoTests(unittest.TestCase):
    """默认与自定义数据布局均由统一插件入口产出可下载报表。"""

    def test_real_upload_pipeline_and_report_in_both_layouts(self):
        """无参数；上传一秒视频，经假 ASR/VLM 生成 ZIP，校验目录隔离。"""
        FakeModelHandler.calls = []
        model = ThreadingHTTPServer(('127.0.0.1', 0), FakeModelHandler)
        model_thread = threading.Thread(target=model.serve_forever, daemon=True)
        model_thread.start()
        try:
            with tempfile.TemporaryDirectory() as folder:
                temp = Path(folder)
                video = temp / 'input.mp4'
                made = ProcessManager(temp).run(['ffmpeg', '-y', '-loglevel', 'error', '-f', 'lavfi',
                    '-i', 'color=c=blue:s=160x120:d=1', '-f', 'lavfi', '-i',
                    'sine=frequency=440:duration=1', '-shortest', '-c:v', 'mpeg4',
                    '-c:a', 'aac', str(video)], timeout=20)
                self.assertEqual(made.returncode, 0, made.stderr)
                for index, fields in enumerate(({}, {'workDir': 'custom/work',
                                                    'businessConfigPath': 'custom/video.json'})):
                    root = temp / ('layout' + str(index))
                    root.mkdir()
                    config = root / 'services.json'
                    base = 'http://127.0.0.1:%d/v1' % model.server_port
                    settings = {'version': 1, 'services': {name: {
                        'baseURL': base, 'management': 'external', 'model': 'fixture',
                        'timeoutSeconds': 10} for name in ('llm', 'asr')}}
                    config.write_text(json.dumps(settings), encoding='utf-8')
                    business = root / fields.get('businessConfigPath', 'videoDigest/config/videoDigest.json')
                    business.parent.mkdir(parents=True)
                    value = json.loads((CANONICAL / 'pluginService/plugins/video/config/videoDigest.json').read_text('utf-8-sig'))
                    value.update(frames=2, frameWidth=160, cellWidth=160)
                    business.write_text(json.dumps(value), encoding='utf-8')
                    files = ArtifactStore(root / 'pluginFiles')
                    app = PluginServiceApp(CANONICAL / 'pluginService',
                        data_roots={'video': root}, data_configs={'video': {
                            'artifactStore': files, 'businessConfigPath': str(business),
                            'workDir': fields.get('workDir')}})
                    service = SimpleNamespace(token='', app=app, mcp=PluginMcp(app), files=files)
                    server = ThreadingHTTPServer(('127.0.0.1', 0), partial(PluginHttpHandler, service=service))
                    service.server = server
                    thread = threading.Thread(target=server.serve_forever, daemon=True)
                    thread.start()
                    try:
                        client = ServiceTransport({'baseURL': 'http://127.0.0.1:%d' % server.server_port,
                            'management': 'external', 'timeoutSeconds': 60,
                            'serviceProtocol': 'plugin'})
                        with patch.dict(os.environ, {'SYNLOVE_SERVICE_CONFIG': str(config)}):
                            file_id = client.upload(video)
                            result = client.call({'jsonrpc': '2.0', 'id': 9, 'method': 'tools/call',
                                'params': {'name': 'video_digest', 'arguments': {
                                    'pathOrUrl': 'artifact:' + file_id, 'frames': 2}}})
                        self.assertFalse(result['result'].get('isError'), result)
                        self.assertNotIn('reportPath', result['result'])
                        data = client.download(result['result']['artifacts'][0]['id'])
                        with zipfile.ZipFile(io.BytesIO(data)) as archive:
                            self.assertIn('report.md', archive.namelist())
                            self.assertTrue(any(name.startswith('images/') for name in archive.namelist()))
                            self.assertIn('隔离视频测试', archive.read('report.md').decode('utf-8'))
                        report_dir = root / fields.get('workDir', 'runtime/reports')
                        if fields.get('workDir'):
                            report_dir /= 'reports'
                        self.assertTrue(list(report_dir.glob('*.md')))
                        with self.assertRaises(ValueError):
                            files.publish(video, report_dir)
                    finally:
                        server.shutdown()
                        thread.join(10)
                        server.server_close()
                self.assertEqual(FakeModelHandler.calls.count('/v1/audio/transcriptions'), 2)
                self.assertGreaterEqual(FakeModelHandler.calls.count('/v1/chat/completions'), 4)
        finally:
            model.shutdown()
            model_thread.join(10)
            model.server_close()
