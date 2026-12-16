"""Unit tests for hop_report.py (M23): bucket-delta p95, window selection, MI API pick, CPU shares."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hop_report as h  # noqa: E402

H = 'http_server_requests_seconds_bucket{method="POST",status="202",uri="/v1/accept",le="%s"}'
G = 'http_server_requests_seconds_bucket{method="GET",status="200",uri="/v1/transactions/{id}",le="%s"}'
MI = 'wso2_integration_api_latency_seconds_bucket{service_name="%s",le="%s"}'
MIC = 'wso2_integration_api_request_count_total{service_name="%s"}'


def sample(t, accept, get=None, mi=None, cpu=(0,) * 8):
    m = {H % le: v for le, v in accept.items()}
    for le, v in (get or {}).items():
        m[G % le] = v
    mi_lines = None
    if mi is not None:
        mi_lines = {}
        for api, (count, bk) in mi.items():
            mi_lines[MIC % api] = count
            for le, v in bk.items():
                mi_lines[MI % (api, le)] = v
    return {"t": t, "cpu": list(cpu), "mxtl": m, "mi": mi_lines}


class Quantile(unittest.TestCase):
    def test_interpolates_inside_the_bucket(self):
        a = {0.01: 0, 0.02: 0, float("inf"): 0}
        b = {0.01: 90, 0.02: 100, float("inf"): 100}          # p95 halfway through (10, 20] ms
        self.assertEqual(h.quantile(0.95, a, b), (15.0, None))

    def test_overflow_reports_the_last_bound(self):
        a = {0.1: 0, float("inf"): 0}
        b = {0.1: 50, float("inf"): 100}
        self.assertEqual(h.quantile(0.95, a, b), (100.0, "+"))

    def test_empty_window(self):
        self.assertEqual(h.quantile(0.95, {0.1: 5, float("inf"): 5}, {0.1: 5, float("inf"): 5}), (None, None))


class Hops(unittest.TestCase):
    def test_window_uses_deltas_post_accept_only_and_busiest_mi_api(self):
        s = [sample(0, {"0.005": 0, "0.05": 0, "+Inf": 0}, {"0.005": 0, "+Inf": 0},
                    {"Payments": (0, {"0.19": 0, "+Inf": 0}), "Health": (0, {"0.19": 0, "+Inf": 0})}, (0,) * 8),
             # before the window: 100 slow accepts that must not count
             sample(1000, {"0.005": 0, "0.05": 0, "+Inf": 100}, {"0.005": 0, "+Inf": 0},
                    {"Payments": (100, {"0.19": 0, "+Inf": 100}), "Health": (0, {"0.19": 0, "+Inf": 0})}, (10, 0, 0, 90, 0, 0, 0, 0)),
             sample(3000, {"0.005": 100, "0.05": 100, "+Inf": 200}, {"0.005": 1000, "+Inf": 1000},
                    {"Payments": (200, {"0.19": 100, "+Inf": 200}), "Health": (5, {"0.19": 5, "+Inf": 5})},
                    (60, 0, 20, 100, 10, 0, 0, 10))]
        out = h.hops(s, 1000, 3000)
        self.assertEqual(out["mxtl_http_p95_ms"], 4.8)        # 100 at <= 5 ms in window (interpolated), GETs ignored
        self.assertEqual(out["mi_api"], "Payments")
        self.assertIsNone(out["mi_p95_ms"])                    # inside MI's first (190 ms) bucket: only "below"
        self.assertEqual(out["mi_note"], "<190")
        self.assertEqual(out["cpu_busy_pct"], 80.0)            # (50+20+10) of 100 ticks not idle/iowait
        self.assertEqual(out["cpu_iowait_pct"], 10.0)
        self.assertEqual(out["cpu_steal_pct"], 10.0)

    def test_mi_down_leaves_mxtl_hops(self):
        s = [sample(0, {"0.01": 0, "+Inf": 0}), sample(2000, {"0.01": 10, "+Inf": 10})]
        out = h.hops(s, 0, 2000)
        self.assertNotIn("mi_p95_ms", out)
        self.assertEqual(out["mxtl_http_p95_ms"], 9.5)


if __name__ == "__main__":
    unittest.main()
