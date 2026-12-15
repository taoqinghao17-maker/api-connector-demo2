"""Keep the running artifact, source scope and visible dataset independent."""
import ast
import hashlib
import json
from functools import lru_cache
from pathlib import Path

from .configuration import normalize_configuration


def digest(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


@lru_cache(maxsize=1)
def sdk_build():
    package = Path(__file__).resolve().parents[1]
    paths = sorted((package / "sdk").glob("*.py")) + [
        package / "runtime" / name for name in ("source_worker.py", "source_runner.py", "executor.py")
    ] + [package / "destinations/sqlite.py", package / "web/configuration.py"]
    return digest([hashlib.sha256(path.read_bytes()).hexdigest() for path in paths])


def validation_key(studio):
    settings = studio.settings
    return digest([settings["revision"], settings["code"], settings["configuration"],
                   settings.get("dependencies"), settings["batch_size"], sdk_build()])


def data_binding(publication, values=None):
    """Compare the actual read contract. Comments and write batches are not data identity."""
    params = publication.get("parameters", {})
    raw = publication["configuration"] if values is None else values
    config = normalize_configuration(params, raw)
    stable_scope = {k: v for k, v in config.items() if k.lower() in {
        "account", "account_id", "tenant", "tenant_id", "organization_id", "org_id", "shop_id"
    } and params.get(k, {}).get("type") != "secret"}
    # Without an explicit upstream account, a new credential could name another account.
    scope = {key: value for key, value in config.items() if not (
        stable_scope and params.get(key, {}).get("type") == "secret"
    )}
    try:
        logic = ast.dump(ast.parse(publication["code"]), include_attributes=False)
    except (ValueError, SyntaxError, RecursionError):
        logic = publication["code"]
    return {
        "scope": digest(scope),
        "layout": digest([logic, publication["tables"], (publication.get("dependencies") or {}).get("id")]),
    }


def binding_for(publication):
    if "binding" not in publication:
        publication["binding"] = data_binding(publication)
    return publication["binding"]


def plan(table, publication):
    """Return a stable target for retries; the visible pointer moves only on success."""
    new = binding_for(publication)
    old = table.get("data_binding", new)
    mismatch = table.get("legacy_scope_unknown") or old["scope"] != new["scope"]
    approved = table.get("approved_revision") == publication["revision"]
    needs_confirmation = bool(mismatch and not approved)
    rebuild = approved or old != new or bool(table.get("legacy_scope_unknown"))
    visible = table.get("generation", table["revision"])
    generation = (table.get("pending_generation") if approved else publication["revision"]) if rebuild else visible
    return generation, needs_confirmation, rebuild
