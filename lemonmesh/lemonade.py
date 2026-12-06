"""Facts about loaded models, read from Lemonade's /health response.

Lemonade 2026.50.5 reports, for each entry in ``all_models_loaded``, the recipe options
(``ctx_size``, ``llamacpp_args``) and the exact ``launch_command``. Those tell the gateway the
real context window and llama.cpp slot count *before* any request overflows them.
"""
import shlex

# Measured on Lemonade 2026.50.5 (artifacts/busy-health-*.json): while generating, a loaded model
# reports backend_health="busy", status="in_use". Busy means "serving", not "unavailable";
# LemonMesh enforces concurrency itself, so both states are routable.
ROUTABLE_HEALTH = ("ready", "busy")


def _flag(args, *names):
    if isinstance(args, str):
        try:
            args = shlex.split(args, posix=False)
        except ValueError:
            return None
    if not isinstance(args, list):
        return None
    for index, token in enumerate(args):
        if not isinstance(token, str):
            continue
        for name in names:
            if token == name and index + 1 < len(args):
                value = args[index + 1]
            elif token.startswith(name + "="):
                value = token.split("=", 1)[1]
            else:
                continue
            try:
                number = int(value)
            except (TypeError, ValueError):
                return None
            return number if number > 0 else None
    return None


def model_facts(entry):
    """Return {ctx_size, parallel, device} for one ``all_models_loaded`` entry (values may be None)."""
    if not isinstance(entry, dict):
        return {"ctx_size": None, "parallel": None, "device": None, "window": None}
    options = entry.get("recipe_options") if isinstance(entry.get("recipe_options"), dict) else {}
    ctx = options.get("ctx_size")
    if not (isinstance(ctx, int) and not isinstance(ctx, bool) and ctx > 0):
        ctx = _flag(entry.get("launch_command"), "--ctx-size", "-c")
    parallel = _flag(options.get("llamacpp_args"), "--parallel", "-np") or _flag(entry.get("launch_command"), "--parallel", "-np")
    device = entry.get("device") if isinstance(entry.get("device"), str) else options.get("llamacpp_backend")
    # llama.cpp splits the context across slots unless the KV cache is unified: with --parallel 2
    # and ctx_size 4096 each request gets 2048 (measured: artifacts/mesh-final-2026-12-06.json).
    window = ctx
    if ctx and parallel and parallel > 1 and not _unified_kv(options.get("llamacpp_args"), entry.get("launch_command")):
        window = ctx // parallel
    return {"ctx_size": ctx, "parallel": parallel, "device": device if isinstance(device, str) else None,
            "window": window}


def _unified_kv(*sources):
    for args in sources:
        tokens = args.split() if isinstance(args, str) else args if isinstance(args, list) else []
        if any(t in ("--kv-unified", "-kvu") for t in tokens if isinstance(t, str)):
            return True
    return False


def ready_entries(health):
    """Yield (model_name, entry) for models that are loaded, alive and ready or busy."""
    loaded = health.get("all_models_loaded") if isinstance(health, dict) else None
    if not isinstance(loaded, list):
        raise ValueError("Missing model readiness data")
    for entry in loaded:
        if (isinstance(entry, dict) and isinstance(entry.get("model_name"), str) and entry.get("loaded") is True
                and entry.get("backend_alive") is True and entry.get("backend_health") in ROUTABLE_HEALTH):
            yield entry["model_name"], entry
