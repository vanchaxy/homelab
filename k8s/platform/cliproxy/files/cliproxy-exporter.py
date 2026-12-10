"""Prometheus metrics for CLIProxyAPI: Claude subscription quota and credential health.

CLIProxyAPI has no metrics endpoint. It does keep, per credential, the
anthropic-ratelimit-unified-* headers of the latest Claude response (5h and 7d windows:
utilization, reset, status) and shows them in its management API. This sidecar reads
GET /v8/management/credentials on localhost with the pod's management key (generated per
pod by the init container, never stored) and renders them as metrics. It reads no OAuth
token and exports no account e-mail: accounts are labelled by their auth index.

The snapshot only changes when Claude answers a request, so claude_quota_observed_timestamp_seconds
says how fresh it is.
"""

import json
import os
import re
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("PORT", "9100"))
API = os.environ.get("CLIPROXY_URL", "http://127.0.0.1:8317") + "/v8/management/credentials"
KEY_FILE = os.environ.get("KEY_FILE", "/run/cliproxy/management-key")
CACHE_SECONDS = 15
PREFIX = "anthropic-ratelimit-unified-"
FIELDS = ("utilization", "reset", "status")

_lock = threading.Lock()
_cache = {"at": 0.0, "body": ""}


def _esc(value):
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def _labels(**kv):
    return "{" + ",".join(f'{k}="{_esc(v)}"' for k, v in kv.items()) + "}"


def _credentials():
    with open(KEY_FILE) as f:
        key = f.read().strip()
    req = urllib.request.Request(API, headers={"Authorization": f"Bearer {key}"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.load(resp)
    if isinstance(data, list):
        return data
    for value in data.values():
        if isinstance(value, list) and all(isinstance(x, dict) for x in value):
            return value
    return []


def _timestamp(value):
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if re.fullmatch(r"\d+(\.\d+)?", text):
        return float(text)
    try:
        from datetime import datetime

        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _quota_lines(account, provider, signals):
    out = []
    for name, value in (signals or {}).items():
        lower = name.lower()
        if not lower.startswith(PREFIX):
            continue
        rest = lower[len(PREFIX):]
        field = next((f for f in FIELDS if rest == f or rest.endswith("-" + f)), None)
        if field is None:
            continue
        window = rest[: -len(field)].rstrip("-") or "overall"
        labels = _labels(account=account, provider=provider, window=window)
        if field == "utilization":
            try:
                out.append(f"claude_quota_utilization{labels} {float(value)}")
            except ValueError:
                pass
        elif field == "reset":
            ts = _timestamp(value)
            if ts is not None:
                out.append(f"claude_quota_reset_timestamp_seconds{labels} {ts}")
        else:
            status_labels = _labels(account=account, provider=provider, window=window, status=value)
            out.append(f"claude_quota_status{status_labels} 1")
    return out


def render():
    lines = [
        "# TYPE cliproxy_up gauge",
        "# TYPE cliproxy_credential_info gauge",
        "# TYPE cliproxy_credential_disabled gauge",
        "# TYPE cliproxy_credential_unavailable gauge",
        "# TYPE cliproxy_credential_quota_exceeded gauge",
        "# TYPE claude_quota_utilization gauge",
        "# TYPE claude_quota_reset_timestamp_seconds gauge",
        "# TYPE claude_quota_status gauge",
        "# TYPE claude_quota_observed_timestamp_seconds gauge",
    ]
    try:
        creds = _credentials()
    except Exception as exc:
        print(f"cliproxy-exporter: management API failed: {type(exc).__name__}: {exc}", flush=True)
        lines.append("cliproxy_up 0")
        return "\n".join(lines) + "\n"
    lines.append("cliproxy_up 1")
    for i, cred in enumerate(creds):
        account = str(cred.get("auth_index", i))
        provider = str(cred.get("provider") or cred.get("type") or "unknown")
        base = _labels(account=account, provider=provider)
        tier = cred.get("rate_limit_tier") or (cred.get("metadata") or {}).get("rate_limit_tier") or ""
        info = _labels(account=account, provider=provider, status=cred.get("status", ""), tier=tier)
        lines.append(f"cliproxy_credential_info{info} 1")
        lines.append(f"cliproxy_credential_disabled{base} {int(bool(cred.get('disabled')))}")
        lines.append(f"cliproxy_credential_unavailable{base} {int(bool(cred.get('unavailable')))}")
        quota = cred.get("quota") or {}
        lines.append(f"cliproxy_credential_quota_exceeded{base} {int(bool(quota.get('exceeded')))}")
        observed = _timestamp(quota.get("observed_at"))
        if observed:
            lines.append(f"claude_quota_observed_timestamp_seconds{base} {observed}")
        lines.extend(_quota_lines(account, provider, quota.get("signals")))
    return "\n".join(lines) + "\n"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/healthz":
            self._send(200, "ok\n")
            return
        if self.path != "/metrics":
            self._send(404, "not found\n")
            return
        with _lock:
            if time.time() - _cache["at"] > CACHE_SECONDS:
                _cache["body"], _cache["at"] = render(), time.time()
            body = _cache["body"]
        self._send(200, body, "text/plain; version=0.0.4")

    def _send(self, code, body, ctype="text/plain"):
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
