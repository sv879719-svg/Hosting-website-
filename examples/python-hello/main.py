"""Minimal Python web app for the sandbox platform.

Listens on the port provided in the PORT environment variable (default 8080).
No third-party dependencies, so no requirements.txt is needed.
"""
import os
from http.server import BaseHTTPRequestHandler, HTTPServer

PORT = int(os.environ.get("PORT", "8080"))


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(
            b"<h1>Hello from a sandboxed Python app!</h1>"
            b"<p>Running inside an isolated Docker container.</p>"
        )

    def log_message(self, *args):
        print("request:", self.path)


if __name__ == "__main__":
    print(f"Python app listening on :{PORT}")
    HTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
