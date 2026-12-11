---
name: create-addon
description: Use when adding a feature that is not just an app — it needs its own add-on entry in cluster.toml, templates conditionals, global resources, or optional install (like towonel or external-secrets)
---

# Create an add-on

Add-ons are opt-in features wired through `cluster.toml`. The framework lives
in `template/scripts/addons.py`; read the two real examples first:

| Add-on                              | Shows                                                   |
| ----------------------------------- | ------------------------------------------------------- |
| `template/addons/towonel/`          | required fields, a template function, conditional files |
| `template/addons/external-secrets/` | apps in a namespace it owns, cross-add-on dependency    |
| `template/addons/cloudflare/`       | optional token, `skipped_apps`, issuer                  |

## Rules the framework enforces

- Directory name: `[a-z0-9]+(-[a-z0-9]+)*` (it becomes a `cluster.toml` table
  with `-` → `_`).
- Every namespace an add-on contributes apps to **must already exist** in
  `template/config/kubernetes/apps/<ns>/` (it needs a `kustomization.yaml*`).
- An app path may belong to only one owner (core or a single add-on).
- `requires = ("other-addon",)` and `conflicts = (...)` are validated against
  what is enabled in `cluster.toml`.

## Step 1 — `addon.py`

```python
from typing import Annotated, Self

from addons import Addon
from pydantic import StringConstraints, model_validator


class Widget(Addon):
    # Add-ons this one cannot work without.
    requires = ("external-secrets",)

    # Template globals, available while the add-on is enabled.
    functions = (widget_url,)

    # Fields become [addons.widget] in cluster.toml.
    hostname: Annotated[str, StringConstraints(pattern=HOSTNAME_PATTERN)] = ""
    tag: str = "1.0.0"          # pin it; add a renovate comment

    @model_validator(mode="after")
    def check(self) -> Self:
        if self.enabled and not self.hostname:
            raise ValueError("hostname is required when the add-on is enabled")
        return self

    # Files/apps to skip for this config.
    def skipped_apps(self, config) -> set[str]:
        return set()

    # Whole-config checks (other add-ons, gateways, ...).
    def check_config(self, config) -> None:
        if config.gateways.external is None:
            raise ValueError("widget requires gateways.external")
```

`enabled` already exists on the base class; `cluster.toml` gets
`[addons.widget] enabled = true`.

## Step 2 — config tree

Mirror `kubernetes/apps` under `template/addons/<name>/config/`:

```
config/kubernetes/apps/<ns>/<app>/
├── ks.yaml.j2
└── app/{kustomization,helmrelease}.yaml.j2
```

Templates use `#{ expr }#` for values and `#% if … %#` / `#% endfor %#` for
logic; `${VAR}` and `{{ .Release.Namespace }}` are left for Flux/Helm. Guard
optional files in the app's `kustomization.yaml.j2` with the add-on set:

```jinja
  #% if 'external-secrets' in addons %#
  - ./externalsecret.yaml
  #% else %#
  - ./secret.sops.yaml
  #% endif %#
```

The namespace's core `kustomization.yaml.j2` renders add-on apps through the
`addon_apps` loop — do not list them by hand.

## Step 3 — make it configurable

- Add a documented `[addons.<name>]` block to `cluster.sample.toml`.
- Enable it in `cluster.toml`, then regenerate the JSON schema and re-render:

```sh
mise run template:schema
mise run configure
uv run --locked pytest template/scripts/ -q
```

## Step 4 — verify the dependency graph

```sh
uv run --quiet --locked --no-dev template/scripts/validate.py cluster.toml \
  | jq '{addon_apps, cluster_issuer, gateway_services}'
```

Then commit through the hooks: `mise exec -- git commit`.

## Common mistakes

- **Namespace not present in `template/config`** — discovery raises
  `add-on '<name>': template/config has no namespace '<ns>'`.
- **App path collision with core** — discovery refuses a second owner.
- **`requires` on a disabled add-on** — validation fails with a clear message;
  either enable it or make the dependency conditional.
- **Forgetting `mise run template:schema`** — the schema test fails.
- **Rendering files conditionally at the file level** — makejinja renders every
  file in the tree; put the condition _inside_ the file (or a `skipped_apps`
  entry), not around the filename.
