import ast
import hashlib
import os
from typing import Any

PROTECTED_EXACT = {"config.py", "boot.py"}
PROTECTED_DIRS = {"files", "__pycache__", "ota_staging", "ota_backup"}


def read_app_version(src_dir: str) -> str:
    version_file = os.path.join(src_dir, "version.py")
    try:
        tree = ast.parse(open(version_file, "r", encoding="utf-8").read())
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == "APP_VERSION":
                        if isinstance(node.value, ast.Constant) and isinstance(
                            node.value.value, str
                        ):
                            return node.value.value
    except Exception:
        pass
    return "0.0.0"


def build_manifest(src_dir: str, base_url: str | None = None) -> dict[str, Any]:
    """Scan `src_dir` and build a SHA-256 OTA manifest excluding secrets/state."""
    if not os.path.isdir(src_dir):
        raise FileNotFoundError(f"OTA source directory not found: {src_dir}")

    entries: list[dict[str, Any]] = []
    for root, dirs, files in os.walk(src_dir):
        dirs[:] = sorted(d for d in dirs if d not in PROTECTED_DIRS)
        for filename in sorted(files):
            if not filename.endswith(".py"):
                continue
            full_path = os.path.join(root, filename)
            rel_path = os.path.relpath(full_path, src_dir).replace(os.sep, "/")
            if rel_path in PROTECTED_EXACT:
                continue
            data = open(full_path, "rb").read()
            entries.append(
                {
                    "path": rel_path,
                    "size": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
            )

    manifest: dict[str, Any] = {
        "version": read_app_version(src_dir),
        "files": entries,
    }
    if base_url:
        manifest["base_url"] = base_url.rstrip("/")
    return manifest


def resolve_safe_bundle_file(src_dir: str, rel_path: str) -> str | None:
    if not rel_path or rel_path.startswith("/") or "\\" in rel_path:
        return None
    parts = rel_path.split("/")
    if any(p in ("", ".", "..") or p in PROTECTED_DIRS for p in parts):
        return None
    if rel_path in PROTECTED_EXACT or not rel_path.endswith(".py"):
        return None
    full_path = os.path.abspath(os.path.join(src_dir, *parts))
    src_root = os.path.abspath(src_dir)
    if not full_path.startswith(src_root + os.sep):
        return None
    if not os.path.isfile(full_path):
        return None
    return full_path
