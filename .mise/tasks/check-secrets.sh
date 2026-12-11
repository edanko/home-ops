#!/usr/bin/env bash
#MISE hide=true
#USAGE arg "<file>" var=#true help="Files to scan for secrets"
set -euo pipefail

# Complements check-sops: that one only inspects *.sops.* files, so a token
# pasted into a document, a script or a plain Secret would pass unnoticed.
# Every pattern below is a shape this cluster actually uses; placeholders such
# as <value>, ${VAR}, #{ expr }# and "changeme" are ignored on purpose.

# Paths that must never be committed, even when force-added.
sensitive='(^|/)(cluster\.toml|kubeconfig(\.[^/]*)?|flux-webhook-token\.txt|age\.key|deploy\.key)$|(^|/)talos/rendered/|(^|/)\.private/'

# Tool output that is generated or vendored, not hand-written.
skip='(^|/)(\.git/|node_modules/|\.mise/locks/)'

# A line carrying one of these is a placeholder, not a credential.
placeholder='<[A-Za-z_]|\$\{|#\{|[Ee]xample|CHANGEME|changeme|[Rr]edacted|placeholder|xxxx|\.\.\.|\*\*\*'

patterns=(
    'AGE-SECRET-KEY-1[A-Z0-9]{10,}'
    '-----BEGIN [A-Z ]*PRIVATE KEY-----'
    'tt_inv_2_[A-Za-z0-9_+-]{40,}'
    '0\.[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\.[A-Za-z0-9+/=]{20,}'
)

rc=0
for f in "$@"; do
    [[ -f $f ]] || continue                       # deleted file in the commit
    [[ $f =~ $skip ]] && continue
    if [[ $f =~ $sensitive ]]; then
        mise run //:log error "Refusing to commit a sensitive path" file "$f"
        rc=1
        continue
    fi
    grep -Iq . "$f" 2>/dev/null || continue       # binary

    hit=""
    for p in "${patterns[@]}"; do
        hit=$(grep -nEv -e "$placeholder" "$f" | grep -nE -e "$p" | head -1 || true)
        [[ -n $hit ]] && break
    done
    # Long random-looking values assigned to a credential-ish key.
    [[ -z $hit ]] && hit=$(grep -nEv -e "$placeholder" "$f" |
        grep -inE -e '(api[_-]?key|secret|token|password|passwd|access[_-]?key)["'"'"']?[[:space:]]*[:=][[:space:]]*["'"'"']?[A-Za-z0-9_+/-]{24,}' |
        head -1 || true)

    if [[ -n $hit ]]; then
        mise run //:log error "Possible secret" file "$f" detail "${hit:0:120}"
        rc=1
    fi
done
exit "$rc"
