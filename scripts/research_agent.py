"""Manage only this checkout's per-user macOS history collector."""

import argparse
import os
import plistlib
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parents[1]
LABEL = "io.github.Yamamoto789.monitor.research"
APP = Path.home() / "Library/Application Support/Macro Monitor"
PLIST = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")


def configuration(root: Path, python: str, node: str) -> dict:
    return {
        "Label": LABEL,
        "ProgramArguments": [python, "-B", str(root / "scripts/collect_research.py"), "--scheduled"],
        "EnvironmentVariables": {"PATH": f"{Path(node).parent}:/usr/bin:/bin:/usr/sbin:/sbin"},
        "RunAtLoad": True,
        "StartCalendarInterval": [{"Minute": m} for m in range(2, 60, 5)],
        "ProcessType": "Background",
        "Umask": 0o077,
        "StandardErrorPath": str(Path.home() / "Library/Logs" / (LABEL + ".log")),
    }


def prepare(root: Path, app: Path) -> None:
    """Install a private runtime outside Desktop. Never re-seed an existing archive."""
    app.mkdir(parents=True, mode=0o700, exist_ok=True)
    marker = app / "source.txt"
    if marker.exists():
        if marker.read_text() != str(root):
            raise SystemExit("Another checkout owns this collector")
    elif any(app.iterdir()):
        raise SystemExit("Refusing to overwrite an unrelated Application Support directory")
    else:
        marker.write_text(str(root))
    data = app / "runtime"
    data.mkdir(mode=0o700, exist_ok=True)
    local = root / "runtime"
    local.mkdir(exist_ok=True)
    link = local / "research-agent"
    if link.is_symlink() and link.resolve() != data.resolve() or link.exists() and not link.is_symlink():
        raise SystemExit("Unexpected research archive location")
    files = [*root.glob("src/**/*.py"), *root.glob("config/**/*.json")]
    files += [
        root / path
        for path in (
            "scripts/__init__.py",
            "scripts/build_market.py",
            "scripts/sync_spx.py",
            "scripts/collect_research.py",
            "scripts/evaluate_models.py",
            "scripts/price_chain.cjs",
            "docs/options.js",
            "docs/greeks.js",
        )
    ]
    for source in files:
        dest = app / source.relative_to(root)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if source.is_symlink():
            raise ValueError("Unexpected symlink in collector source")
        if not dest.exists() or dest.read_bytes() != source.read_bytes():
            with NamedTemporaryFile(dir=dest.parent, delete=False) as tmp:
                tmp.write(source.read_bytes())
            Path(tmp.name).replace(dest)
    original, target = local / "research.sqlite3", data / "research.sqlite3"
    if not link.is_symlink():
        if target.exists() and original.exists():
            raise SystemExit("Two independent research archives found, refusing to merge")
        if original.exists():
            with NamedTemporaryFile(dir=data, delete=False) as temp:
                snapshot = Path(temp.name)
            with (
                closing(sqlite3.connect(original.as_uri() + "?mode=ro", uri=True)) as src,
                closing(sqlite3.connect(snapshot)) as dst,
            ):
                src.backup(dst)
                if dst.execute("PRAGMA quick_check").fetchone() != ("ok",):
                    raise ValueError("Archive copy failed verification")
            snapshot.replace(target)
        link.symlink_to(data, target_is_directory=True)


def manage(action: str) -> None:
    if sys.platform != "darwin":
        raise SystemExit("LaunchAgent requires macOS")
    domain = f"gui/{os.getuid()}"
    service = f"{domain}/{LABEL}"
    if action == "status":
        raise SystemExit(subprocess.call(["launchctl", "print", service]))
    loaded = (
        subprocess.call(["launchctl", "print", service], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        == 0
    )
    if PLIST.exists():
        previous = plistlib.loads(PLIST.read_bytes())
        if previous.get("Label") != LABEL or str(APP / "scripts/collect_research.py") not in previous.get(
            "ProgramArguments", []
        ):
            raise SystemExit("A different installation owns this LaunchAgent")
    elif loaded:
        raise SystemExit("A different service already uses this label")
    if action == "uninstall":
        if loaded:
            subprocess.run(["launchctl", "bootout", service], check=True)
        PLIST.unlink(missing_ok=True)
        print("已停用自動收集，所有歷史資料均保留。")
        return
    node = shutil.which("node")
    if not node or int(subprocess.check_output([node, "-p", "process.versions.node.split('.')[0]"])) < 18:
        raise SystemExit("Node.js 18+ required")
    prepare(ROOT, APP)
    config = plistlib.dumps(configuration(APP, sys.executable, node))
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    if not PLIST.exists() or PLIST.read_bytes() != config:
        with NamedTemporaryFile(dir=PLIST.parent, delete=False) as output:
            output.write(config)
        Path(output.name).replace(PLIST)
        if loaded:
            subprocess.run(["launchctl", "bootout", service], check=True)
            loaded = False
    if not loaded:
        subprocess.run(["launchctl", "bootstrap", domain, str(PLIST)], check=True)
    print("已啟用", service, PLIST)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["install", "status", "uninstall"])
    manage(parser.parse_args().action)
