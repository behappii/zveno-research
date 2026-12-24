"""Prepare the key variant once in a disposable export, before Bun starts."""
import argparse
import difflib
import hashlib
import json
from pathlib import Path


def digest(data):
    return hashlib.sha256(data).hexdigest()


parser = argparse.ArgumentParser()
parser.add_argument("keys", choices=["common", "split"])
keys = parser.parse_args().keys
root = Path("vendor/zveno")
path = root / "modules/cms/src/locks.ts"
before = path.read_bytes()
if digest(before) != "4f46af284484ad1635488c93937708e3e1e80dfba8ca315cf38ca1e7d6f9c51c":
    raise SystemExit("unexpected locks.ts revision")
expression = b"""CASE WHEN current_schema() = 'public' THEN ${publicKey}
        ELSE hashtextextended(current_schema()::text, ${publicKey})
      END"""
if before.count(expression) != 1:
    raise SystemExit("unexpected lock expression")
if keys == "common":
    if (root / ".git").exists() or Path(".git").exists() or path.resolve() != Path.cwd() / path:
        raise SystemExit("use a disposable export without Git or symlinks")
    path.write_bytes(before.replace(expression, b"${publicKey}"))
after = path.read_bytes()
patch = "".join(difflib.unified_diff(
    before.decode().splitlines(True), after.decode().splitlines(True),
    "a/modules/cms/src/locks.ts", "b/modules/cms/src/locks.ts",
))
print(json.dumps(dict(keys=keys, before_sha256=digest(before), after_sha256=digest(after),
                      patch_sha256=digest(patch.encode()), patch=patch)))
