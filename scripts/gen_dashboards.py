#!/usr/bin/env python3
"""Generates the operator dashboards (P-015, M25) into deploy/helm/mxip/dashboards/*.json: Prometheus queries only
(datasource chosen by the ${datasource} variable), aggregates only. Compose mounts the same files; Helm ships them in a
ConfigMap for Grafana's sidecar. Run after editing; CI checks the files are current (--check)."""
import json
import pathlib
import sys

OUT = pathlib.Path(__file__).resolve().parent.parent / "deploy/helm/mxip/dashboards"
DS = {"type": "prometheus", "uid": "${datasource}"}


def stat(title, expr, unit="none", red=None, x=0, y=0, w=4, h=4, desc=""):
    steps = [{"color": "green", "value": None}] + ([{"color": "red", "value": red}] if red is not None else [])
    return {"type": "stat", "title": title, "description": desc, "datasource": DS, "gridPos": {"x": x, "y": y, "w": w, "h": h},
            "targets": [{"refId": "A", "expr": expr, "datasource": DS}],
            "fieldConfig": {"defaults": {"unit": unit, "thresholds": {"mode": "absolute", "steps": steps}}, "overrides": []},
            "options": {"reduceOptions": {"calcs": ["lastNotNull"]}, "colorMode": "background", "graphMode": "area"}}


def series(title, targets, unit="none", x=0, y=0, w=12, h=8, desc=""):
    return {"type": "timeseries", "title": title, "description": desc, "datasource": DS, "gridPos": {"x": x, "y": y, "w": w, "h": h},
            "targets": [{"refId": chr(65 + i), "expr": e, "legendFormat": l, "datasource": DS} for i, (e, l) in enumerate(targets)],
            "fieldConfig": {"defaults": {"unit": unit}, "overrides": []}}


def board(uid, title, panels, desc):
    return {"uid": uid, "title": title, "description": desc, "tags": ["mxip", "operations"], "editable": False,
            "schemaVersion": 39, "time": {"from": "now-6h", "to": "now"}, "refresh": "30s", "timezone": "browser",
            "templating": {"list": [{"name": "datasource", "type": "datasource", "query": "prometheus", "label": "Prometheus"}]},
            "panels": [dict(p, id=i + 1) for i, p in enumerate(panels)]}


def p95(bucket, sel):
    return f"histogram_quantile(0.95, sum by (le) (rate({bucket}{{{sel}}}[5m])))"


ATTENTION = board("mxip-attention", "MXIP: needs attention", [
    stat("Oldest UNKNOWN", "max(mx_unknown_oldest_age_seconds)", "s", 900, 0, 0, desc="Page above 15 min (UnknownAgeP99Breach)"),
    stat("Oldest dispatchable RECEIVED", "max(mx_dispatch_received_oldest_age_seconds)", "s", 120, 4, 0, desc="Page above 2 min (ReceivedNotClaimed2m)"),
    stat("Outbox backlog age", "max(mx_outbox_unpublished_oldest_age_seconds)", "s", 60, 8, 0),
    stat("Oldest PENDING webhook", "max(mx_webhook_undelivered_oldest_age_seconds)", "s", 4200, 12, 0),
    stat("Webhooks undeliverable", "max(mx_webhook_undeliverable)", "none", 1, 16, 0),
    stat("Payments in gate line", "max(mx_dispatch_gate_waiting)", "none", 100, 20, 0),
    stat("Open breaks", "max(sum by (instance) (mx_recon_breaks_open))", "none", 1, 0, 4),
    stat("P1 breaks overdue", 'max(mx_recon_breaks_overdue{owner="reconciliation-p1"}) or vector(0)', "none", 1, 4, 4),
    stat("CPR steps held", "max(mx_cpr_held_steps)", "none", 1, 8, 4),
    stat("CPR window overrun", "max(mx_cpr_window_overrun)", "none", 1, 12, 4),
    stat("DR site hold", 'max(mx_dr_site_mode{mode="DR_HOLD"})', "none", 1, 16, 4),
    stat("DR holds open", "max(mx_dr_held_entries)", "none", 1, 20, 4),
    series("Payments by state", [("max by (state) (mx_transactions_by_state)", "{{state}}")], "none", 0, 8, 24, 8),
], "What needs an operator now. Actions: four-eyes API on the operations listener (docs/DEVELOPMENT.md).")

DISPATCH = board("mxip-dispatch", "MXIP: dispatch path", [
    series("Gate refusals /s", [("sum(rate(mx_dispatch_saturated_total[5m]))", "refused")], "reqps", 0, 0),
    series("Gate line", [("max(mx_dispatch_gate_waiting)", "waiting"), ("max(mx_dispatch_gate_waiting_oldest_age_seconds)", "oldest wait s")], "none", 12, 0),
    series("Claims", [("max(mx_dispatch_in_flight)", "in flight"), ("max(mx_dispatch_submitting_stale)", "stale"),
                      ("max(mx_dispatch_submitting_oldest_age_seconds)", "oldest SUBMITTING s")], "none", 0, 8),
    series("Quick re-drives and gate pumps /s", [("sum by (kind) (rate(mx_redrive_quick_total[5m]))", "re-drive {{kind}}"),
                                                ("sum(rate(mx_dispatch_gate_pumped_total[5m]))", "gate pumped")], "reqps", 12, 8),
    series("Accept latency p95 by hop", [(p95("http_server_requests_seconds_bucket", 'method="POST",uri="/v1/accept"'), "MXTL accept"),
                                         (p95("mx_accept_tx_seconds_bucket", ""), "accept transaction"),
                                         (p95("hikaricp_connections_acquire_seconds_bucket", ""), "pool acquire")], "s", 0, 16, 24),
], "Dispatch gate (P-014), lost-trigger recovery (M21) and accept latency by hop (M23).")

RECON = board("mxip-reconciliation", "MXIP: reconciliation", [
    series("Open breaks by status", [("max by (status) (sum by (instance, status) (mx_recon_breaks_open))", "{{status}}")], "none", 0, 0),
    series("Open breaks by type", [("max by (break_type) (sum by (instance, break_type) (mx_recon_breaks_open))", "{{break_type}}")], "none", 12, 0),
    series("Overdue breaks by owner", [("max by (owner) (mx_recon_breaks_overdue)", "{{owner}}")], "none", 0, 8),
    series("Settlement pull faults", [("sum by (code) (increase(mx_settlement_pull_faults_total[15m]))", "{{code}}"),
                                      ("max(mx_settlement_pull_consecutive_faults)", "consecutive")], "none", 12, 8),
], "Settlement breaks (CH-40) and NGB settlement pulls. Break detail: GET /v1/recon/breaks with a read token.")

CPR_DR = board("mxip-cpr-dr", "MXIP: CPR and DR", [
    stat("CPR window overrun", "max(mx_cpr_window_overrun)", "none", 1, 0, 0, 6),
    stat("CPR steps held", "max(mx_cpr_held_steps)", "none", 1, 6, 0, 6),
    stat("DR site hold", 'max(mx_dr_site_mode{mode="DR_HOLD"})', "none", 1, 12, 0, 6),
    stat("DR register holds open", "max(mx_dr_held_entries)", "none", 1, 18, 0, 6),
    series("CPR held steps and overrun", [("max(mx_cpr_held_steps)", "held"), ("max(mx_cpr_window_overrun)", "overrun")], "none", 0, 4),
    series("DR holds and site mode", [("max(mx_dr_held_entries)", "holds"), ("max by (mode) (mx_dr_site_mode)", "{{mode}}")], "none", 12, 4),
], "CPR windows and held fee steps (CH-45), DR site hold and lost-window register (CH-33, CH-40).")

BOARDS = {"attention": ATTENTION, "dispatch": DISPATCH, "reconciliation": RECON, "cpr-dr": CPR_DR}


def main():
    check = "--check" in sys.argv
    stale = []
    for name, b in BOARDS.items():
        path = OUT / f"mxip-{name}.json"
        text = json.dumps(b, indent=2) + "\n"
        if check:
            if not path.exists() or path.read_text() != text:
                stale.append(path.name)
        else:
            path.write_text(text)
    if stale:
        sys.exit(f"dashboards out of date (run scripts/gen_dashboards.py): {', '.join(stale)}")


if __name__ == "__main__":
    main()
