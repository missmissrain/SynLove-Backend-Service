"""功能：验证新闻健康状态取实际配置，浏览器源检查统一MCP，RSS不要求浏览器。
实现：临时配置与假依赖，不联网、不启动实际浏览器。注册参数：无。
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from microServices.FeatureReadiness import FeatureReadiness


class FeatureReadinessTests(unittest.TestCase):
    """依赖失效必须变灰，不能把RSS的通过当成浏览器链路已通过。"""

    def setUp(self):
        """无参数；只在自定义位置保存来源配置，验证探针不会猜回默认文件。"""
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.config = self.root / 'custom/news.json'
        self.config.parent.mkdir()
        self.registry = Mock()
        services = {'digest': {'businessConfigPath': 'custom/news.json'},
                    'rsshub': {'baseURL': 'http://127.0.0.1:1200'},
                    'llm': {'baseURL': 'http://127.0.0.1:8080/v1'},
                    'plugins': {'baseURL': 'http://127.0.0.1:8830', 'management': 'external',
                                'timeoutSeconds': 10}}
        self.registry.get_service.side_effect = lambda name: services[name]
        self.service = FeatureReadiness(self.root, 'digest', self.registry)
        self.service.check_browser = Mock()
        self.transport = patch('microServices.FeatureReadiness.ServiceTransport')
        self.transport_client = self.transport.start().return_value
        self.responses = {'/models': {'data': [{'id': 'fixture'}]}, '/healthz': {},
                          '/health/crawler': {'ok': True, 'service': 'plugins', 'plugin': 'crawler'}}
        self.transport_client.request.side_effect = lambda method, path, **kwargs: json.dumps(self.responses[path]).encode()
        self.mcp = patch('microServices.FeatureReadiness.McpHttpClient')
        self.client = self.mcp.start().return_value

    def tearDown(self):
        """无参数；还原探针替身并清理本测试目录。"""
        self.mcp.stop()
        self.transport.stop()
        self.temp.cleanup()

    def test_rss_sources_do_not_require_browser_or_mcp(self):
        """无参数；RSS新闻即使未启动浏览器服务也可通过自身依赖检查。"""
        self.config.write_text(json.dumps({'sources': [{'type': 'rsshub'}]}), encoding='utf-8')
        self.assertTrue(self.service.check_ready())
        self.client.tools.assert_not_called()
        self.service.check_browser.assert_not_called()

    def test_browser_source_checks_public_tool_and_runtime(self):
        """无参数；浏览器来源必须同时有公共渲染工具和浏览器，缓存不重复探测。"""
        self.config.write_text(json.dumps({'sources': [{'type': 'browser'}]}), encoding='utf-8')
        self.client.tools.return_value = [{'name': 'crawler_render'}]
        self.assertTrue(self.service.check_ready())
        self.assertTrue(self.service.check_ready())
        self.client.tools.assert_called_once()
        self.service.check_browser.assert_not_called()
        self.assertEqual([call.args[1] for call in self.transport_client.request.call_args_list].count('/health/crawler'), 1)

    def test_missing_tool_or_browser_is_unavailable(self):
        """无参数；缺工具或浏览器时明确不可用，不能静默退回旧新闻脚本。"""
        self.config.write_text(json.dumps({'sources': [{'type': 'browser'}]}), encoding='utf-8')
        self.client.tools.return_value = []
        self.assertFalse(self.service.check_ready())
        self.service.check_browser.assert_not_called()
        self.service.at = 0
        self.client.tools.return_value = [{'name': 'crawler_render'}]
        self.responses['/health/crawler'] = {'ok': False, 'service': 'plugins'}
        self.assertFalse(self.service.check_ready())
        self.service.check_browser.assert_not_called()

    def test_obsolete_browser_settings_fail_before_tool_or_launch(self):
        """无参数；旧脚本路径由所属BrowserSource明确拒绝，健康不能误报可用。"""
        self.config.write_text(json.dumps({'sources': [{'type': 'browser'}],
                                          'browser': {'profileDir': 'old-profile'}}), encoding='utf-8')
        self.assertFalse(self.service.check_ready())
        self.client.tools.assert_not_called()
        self.service.check_browser.assert_not_called()
