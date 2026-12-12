"""Stands in for the dsh program where its plugins are concerned; run as a script.

It knows ``--dump-config`` and ``plugin ... add|remove``, and writes what the
real one (0.2.1rc2, with pnpm 11) was seen to write: the profile on the first
run, the lock while it works, a log per operation, and for packages that
cannot be used the words and the leftovers of the real programs. Which
package does what is told by its name (``PACKAGES``). Each ``plugin`` call is
noted in ``calls.json`` beside ``DSH_HOME``.
"""

import json
import os
import sys
import time
from pathlib import Path

OWN = ["@deepseek-ai/dsh-base", "@deepseek-ai/dsh-acp-app"]
OFFICIAL = "@deepseek-ai/dsh-experimental-"
BUNDLE = {"dsh": {"bundle": {"patch": "./cordis.patch.yml"}}}
PACKAGES = {
    "good": {"version": "1.2.3", **BUNDLE},
    "@scope/good": {"version": "0.1.0", **BUNDLE},
    "other": {"version": "2.0.0", **BUNDLE},
    "breaks-dsh": {"version": "1.0.0", **BUNDLE},
    "scripted": {"version": "1.0.0", **BUNDLE},
    "slow": {"version": "1.0.0", **BUNDLE},
    "library": {"version": "1.0.0"},
    "elsewhere": {"version": "1.0.0", "dsh": {"bundle": {"patch": "./p.yml", "platforms": ["aix"]}}},
}
PROFILE = Path(os.environ["DSH_HOME"]) / "profiles" / "acp"
MANIFEST = PROFILE / "package.json"
LOCKFILE = PROFILE / "pnpm-lock.yaml"


def read():
    return json.loads(MANIFEST.read_text("utf-8"))


def write(package):
    MANIFEST.write_text(json.dumps(package, indent=2) + "\n", "utf-8")


def make_profile():
    if not MANIFEST.exists():
        PROFILE.mkdir(parents=True, exist_ok=True)
        write({"name": "dsh-profile-acp", "private": True, "dependencies": {}, "dsh": {"profile": {"bundles": OWN}}})
        for name in ("cordis.yml", "cordis.patch.yml"):
            (PROFILE / name).write_text("# made by dsh\n[]\n", "utf-8")


def dump_config():
    make_profile()
    for name in read()["dsh"]["profile"]["bundles"]:
        installed = PROFILE / "node_modules" / name / "package.json"
        if name in OWN or name.startswith(OFFICIAL):
            print(f"# == {name}\n- id: row")
        elif not installed.exists():
            print(f'dsh: skipping profile bundle {json.dumps(name)}: Error: dsh: cannot resolve it', file=sys.stderr)
        elif name == "breaks-dsh" or json.loads(installed.read_text("utf-8")).get("version") == "8.0.0":
            print("dsh: the composed profile is broken", file=sys.stderr)
            return 1
        elif name != "other":  # (which has nothing to add in this profile)
            print(f"# == {OWN[0]}, patched by {name}\n- id: row")
    return 0


def fail(text):
    print(text, file=sys.stderr)
    return 1


def add(spec):
    package = read()
    kind, _, place = spec.rpartition("file:")
    path = Path(place)
    if path.is_absolute():
        manifest = json.loads((path / "package.json").read_text("utf-8"))
        name, source = manifest["name"], f"{'file' if 'file:' in spec else 'link'}:{path.as_posix()}"
    else:
        scope, _, rest = spec[1:].partition("/") if spec.startswith("@") else ("", "", spec)
        name, _, wanted = rest.partition("@")
        name = f"@{scope}/{name}" if scope else name
        if name == "too-new":
            return fail("dsh: installation rejected: Plugin too-new@1 is incompatible with dsh 0.2.1-rc.2")
        if name not in PACKAGES:
            return fail(f"[ERR_PNPM_FETCH_404] GET {name}: Not Found - 404")
        manifest = {"name": name, **PACKAGES[name]}
        if wanted in ("8", "9"):
            # The first keeps dsh from starting, the other has an install script.
            manifest["version"] = f"{wanted}.0.0"
        source = wanted or f"^{manifest['version']}"
    new = name not in package.setdefault("dependencies", {})
    package["dependencies"][name] = source
    write(package)
    locked = json.loads(LOCKFILE.read_text("utf-8")) if LOCKFILE.exists() else {}
    LOCKFILE.write_text(json.dumps({**locked, name: manifest}), "utf-8")
    if name == "slow":
        (PROFILE.parent / "waiting").write_text("", "utf-8")
        time.sleep(120)
    module = PROFILE / "node_modules" / name
    module.mkdir(parents=True, exist_ok=True)
    (module / "package.json").write_text(json.dumps(manifest), "utf-8")
    if name == "scripted" or manifest["version"] == "9.0.0":
        return fail(f"[ERR_PNPM_IGNORED_BUILDS] Ignored build scripts: {name}")
    if "dsh" not in manifest:
        print(f"dsh: warning: {name} declares no dsh.bundle", file=sys.stderr)
    elif new:
        package["dsh"]["profile"]["bundles"].append(name)
        write(package)
    print(f"dependencies:\n+ {name}")
    return 0


def remove(name):
    package = read()
    if name not in package.get("dependencies", {}):
        return fail(f"[ERR_PNPM_CANNOT_REMOVE_MISSING_DEPS] Cannot remove '{name}'")
    del package["dependencies"][name]
    bundles = package["dsh"]["profile"]["bundles"]
    package["dsh"]["profile"]["bundles"] = [item for item in bundles if item != name]
    write(package)
    return 0


def install():
    """Put every package back as the lockfile has it; not with a file named ``no-install`` beside the home."""
    if (PROFILE.parents[2] / "no-install").exists():
        return fail("[ERR_PNPM_NO_OFFLINE_TARBALL] not in the store")
    for name, manifest in json.loads(LOCKFILE.read_text("utf-8")).items():
        (PROFILE / "node_modules" / name / "package.json").write_text(json.dumps(manifest), "utf-8")
    return 0


def update(name):
    """Put the version that keeps dsh from starting in place, within the range the list has."""
    locked = json.loads(LOCKFILE.read_text("utf-8"))
    locked[name] = {**locked[name], "version": "8.0.0"}
    LOCKFILE.write_text(json.dumps(locked), "utf-8")
    (PROFILE / "node_modules" / name / "package.json").write_text(json.dumps(locked[name]), "utf-8")
    return 0


def plugin(arguments):
    calls = Path(os.environ["DSH_HOME"]).parent / "calls.json"
    seen = json.loads(calls.read_text("utf-8")) if calls.exists() else []
    # Python gives every name in capitals on Windows.
    environment = {name.lower(): value for name, value in os.environ.items() if name.upper().startswith("PNPM_")}
    environment["DSH_HOME"] = os.environ["DSH_HOME"]
    seen.append(
        {"arguments": arguments, "environment": environment, "path": os.environ["PATH"].split(os.pathsep)[0]}
    )
    calls.write_text(json.dumps(seen), "utf-8")
    make_profile()
    lock = PROFILE / "package.json.lock"
    with open(lock, "x", encoding="ascii", newline="") as held:
        held.write(f"{os.getpid()}\n")
    (PROFILE / ".plugin-manager" / "logs" / f"operation-{len(seen):06}").mkdir(parents=True)
    try:
        registry = os.environ.get("pnpm_config_registry")
        if registry and "unreliable" in registry:
            return fail("[ERR_PNPM_META_FETCH_FAIL] fetch failed")
        words = [word for word in arguments if not word.startswith("-")]
        if words[0] == "add":
            return max(add(spec) for spec in words[1:])
        if words[0] == "remove":
            return max(remove(name) for name in words[1:])
        if words[0] == "install":
            return install()
        if words[0] == "update":
            return max(update(name) for name in words[1:])
        return 0
    finally:
        lock.unlink()


if __name__ == "__main__":
    if "--dump-config" in sys.argv:
        sys.exit(dump_config())
    assert sys.argv[1:4] == ["plugin", "--profile", "acp"], sys.argv
    sys.exit(plugin(sys.argv[4:]))
