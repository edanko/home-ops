import base64
import re
from pathlib import Path

import addons
import makejinja
import validate


def read_file(file_path: str) -> str:
    try:
        content = Path(file_path).read_text().strip()
    except FileNotFoundError:
        raise FileNotFoundError(f"File not found: {file_path}") from None
    if not content:
        raise ValueError(f"{file_path} is empty")
    return content


def _age_key(kind: str, pattern: str) -> str:
    match = re.search(pattern, read_file("age.key"))
    if not match:
        raise ValueError(f"Could not find the {kind} key in age.key")
    return match.group(1)


# Both patterns also match the post-quantum form: age1pq1... and
# AGE-SECRET-KEY-PQ-1...
def age_public_key() -> str:
    return _age_key("public", r"# public key: (age1\w+)")


def age_private_key() -> str:
    return _age_key("private", r"(AGE-SECRET-KEY-(?:PQ-)?1\w+)")


def b64encode(value: str) -> str:
    return base64.b64encode(value.encode()).decode()


class Plugin(makejinja.plugin.Plugin):
    def __init__(self, data: makejinja.plugin.Data) -> None:
        self.apps = data["addon_apps"]
        self.addon_names = set(data["addons"])
        self.addons = [
            validate.ADDONS[name] for name, addon in data["addons"].items() if addon["enabled"]
        ]

    # False for a path in an app that its add-on skips: makejinja takes the
    # config/ directory of an add-on as one input.
    def rendered(self, path: Path) -> bool:
        if not path.is_relative_to(addons.ADDONS_DIR):
            return True
        # <name>/config/kubernetes/apps/<namespace>/<app>/...
        parts = path.relative_to(addons.ADDONS_DIR).parts
        if len(parts) >= 6 and parts[5] not in self.apps.get(parts[4], []):
            return False
        # The cloudflare add-on's token Secrets come from Bitwarden through an
        # ExternalSecret instead when the external-secrets add-on is enabled.
        if path.is_relative_to(addons.config_dir("cloudflare")):
            if "external-secrets" in self.addon_names:
                return path.name != "secret.sops.yaml.j2"
            return path.name != "externalsecret.yaml.j2"
        return True

    def path_filters(self) -> makejinja.plugin.PathFilters:
        return [self.rendered]

    def filters(self) -> makejinja.plugin.Filters:
        return [b64encode]

    def functions(self) -> makejinja.plugin.Functions:
        return [
            age_public_key,
            age_private_key,
            read_file,
            *(function for addon in self.addons for function in addon.functions),
        ]
