# Environment values (examples, no secrets)

One values file per environment for the `deploy/helm/mxip` chart (setup handbook Parts B–D). They hold settings only:
every password, key and certificate comes from Vault through the External Secrets Operator (P-005). Values in
`<angle brackets>` are placeholders the platform team fills in its own environment repository; CI renders all three
files (`deploy-lint`) so a chart change that breaks one fails the build.

| File | Environment | Images | Partners |
|---|---|---|---|
| `values-dev.yaml` | Dev (`deploy-dev` job sets the digests of the commit) | GHCR, by digest | simulators or NGB/CPR test |
| `values-qa.yaml` | QA (release candidates) | GHCR, by digest signed off for the candidate | NGB/CPR test systems |
| `values-prod.yaml` | Production | the digests QA signed off | NGB/CPR production |
| `values-dr-site.yaml` | Overlay for the DR site (DC2), on top of the environment's file | unchanged | unchanged |

Install per zone, for example: `helm upgrade --install mxip-core deploy/helm/mxip -n mx-z3-core -f
deploy/environments/values-dev.yaml --set mxtl.enabled=true --set webhookSigner.enabled=true --atomic`.

## DR site (DC2)

On the DR site, install `mxip-core` with the environment's own file **and** the overlay `values-dr-site.yaml` on top
(later `-f` files win):

```
helm upgrade --install mxip-core deploy/helm/mxip -n mx-z3-core \
  -f deploy/environments/values-prod.yaml -f deploy/environments/values-dr-site.yaml \
  --set mxtl.enabled=true --set webhookSigner.enabled=true --atomic
```

The overlay sets only `mxtl.dr.siteHoldOnStart: true`, rendered as `MXTL_DR_SITE_HOLD_ON_START=true`: MXTL starts
with the site hold on (DR_HOLD) and claims nothing until the four-eyes runbook (`declare`, `epoch`, `full-mode` for a
full-mode recovery, `resume`) has run (docs/ARCHITECTURE.md, M11). Every primary site keeps the default `false`; never
apply the overlay there. CI (`deploy-lint`) renders production plus the overlay and checks the value with
`tests/ci/check_chart_render.py --dr-site-hold true`.
