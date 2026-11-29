#!/usr/bin/env python3
"""Render every Argo CD Application in clusters/homelab/apps the way Argo CD would.

Helm sources -> `helm template` with the pinned chart version and the repo's values files.
Directory sources -> the plain manifests (honouring include / recurse).
Output: one file per Application in --out (default: rendered/). Used by platform-ci.

Usage: scripts/render-apps.py [--out DIR] [--kube-version X.Y.Z] [--dry-run]
"""
import argparse
import fnmatch
import pathlib
import shlex
import subprocess
import sys

import yaml

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
APPS_DIR = REPO_ROOT / "clusters" / "homelab" / "apps"
REPO_URL_SUFFIX = "aznwu/homelab-platform.git"


def is_this_repo(url: str) -> bool:
    return url.rstrip("/").endswith(REPO_URL_SUFFIX)


def value_file(path: str) -> pathlib.Path:
    if not path.startswith("$values/"):
        sys.exit(f"unsupported valueFiles entry (expected $values/...): {path}")
    return REPO_ROOT / path[len("$values/"):]


def render_helm(app_name, src, namespace, kube_version, dry_run):
    helm = src.get("helm", {})
    release = helm.get("releaseName", app_name)
    cmd = ["helm", "template", release]
    if "chart" in src:
        cmd += [src["chart"], "--repo", src["repoURL"], "--version", str(src["targetRevision"])]
    elif is_this_repo(src["repoURL"]):
        cmd += [str(REPO_ROOT / src["path"])]
    else:
        sys.exit(f"{app_name}: helm source from another git repo is not supported")
    cmd += ["--namespace", namespace, "--kube-version", kube_version, "--include-crds"]
    for vf in helm.get("valueFiles", []):
        f = value_file(vf)
        if not f.is_file():
            sys.exit(f"{app_name}: values file not found: {f}")
        cmd += ["--values", str(f)]
    if helm.get("valuesObject"):
        sys.exit(f"{app_name}: valuesObject is not supported by this renderer")
    print("  $ " + shlex.join(cmd))
    if dry_run:
        return ""
    return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout


def render_directory(app_name, src):
    if not is_this_repo(src["repoURL"]):
        sys.exit(f"{app_name}: directory source from another repo is not supported")
    base = REPO_ROOT / src["path"]
    d = src.get("directory", {})
    files = base.rglob("*") if d.get("recurse") else base.glob("*")
    files = sorted(p for p in files if p.is_file() and p.suffix in (".yaml", ".yml", ".json"))
    include = d.get("include")
    if include:
        files = [p for p in files if fnmatch.fnmatch(str(p.relative_to(base)), include)]
    if not files:
        sys.exit(f"{app_name}: no manifests matched in {base} (include={include!r})")
    out = []
    for p in files:
        print(f"  + {p.relative_to(REPO_ROOT)}")
        out.append(p.read_text())
    return "\n---\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="rendered")
    ap.add_argument("--kube-version", default="1.35.10")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    out_dir = pathlib.Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    app_files = sorted(APPS_DIR.glob("*.yaml"))
    if not app_files:
        sys.exit(f"no Applications found in {APPS_DIR}")

    for f in app_files:
        app = yaml.safe_load(f.read_text())
        if app.get("kind") != "Application":
            sys.exit(f"{f}: not an Argo CD Application")
        name = app["metadata"]["name"]
        spec = app["spec"]
        namespace = spec["destination"].get("namespace", "default")
        sources = spec.get("sources") or [spec["source"]]
        print(f"== {name}")
        docs = []
        for src in sources:
            if "ref" in src and "path" not in src and "chart" not in src:
                continue  # values-only source
            if "chart" in src or "helm" in src:
                docs.append(render_helm(name, src, namespace, args.kube_version, args.dry_run))
            else:
                docs.append(render_directory(name, src))
        if not args.dry_run:
            (out_dir / f"{name}.yaml").write_text("\n---\n".join(docs))
    print(f"\nRendered {len(app_files)} Applications into {out_dir}/")


if __name__ == "__main__":
    main()
