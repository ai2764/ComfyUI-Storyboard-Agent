"""Opt-in LM Studio model release between authoring and rendering."""
import json
import os
import urllib.request

try:
    from .contract import llm_config
except ImportError:
    from contract import llm_config


class UnloadError(RuntimeError):
    pass


def unload_enabled(config):
    flag = config.get("unload_before_generation", False)
    if type(flag) is not bool:
        raise ValueError("Unload LLM before video generation must be a boolean.")
    return flag


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _targets(models, names):
    instances = {}
    for model in models:
        instances.setdefault(model["key"], []).extend(i["id"] for i in model["loaded_instances"])
    loaded = {item for ids in instances.values() for item in ids}
    targets = set()
    for name in names:
        if name in loaded:
            targets.add(name)
        elif name in instances:
            ids = instances[name]
            if len(ids) > 1:
                raise ValueError(f"Multiple instances of {name}. Specify the loaded instance ID.")
            targets.update(ids)
        elif loaded:
            raise ValueError(f"Cannot identify {name} in LM Studio. Check the configured model IDs.")
    return sorted(targets)


def unload_llm(config, progress):
    try:
        cfg = llm_config(config["base_url"], config.get("text_model", ""),
                         config.get("vision_model", ""), config.get("api_key_env", ""))
        endpoint = cfg["base_url"].removesuffix("/v1") + "/api/v1/models"
        names = {cfg[k].strip() for k in ("vision_model", "text_model")} - {""}
        if not names:
            raise ValueError("Set the model IDs in Model connection.")
        headers = {"Content-Type": "application/json"}
        token = os.environ.get(cfg["api_key_env"]) if cfg["api_key_env"] else None
        if token:
            headers["Authorization"] = "Bearer " + token
        opener = urllib.request.build_opener(_NoRedirect())

        def call(url, body=None):
            data = json.dumps(body).encode() if body else None
            request = urllib.request.Request(url, data=data, headers=headers)
            with opener.open(request, timeout=30) as response:
                return json.load(response)

        progress("Checking loaded models in LM Studio")
        models = call(endpoint)["models"]
        if not isinstance(models, list):
            raise ValueError("Invalid LM Studio model list.")
        for instance in _targets(models, names):
            progress(f"Unloading {instance} before video generation")
            result = call(endpoint + "/unload", {"instance_id": instance})
            if result.get("instance_id") != instance:
                raise ValueError(f"Unload not confirmed for {instance}.")
    except Exception as error:
        raise UnloadError(f"LM Studio unload failed. Check the native API or disable unloading in Model connection. {error}") from error
