import io
import json
import tempfile
import unittest
from pathlib import Path
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request
from unittest.mock import patch

from careerpilot.ollama import OllamaClient


class OllamaClientTests(unittest.TestCase):
    def test_local_transport_does_not_follow_redirects(self):
        from careerpilot.ollama import urlopen

        class Redirect(BaseHTTPRequestHandler):
            paths = []

            def do_POST(self):
                self.paths.append(self.path)
                self.rfile.read(int(self.headers['Content-Length']))
                self.send_response(302)
                self.send_header('Location', '/unexpected')
                self.end_headers()

            def do_GET(self):
                self.paths.append(self.path)
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args):
                pass

        with HTTPServer(('127.0.0.1', 0), Redirect) as server:
            worker = Thread(target=server.serve_forever)
            worker.start()
            try:
                request = Request(f'http://127.0.0.1:{server.server_port}/api/chat', data=b'fixture')
                with self.assertRaises(HTTPError) as result:
                    urlopen(request, timeout=2)
                with result.exception as response:
                    self.assertEqual(response.code, 302)
                self.assertEqual(Redirect.paths, ['/api/chat'])
            finally:
                server.shutdown()
                worker.join()

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.config = Path(self.temp_dir.name) / "model.json"
        self.config.write_text(json.dumps({
            "provider": "ollama",
            "base_url": "http://127.0.0.1:11434",
            "model": "qwen2.5:3b",
            "requests_must_remain_local": True,
        }), encoding="utf-8")

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_analysis_calls_local_model_and_returns_json(self):
        payload = {"match_score": 82, "matches": ["Python"], "gaps": [], "summary": "Good fit"}
        response = {"message": {"content": json.dumps(payload)}}
        with patch("careerpilot.ollama.urlopen", return_value=io.BytesIO(json.dumps(response).encode())) as mocked:
            result = OllamaClient(self.config).analyze("CV: Python", "Junior Python Developer", "Dubai")
        self.assertEqual(result["match_score"], 82)
        req = mocked.call_args.args[0]
        self.assertIn("127.0.0.1:11434/api/chat", req.full_url)
        body = json.loads(req.data)
        self.assertEqual(body["model"], "qwen2.5:3b")
        self.assertFalse(body["stream"])
        self.assertEqual(body["format"], "json")
        self.assertLessEqual(body["options"]["num_predict"], 768)
        self.assertIn("Do not list a gap", body["messages"][0]["content"])

    def test_generate_returns_text_from_local_model(self):
        response = {"message": {"content": '{"letter": "Dear hiring team"}'}}
        with patch("careerpilot.ollama.urlopen", return_value=io.BytesIO(json.dumps(response).encode())) as mocked:
            result = OllamaClient(self.config).generate("system prompt", "user prompt")
        self.assertEqual(result, "Dear hiring team")
        body = json.loads(mocked.call_args.args[0].data)
        self.assertEqual(body["messages"][0]["content"], "system prompt")

    def test_refuses_nonlocal_model_endpoint(self):
        self.config.write_text(json.dumps({"base_url": "https://example.com", "model": "qwen2.5:3b"}), encoding="utf-8")
        with self.assertRaises(ValueError):
            OllamaClient(self.config)


if __name__ == "__main__":
    unittest.main()
