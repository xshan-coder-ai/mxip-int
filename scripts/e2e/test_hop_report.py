"""Unit tests for hop_report.py (M23): bucket-delta p95, window selection, MI API pick, CPU shares."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hop_report as h  # noqa: E402
import load_report as lr  # noqa: E402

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


class Knee(unittest.TestCase):
    def step(self, p95, mx, busy=30, pending=0):
        return {"accept_p95_ms": p95, "hops": {"mxtl_http_p95_ms": mx, "cpu_busy_pct": busy, "pool_pending_max": pending}}

    def test_runner_stall_is_not_attributed(self):
        first = self.step(13, 5)
        self.assertFalse(lr.attributed(first, [self.step(62, 5), self.step(45, 6), self.step(206, 7)]))

    def test_rise_in_mxtl_pool_or_saturated_runner_is(self):
        first = self.step(13, 5)
        self.assertTrue(lr.attributed(first, [self.step(62, 20), self.step(80, 5, pending=3), self.step(90, 5, busy=95)]))

    def test_without_hops_keeps_the_old_rule(self):
        self.assertTrue(lr.attributed({"accept_p95_ms": 13}, [{"accept_p95_ms": 62}]))

    def test_pg_checkpoint_and_wal_deltas(self):
        a, b = sample(0, {"+Inf": 0}), sample(2000, {"+Inf": 1})
        a["pg"] = {"ckpt_timed": 3, "ckpt_requested": 0, "ckpt_buffers": 100, "ckpt_write_ms": 50, "wal_records": 1000,
                   "wal_fpi": 100, "wal_bytes": 0}
        b["pg"] = {"ckpt_timed": 4, "ckpt_requested": 0, "ckpt_buffers": 900, "ckpt_write_ms": 4050, "wal_records": 2000,
                   "wal_fpi": 400, "wal_bytes": 2 * 1048576}
        out = h.hops([a, b], 0, 2000)
        self.assertEqual((out["pg_checkpoints"], out["pg_ckpt_buffers"], out["pg_ckpt_write_ms"]), (1, 800, 4000))
        self.assertEqual((out["pg_wal_mb"], out["pg_wal_fpi_pct"]), (2.0, 30.0))

    def test_sampler_gap(self):
        s = [sample(0, {"+Inf": 0}), sample(2000, {"+Inf": 1}), sample(9000, {"+Inf": 2})]
        self.assertEqual(h.hops(s, 0, 9000)["sampler_max_gap_ms"], 7000)


if __name__ == "__main__":
    unittest.main()
