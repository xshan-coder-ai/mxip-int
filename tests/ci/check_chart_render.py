#!/usr/bin/env python3
"""Checks on a rendered mxip chart (M37, run by ci.yml deploy-lint after `helm template`).

  P-016  with ExternalSecrets on, the mxtl-owner ExternalSecret is a pre-install/pre-upgrade hook with a LOWER weight
         than the migration Job, recreated before each hook run, never deleted on success, and its Secret Orphan.
  PDB    the mxtl PodDisruptionBudget follows the replica floor and allows at least one voluntary disruption.
  M38    the mxtl container sets MXTL_DR_SITE_HOLD_ON_START exactly once, "false" unless --dr-site-hold true is given
         (a primary site must never start held; a DR site rendered with values-dr-site.yaml must).

Usage: check_chart_render.py RENDERED.yaml [--pdb minAvailable=N | --pdb maxUnavailable=N] [--no-external-secrets]
                              [--dr-site-hold true|false] [--show]
  --show  also print the hook ordering and the PDB as rendered (scripts/dev-deploy.sh uses it, dry run included)
"""
import sys

import yaml


def fail(msg):
    print(f"check_chart_render: FAIL {msg}", file=sys.stderr)
    sys.exit(1)


def main(argv):
    if not argv:
        print(__doc__, file=sys.stderr)
        return 2
    path, args = argv[0], argv[1:]
    docs = [d for d in yaml.safe_load_all(open(path)) if isinstance(d, dict)]
    by = {(d.get("kind"), d.get("metadata", {}).get("name")): d for d in docs}

    jobs = [d for d in docs if d.get("kind") == "Job" and d["metadata"]["name"].startswith("mxtl-migrate-")]
    if not jobs:
        fail("no mxtl-migrate Job rendered")
    job_ann = jobs[0]["metadata"].get("annotations", {})
    job_weight = int(job_ann.get("helm.sh/hook-weight", "0"))

    owner = by.get(("ExternalSecret", "mxtl-owner"))
    if "--no-external-secrets" in args:
        if owner:
            fail("mxtl-owner ExternalSecret rendered although global.externalSecrets is off")
    else:
        if not owner:
            fail("mxtl-owner ExternalSecret not rendered")
        ann = owner["metadata"].get("annotations", {})
        hooks = {h.strip() for h in ann.get("helm.sh/hook", "").split(",")}
        if not {"pre-install", "pre-upgrade"} <= hooks:
            fail(f"mxtl-owner ExternalSecret hooks are {sorted(hooks)}, need pre-install and pre-upgrade (P-016)")
        weight = int(ann.get("helm.sh/hook-weight", "0"))
        if weight >= job_weight:
            fail(f"mxtl-owner hook weight {weight} is not below the migration Job's {job_weight} (P-016)")
        policy = {p.strip() for p in ann.get("helm.sh/hook-delete-policy", "").split(",") if p.strip()}
        if "before-hook-creation" not in policy or "hook-succeeded" in policy:
            fail(f"mxtl-owner delete policy {sorted(policy)}: need before-hook-creation and not hook-succeeded (P-016)")
        if owner["spec"].get("target", {}).get("creationPolicy") != "Orphan":
            fail("mxtl-owner target.creationPolicy must be Orphan, or recreating the hook deletes the Secret (P-016)")
        for d in docs:   # no other mxtl ExternalSecret may become a hook by accident
            if d.get("kind") == "ExternalSecret" and d["metadata"]["name"] != "mxtl-owner":
                if "helm.sh/hook" in d["metadata"].get("annotations", {}):
                    fail(f"ExternalSecret {d['metadata']['name']} is a hook; only mxtl-owner should be")

    pdb = by.get(("PodDisruptionBudget", "mxtl"))
    if not pdb:
        fail("mxtl PodDisruptionBudget not rendered")
    spec = pdb["spec"]
    if "--pdb" in args:
        key, _, want = args[args.index("--pdb") + 1].partition("=")
        if spec.get(key) != int(want) or len({"minAvailable", "maxUnavailable"} & set(spec)) != 1:
            fail(f"mxtl PDB is {({k: spec[k] for k in spec if k != 'selector'})}, expected {key}={want}")
    deploy = by.get(("Deployment", "mxtl"))
    replicas = deploy["spec"].get("replicas", 1) if deploy else None
    if "minAvailable" in spec and replicas is not None and spec["minAvailable"] >= replicas:
        fail(f"mxtl PDB minAvailable {spec['minAvailable']} >= replicas {replicas}: no node could ever be drained")

    want_hold = args[args.index("--dr-site-hold") + 1] if "--dr-site-hold" in args else "false"
    if want_hold not in ("true", "false"):
        fail(f"--dr-site-hold must be true or false, got {want_hold!r}")
    if not deploy:
        fail("mxtl Deployment not rendered")
    containers = [c for c in deploy["spec"]["template"]["spec"]["containers"] if c.get("name") == "mxtl"]
    if not containers:
        fail("mxtl container not rendered in Deployment/mxtl")
    holds = [e for e in containers[0].get("env", []) if e.get("name") == "MXTL_DR_SITE_HOLD_ON_START"]
    if len(holds) != 1:
        fail(f"MXTL_DR_SITE_HOLD_ON_START set {len(holds)} times in the mxtl container, expected once (M38)")
    hold = holds[0].get("value")
    if hold != want_hold:
        fail(f"MXTL_DR_SITE_HOLD_ON_START is {hold!r}, expected {want_hold!r} (M38: primary sites false, DR site true)")

    if "--show" in args:
        def hook(d):
            a = d["metadata"].get("annotations", {})
            return (f"hook={a.get('helm.sh/hook', '-')} weight={a.get('helm.sh/hook-weight', '0')} "
                    f"delete={a.get('helm.sh/hook-delete-policy', '-')}")
        if owner:
            print(f"  render  ExternalSecret/mxtl-owner  {hook(owner)} "
                  f"creationPolicy={owner['spec'].get('target', {}).get('creationPolicy', 'Owner')}")
        print(f"  render  Job/{jobs[0]['metadata']['name']}  {hook(jobs[0])}")
        print(f"  render  PodDisruptionBudget/mxtl  "
              f"{' '.join(f'{k}={v}' for k, v in spec.items() if k != 'selector')}  (Deployment replicas {replicas})")
        print(f"  render  Deployment/mxtl  MXTL_DR_SITE_HOLD_ON_START={hold}")
    print(f"check_chart_render: OK {path} (PDB {({k: spec[k] for k in spec if k != 'selector'})}, "
          f"owner ExternalSecret {'hook' if owner else 'absent'}, DR site hold {hold})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
