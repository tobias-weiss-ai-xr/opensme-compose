"""Loki triage: periodic error-cluster scan feeding the LLM analyzer.

suite-monitor answers "is the pipeline alive"; this module answers "what do
the logs actually complain about" — cluster-shaped: per-service error counts
plus one sampled line per cluster, pushed through the same scrub+LLM
pipeline the unhealthy-container analysis uses. A 24 h suppression window
per cluster signature means a chatty bug is analysed once, not every scan;
a cluster that grows 10x re-reports early. Stdlib-only, like the rest of
the agent (a fleet host has neither jq nor requests guarantees).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.parse
import urllib.request

ERR_MATCHER = (
    r"(?i)(error|panic|fatal|exception|traceback|refused|timed out|"
    r"unauthorized|forbidden|50[0234])"
)
SUPPRESS_SECONDS = 24 * 3600
REPRICE_FACTOR = 10  # count growth that re-opens a suppressed cluster


class LokiTriage:
    def __init__(self, base_url: str, host_label: str = "", window: str = "30m",
                 state_dir: str = "/tmp/predictive-state"):
        self.base = base_url.rstrip("/")
        self.selector = '{host="%s"}' % host_label if host_label else '{job=~".+"}'
        self.window = window
        self.seen_path = os.path.join(state_dir, "loki_seen.json")

    # -- HTTP ------------------------------------------------------------
    def _get_json(self, path: str, params: dict) -> dict:
        url = "%s%s?%s" % (self.base, path, urllib.parse.urlencode(params))
        with urllib.request.urlopen(url, timeout=20) as resp:
            return json.load(resp)

    # -- state -----------------------------------------------------------
    def _load_seen(self) -> dict:
        try:
            with open(self.seen_path, encoding="utf-8") as fh:
                return json.load(fh)
        except Exception:
            return {}

    def _save_seen(self, seen: dict) -> None:
        try:
            os.makedirs(os.path.dirname(self.seen_path), exist_ok=True)
            tmp = self.seen_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(seen, fh)
            os.replace(tmp, self.seen_path)
        except OSError:
            pass  # read-only fs: run stateless, re-report — better than crashing

    # -- scan ------------------------------------------------------------
    def scan(self) -> list:
        """Return findings to analyse: [{service, count, sample, sig}]."""
        try:
            counts = self._get_json(
                "/loki/api/v1/query",
                {"query": 'sum by(service)(count_over_time(%s |~ "%s" [%s]))'
                          % (self.selector, ERR_MATCHER, self.window)},
            )["data"]["result"]
        except Exception:
            return []
        seen = self._load_seen()
        now = time.time()
        out = []
        for entry in counts:
            service = entry["metric"].get("service", "-")
            count = int(float(entry["value"][1]))
            # cheap pre-filter on service alone avoids a sample request for
            # every suppressed cluster every scan
            svc_seen = [v for k, v in seen.items() if v.get("service") == service]
            if svc_seen and all(
                now - v["ts"] < SUPPRESS_SECONDS and count < v["count"] * REPRICE_FACTOR
                for v in svc_seen
            ):
                continue
            sample = self._sample_line(service)
            sig = hashlib.sha256(("%s|%s" % (service, _shape(sample))).encode()).hexdigest()[:16]
            last = seen.get(sig)
            if last and (now - last["ts"] < SUPPRESS_SECONDS
                         and count < last["count"] * REPRICE_FACTOR):
                continue
            seen[sig] = {"ts": now, "count": count, "service": service}
            out.append({"service": service, "count": count, "sample": sample, "sig": sig})
        self._save_seen(seen)
        return out

    def _sample_line(self, service: str) -> str:
        if service == "-":
            sel = self.selector
        elif '{host=' in self.selector:
            sel = '{host="%s",service="%s"}' % (
                re.search(r'host="([^"]+)"', self.selector).group(1), service)
        else:
            sel = '{service="%s"}' % service
        now = int(time.time())
        try:
            data = self._get_json("/loki/api/v1/query_range", {
                "query": '%s |~ "%s"' % (sel, ERR_MATCHER),
                "start": (now - 1800) * 10**9, "end": now * 10**9,
                "limit": "1", "direction": "backward",
            })
            streams = data["data"]["result"]
            if streams and streams[0]["values"]:
                return streams[0]["values"][0][1][:400]
        except Exception:
            pass
        return ""


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _shape(line: str) -> str:
    """Message shape: instance data (ids, numbers, hex) hashed out so one
    recurring bug keeps one signature."""
    shape = re.sub(r"0x[0-9a-f]+", "#", line or "")
    shape = re.sub(r"[0-9a-f]{8,}", "#", shape)
    shape = re.sub(r"\d+", "#", shape)
    return " ".join(_norm(shape).split(" ")[:8])
