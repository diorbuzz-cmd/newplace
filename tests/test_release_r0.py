import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path

from naver_place_news.web_ui import HOST, create_server


class ReleaseR0Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.server = create_server(Path(self.temp.name) / "r0.sqlite3", port=0)
        self.thread = None
        self.addCleanup(self._cleanup_server)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]

    def _cleanup_server(self):
        if self.thread is not None and self.thread.is_alive():
            self.server.shutdown()
        self.server.server_close()
        if self.thread is not None:
            self.thread.join(timeout=2)
            self.assertFalse(self.thread.is_alive())

    def request(self, method, path, body=None):
        connection = http.client.HTTPConnection(HOST, self.port, timeout=3)
        headers = {"Host": f"{HOST}:{self.port}"}
        encoded = None
        if body is not None:
            encoded = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
            headers["Origin"] = f"http://{HOST}:{self.port}"
        connection.putrequest(method, path, skip_host=True)
        for name, value in headers.items():
            connection.putheader(name, value)
        if encoded is not None:
            connection.putheader("Content-Length", str(len(encoded)))
        connection.endheaders(encoded)
        response = connection.getresponse()
        payload = response.read()
        result = response.status, dict(response.getheaders()), payload
        connection.close()
        return result

    def test_health_reports_current_preview_contract_and_fail_closed_publish(self):
        status, headers, body = self.request("GET", "/health")
        payload = json.loads(body.decode("utf-8"))

        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(headers["Content-Type"], "application/json; charset=utf-8")
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(headers["Referrer-Policy"], "no-referrer")
        self.assertEqual(headers["X-Frame-Options"], "DENY")
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertEqual(
            payload,
            {
                "status": "ok",
                "health_scope": "PROCESS_LIVENESS_ONLY",
                "readiness_status": "NOT_IMPLEMENTED",
                "release_gate": "R0",
                "preview_months": 12,
                "preview_candidates_per_month": 3,
                "publish_enabled": False,
                "external_submit_enabled": False,
                "research_data_source": "REGISTERED_HAR_API_TEMPLATE",
                "public_place_api_template_contract": "PUBLIC_PLACE_API_TEMPLATE_EXTRACTOR_V1",
                "runtime_har_upload_required": False,
            },
        )

    def test_external_submit_route_is_absent(self):
        status, _, body = self.request("POST", "/api/submit", {})
        self.assertEqual(status, 404)
        self.assertIn("error", json.loads(body.decode("utf-8")))


if __name__ == "__main__":
    unittest.main()
