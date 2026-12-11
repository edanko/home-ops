# Agent skills

Harness-agnostic task instructions, in the layout used by
[bjw-s-labs/home-ops](https://github.com/bjw-s-labs/home-ops/tree/main/.agents):
`.agents/skills/<name>/SKILL.md` with `name` and `description` frontmatter.

Any agent that discovers `SKILL.md` files (Claude Code, Codex, DSH, …) can load
them. `AGENTS.md` remains the entry point and rules; these files are the
step-by-step procedures.

| Skill               | Use when                                                         |
| ------------------- | ---------------------------------------------------------------- |
| `add-app`           | deploying a new application into an existing namespace           |
| `create-addon`      | adding a feature that needs its own namespace/CRDs/global pieces |
| `add-secret`        | an app needs a credential from Bitwarden                         |
| `expose-public-app` | making an app reachable from the internet through the tunnel     |
| `add-node`          | joining another board to the cluster                             |
| `update-q6a-image`  | any OS change on `dragon-q6a` (no talosctl upgrade)              |

Ground rules that apply to every skill here:

- `cluster.toml` is the source of truth; everything under `kubernetes/`,
  `bootstrap/` and `talos/` is **rendered**. Edit the template, never the output.
- Finish with `mise run configure && uv run --locked pytest template/scripts/ -q`
  and commit through `mise exec -- git commit` so the hooks run.
