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

Install per zone, for example: `helm upgrade --install mxip-core deploy/helm/mxip -n mx-z3-core -f
deploy/environments/values-dev.yaml --set mxtl.enabled=true --set webhookSigner.enabled=true --atomic`.
