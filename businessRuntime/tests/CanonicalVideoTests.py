"""功能：验证后台真实HTTP上传到规范视频Worker、假模型及报表下载；仅使用临时数据。
注册参数：共享源码从McpAdapter定位，ffmpeg/Pillow必须已安装；不访问真实网站或模型。
"""
import inspect
import io
import json
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from microServices.McpAdapter import McpAdapter
from pluginService.service.PluginRuntime import PluginRuntime
from kernel.process.ProcessManager import ProcessManager
from kernel.registry.ServiceCatalog import ServiceCatalog
from kernel.transport.ServiceTransport import ServiceTransport

CANONICAL = Path(inspect.getfile(McpAdapter)).resolve().parents[1]
sys.path.append(str(CANONICAL / 'tests'))
from FakeModelHandler import FakeModelHandler


class CanonicalVideoTests(unittest.TestCase):
    """默认及自定义数据布局必须产物可下载，且不能写进共享源码目录。"""

    def test_real_upload_pipeline_and_report_in_both_layouts(self):
        """无参数；两套路径真实上传一秒视频，经假ASR/VLM生成报表ZIP并校验越界拒绝。"""
        FakeModelHandler.calls = []
        model = ThreadingHTTPServer(('127.0.0.1', 0), FakeModelHandler)
        threading.Thread(target=model.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as folder:
                temp = Path(folder)
                video = temp / 'input.mp4'
                made = ProcessManager(temp).run(['ffmpeg', '-y', '-loglevel', 'error', '-f', 'lavfi',
                    '-i', 'color=c=blue:s=160x120:d=1', '-f', 'lavfi', '-i',
                    'sine=frequency=440:duration=1', '-shortest', '-c:v', 'mpeg4',
                    '-c:a', 'aac', str(video)], timeout=20)
                self.assertEqual(made.returncode, 0, made.stderr)
                for index, fields in enumerate(({}, {'workDir': 'custom/work', 'businessConfigPath': 'custom/video.json'})):
                    root = temp / ('layout' + str(index))
                    root.mkdir()
                    config = root / 'services.json'
                    base = 'http://127.0.0.1:%d/v1' % model.server_port
                    settings = {'version': 1, 'services': {'video': {
                        'baseURL': 'http://127.0.0.1:1/v1', 'management': 'external',
                        'timeoutSeconds': 60, 'background': False, **fields}}}
                    for name in ('llm', 'asr'):
                        settings['services'][name] = {'baseURL': base, 'management': 'external',
                            'model': 'fixture', 'timeoutSeconds': 10}
                    config.write_text(json.dumps(settings), encoding='utf-8')
                    business = root / fields.get('businessConfigPath', 'videoDigest/config/videoDigest.json')
                    business.parent.mkdir(parents=True)
                    value = json.loads((CANONICAL / 'pluginService/plugins/video/config/videoDigest.json').read_text('utf-8-sig'))
                    value.update(frames=2, frameWidth=160, cellWidth=160)
                    business.write_text(json.dumps(value), encoding='utf-8')
                    host = PluginRuntime.create_host('video', ServiceCatalog(config), root=root)
                    thread = threading.Thread(target=host.serve, args=('127.0.0.1', 0), daemon=True)
                    thread.start()
                    try:
                        for _ in range(500):
                            if host.server is not None:
                                break
                            time.sleep(.01)
                        self.assertIsNotNone(host.server)
                        self.assertEqual(host.worker_root, CANONICAL)
                        self.assertEqual(Path(host.worker_environment()['SYNLOVE_VIDEO_CONFIG']), business)
                        self.assertEqual(Path(host.worker_environment()['SYNLOVE_VIDEO_DATA_ROOT']), root)
                        client = ServiceTransport({**host.cfg,
                            'baseURL': 'http://127.0.0.1:%d/v1' % host.server.server_port})
                        file_id = client.upload(video)
                        result = client.call({'jsonrpc': '2.0', 'id': 9, 'method': 'tools/call',
                            'params': {'name': 'video_digest', 'arguments': {'pathOrUrl': 'artifact:' + file_id, 'frames': 2}}})
                        self.assertFalse(result['result'].get('isError'), result)
                        self.assertNotIn('reportPath', result['result'])
                        data = client.download(result['result']['artifacts'][0]['id'])
                        with zipfile.ZipFile(io.BytesIO(data)) as archive:
                            self.assertIn('report.md', archive.namelist())
                            self.assertTrue(any(name.startswith('images/') for name in archive.namelist()))
                            self.assertIn('隔离视频测试', archive.read('report.md').decode('utf-8'))
                        work = root / fields.get('workDir', 'runtime')
                        self.assertTrue(list((work / 'reports').glob('*.md')))
                        with self.assertRaisesRegex(ValueError, '报表'):
                            host.publish_reports({'result': {'content': [], 'reportPath': str(video)}})
                    finally:
                        if host.server is not None:
                            host.server.shutdown()
                            host.server.server_close()
                        thread.join(10)
                        host.close()
                self.assertEqual(FakeModelHandler.calls.count('/v1/audio/transcriptions'), 2)
                self.assertGreaterEqual(FakeModelHandler.calls.count('/v1/chat/completions'), 4)
        finally:
            model.shutdown()
            model.server_close()
