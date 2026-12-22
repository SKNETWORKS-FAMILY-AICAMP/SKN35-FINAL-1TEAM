"""Docker smoke test: bootstrap -> certificate install -> verified IP HTTPS.

Uses production Nginx configuration, local fixture cert and stub backend.
Run: python tests/deployment/test_https.py
"""
import http.client
import socket
import ssl
import subprocess
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
IP = "15.164.142.164"
COMPOSE = ["docker", "compose", "-p", "company-brain-ip-https-smoke", "-f",
           str(Path(__file__).with_name("compose.https-smoke.yml"))]


def run(*args, capture=False):
    return subprocess.run([*COMPOSE, *args], cwd=ROOT, check=True,
                          stdout=subprocess.PIPE if capture else None)


def request_http(path, host=IP):
    conn = http.client.HTTPConnection("localhost", 18080, timeout=5)
    try:
        conn.request("GET", path, headers={"Host": host})
        response = conn.getresponse()
        return response.status, response.getheader("Location"), response.read()
    finally:
        conn.close()


def main():
    checks = 0
    try:
        run("up", "-d")
        for attempt in range(30):
            try:
                assert request_http("/api/v1/smoke")[0] == 503
                checks += 1
                break
            except (OSError, AssertionError):
                if attempt == 29:
                    raise
                time.sleep(1)
        assert request_http("/.well-known/acme-challenge/missing")[0] == 404
        checks += 1
        run("run", "--rm", "--no-deps", "certmaker")
        assert request_http("/.well-known/acme-challenge/smoke")[::2] == (200, b"acme-smoke")
        checks += 1
        run("exec", "-T", "frontend", "sh", "/opt/nginx/configure-https.sh")
        run("exec", "-T", "frontend", "nginx", "-t")
        run("exec", "-T", "frontend", "nginx", "-s", "reload")
        pem = run("exec", "-T", "frontend", "cat",
                  "/etc/letsencrypt/live/public-ip/fullchain.pem", capture=True).stdout
        with tempfile.TemporaryDirectory() as temp:
            ca = Path(temp) / "fixture.pem"
            ca.write_bytes(pem)
            context = ssl.create_default_context(cafile=str(ca))

            def get(path, spoof=False):
                # Local socket; verify the public IP SAN instead of localhost.
                conn = http.client.HTTPConnection("localhost", 18443, timeout=10)
                conn.sock = context.wrap_socket(socket.create_connection(("localhost", 18443), 10), server_hostname=IP)
                try:
                    headers = {"Host": IP}
                    if spoof:
                        headers["X-Forwarded-Proto"] = "http"
                    conn.request("GET", path, headers=headers)
                    response = conn.getresponse()
                    return response.status, dict(response.getheaders()), response.read().decode()
                finally:
                    conn.close()

            for attempt in range(30):
                try:
                    status, _, body = get("/")
                    assert status == 200 and "https-proxy-smoke" in body
                    checks += 1
                    break
                except (OSError, AssertionError):
                    if attempt == 29:
                        raise
                    time.sleep(1)
            status, location, _ = request_http("/account-invitation?token=smoke", "untrusted.example")
            assert status == 308 and location == f"https://{IP}/account-invitation?token=smoke"
            checks += 1
            for path in ["/api/v1/smoke", "/.well-known/oauth-authorization-server",
                         "/mcp/oauth/smoke", "/mcp/protocol/", "/mcp/files/smoke"]:
                status, _, body = get(path, spoof=True)
                assert status == 200 and body == f"{path}|https|{IP}", (path, status, body)
                checks += 1
            status, _, body = get("/mcp/protocol")
            assert status == 200 and body.startswith("/mcp/protocol/|https|"), body
            checks += 1
            status, _, body = get("/documents/nested-route")
            assert status == 200 and "https-proxy-smoke" in body
            checks += 1
            status, headers, _ = get("/oauth/mcp")
            headers = {key.lower(): value for key, value in headers.items()}
            assert status == 200 and headers["cache-control"] == "no-store"
            assert headers["referrer-policy"] == "no-referrer"
            assert "frame-ancestors 'none'" in headers["content-security-policy"]
            checks += 1
            assert request_http("/.well-known/acme-challenge/smoke")[::2] == (200, b"acme-smoke")
            checks += 1
        print(f"PASS: {checks} bootstrap/HTTPS checks (TLS IP SAN verified)")
    finally:
        run("down", "--volumes")


if __name__ == "__main__":
    main()
