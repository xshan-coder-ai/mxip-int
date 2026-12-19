# Coverage matrix

30 of 49 handbook items have an implemented scenario; 19 are open gaps.

| Handbook item | Title | Implemented scenarios | Planned | Gap |
|---|---|---|---|---|
| C52-06 | NGB latency within the claim gate | — | RN-NGB-LAT | covered only by planned scenarios: RN-NGB-LAT |
| C52-14 | IKEv2 key change | — | CX-IKEV2 | covered only by planned scenarios: CX-IKEV2 |
| CH-08 |  | SN-OUTBOX-01 | — |  |
| CH-11 |  | — | RN-EDGE-404 | covered only by planned scenarios: RN-EDGE-404 |
| CH-18 |  | RN-EDGE-401-NOCERT, RN-EDGE-403-SCOPE, SN-K8S-01 | RN-EDGE-400-SCHEMA |  |
| CH-21 |  | RN-EDGE-ZONE, SN-K8S-01 | — |  |
| CH-27 |  | RN-WH-H1, RN-WH-H2, RN-WH-H3, RN-WH-W2, SN-WH-01 | — |  |
| CH-31 |  | RN-EDGE-400-CA | — |  |
| CH-33 |  | CX-DR-S0, CX-DR-S1, CX-DR-S2, CX-DR-S3, CX-DR-S4, CX-DR-S5, CX-DR-S6 | — |  |
| CH-34 |  | SN-OUTBOX-01 | — |  |
| CH-36 |  | CX-DR-S4, CX-DR-S5, RN-WH-H1, RN-WH-H2, RN-WH-H3 | — |  |
| CH-37 |  | RN-EDGE-400-NOKEY, RN-EDGE-409-DUPREF, RN-EDGE-422-KEYREUSE, RN-EDGE-KEY-BODY-L2, RN-EDGE-PARALLEL-KEY, SN-IDEM-01, SN-IDEM-02 | RN-EDGE-409-INFLIGHT |  |
| CH-38 |  | RN-NGB-N1, RN-NGB-N2 | — |  |
| CH-38 Case A |  | RN-NGB-A, ST-FAULT-ROUNDS | — |  |
| CH-38 Case B |  | RN-NGB-B, ST-FAULT-ROUNDS | — |  |
| CH-38 Case C |  | RN-NGB-C, RN-NGB-C2, ST-FAULT-ROUNDS | — |  |
| CH-38 Case D |  | RN-NGB-D, RN-NGB-D2, ST-FAULT-ROUNDS | — |  |
| CH-40 |  | RN-BRK-X1, RN-BRK-X2, RN-BRK-X3, RN-BRK-X4, RN-BRK-X5, RN-BRK-X6, RN-BRK-X7, RN-BRK-X8, RN-COR-C1, RN-COR-C2, RN-COR-C3, RN-COR-C4, RN-DR-G1, RN-DR-G2, RN-DR-G3, RN-DR-G4, RN-LW-L1, RN-LW-L2, RN-LW-L3, RN-OPS-FOUREYES, RN-REC-R2, RN-REC-R3, RN-REC-R4, RN-REC-R5, RN-REV-V1, RN-REV-V2, RN-REV-V3, RN-REV-V4, RN-REV-V5, SN-REC-01 | RN-SFTP-STALL |  |
| CH-41 |  | RN-CPR-S1, RN-CPR-S2, RN-CPR-S4, SN-FEE-02 | — |  |
| CH-43 |  | RN-CPR-K1, RN-CPR-K2, RN-CPR-K3, RN-CPR-K4, RN-CPR-K5, RN-CPR-K6, RN-CPR-K7 | — |  |
| CH-45 |  | RN-CPR-F2, RN-CPR-F3, RN-CPR-F4, RN-CPR-F5, RN-CPR-K1, RN-CPR-K2, RN-CPR-K3, RN-CPR-K4, RN-CPR-K5, RN-CPR-K6, RN-CPR-K7, ST-FEE-20, SN-FEE-01 | — |  |
| CH-47 |  | RN-EDGE-APPROVER, RN-EDGE-OPERATOR | — |  |
| T27-04 | Webhook 503 sequence | RN-WH-W3 | — |  |
| T27-08 | Webhook receiver down beyond the cap | RN-WH-W4 | — |  |
| T32-05 | Ledger failover (staging) | — | CX-PG-FAILOVER | covered only by planned scenarios: CX-PG-FAILOVER |
| T32-08 | MI node lost | — | CX-MI-KILL | covered only by planned scenarios: CX-MI-KILL |
| T32-09 | Catch-up after NGB slowness | — | ST-P3-CATCHUP | covered only by planned scenarios: ST-P3-CATCHUP |
| T36-12 | DR epoch: claims and sequences never regress | CX-DR-S4, CX-DR-S5 | — |  |
| T40-05 | Labelled corrections | RN-COR-C1, RN-COR-C2, RN-COR-C3, RN-COR-C4 | — |  |
| T40-12 | Reversal confirmed by REV record | RN-REV-V1, RN-REV-V2, RN-REV-V3, RN-REV-V4, RN-REV-V5 | — |  |
| T40-20 | Closure needs two distinct people | RN-BRK-X1, RN-BRK-X6, RN-OPS-FOUREYES | — |  |
| T40-24 | Year sequence; correction staged once | RN-COR-C1, RN-COR-C2, RN-COR-C3, RN-COR-C4, RN-LW-L3 | — |  |
| T52-01 | P1 normal: service criteria and baseline | ST-OPEN-10, ST-SOAK-1000 | — |  |
| T52-02 | P2 month-end and step ramp to 120 % | ST-RAMP-19 | — |  |
| T52-03 | P3 catch-up: backlog cap, 503 above, drain | — | RN-EDGE-503-BACKLOG, ST-P3-CATCHUP | covered only by planned scenarios: RN-EDGE-503-BACKLOG, ST-P3-CATCHUP |
| T52-04 | P4 soak: resources flat | — | ST-P4-SOAK8H | covered only by planned scenarios: ST-P4-SOAK8H |
| T52-05 | P5 spike: only 429 and 503 before the idempotency record | ST-SPIKE-32 | ST-P5-SPIKE70 |  |
| T52-06 | NGB slow 14 s in P2; XML entity bomb rejected | — | — | no scenario yet; entity-bomb request not written |
| T52-07 | NGB down 30 min in P2 | — | CX-NGB-DOWN-30 | covered only by planned scenarios: CX-NGB-DOWN-30 |
| T52-08 | Broker member lost; consumers detached | — | CX-BROKER-LOSS | covered only by planned scenarios: CX-BROKER-LOSS |
| T52-09 | MI node lost in P2 | — | CX-MI-KILL | covered only by planned scenarios: CX-MI-KILL |
| T52-10 | GC pause injection, G1 versus ZGC | — | CX-GC-PAUSE | covered only by planned scenarios: CX-GC-PAUSE |
| T52-11 | MI statistics flags on and off: overhead within 5 % | — | — | needs paired P2 runs (M4 presets) |
| T52-12 | Same-key retry burst in P2 | — | RN-EDGE-409-INFLIGHT | covered only by planned scenarios: RN-EDGE-409-INFLIGHT |
| T52-13 | 2 x P2 connection load | — | ST-FD-2XP2 | covered only by planned scenarios: ST-FD-2XP2 |
| T52-14 | Configuration lint: timeout ladder, socket >= endpoint timeouts | — | — | config lint not written |
| T52-15 | Concurrency audit: NGB calls <= L at every instant | ST-SPIKE-32 | — |  |
| T52-16 | Throttling at P5 | — | RN-EDGE-429, ST-P5-SPIKE70 | covered only by planned scenarios: RN-EDGE-429, ST-P5-SPIKE70 |
| T52-17 | PostgreSQL 18 versus 19 on P2 | — | — | PostgreSQL 19 image not pinned in the lab |

| Suite | Implemented | Planned |
|---|---|---|
| chaos | 8 | 6 |
| rainy-edge | 14 | 5 |
| rainy-partner | 57 | 2 |
| stress | 7 | 4 |
| sunny | 16 | 0 |
