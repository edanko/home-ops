# Ansible: Towonel hub on the VPS

Manages `edge-spb`, the public VPS that runs the Towonel hub and edge
(`tunnel.oort.eu.org`). The in-cluster agent is the `towonel` add-on.

```sh
mise exec -- ansible-galaxy collection install -r ansible/requirements.yml
mise exec -- ansible-playbook ansible/playbooks/vps.yaml --check --diff   # dry run
mise exec -- ansible-playbook ansible/playbooks/vps.yaml                 # apply
```

`edge-spb` needs passwordless sudo for its SSH user.

The first apply removes any previous Towonel container, volume and images
(`towonel_hub_stale_state`), then installs the systemd unit. Later applies
keep the data volume.

## After the first apply

1. Create the invite (prints the token once):

    ```sh
    ssh edge-spb sudo docker exec -e TOWONEL_HUB_OPERATOR_API_KEY_PATH=/data/operator.key towonel \
      towonel invite create --name home-ops \
      --hostnames 'oort.eu.org,*.oort.eu.org,external.oort.eu.org'
    ```

2. Store the token in Bitwarden Secrets Manager as `TOWONEL_INVITE_TOKEN`.
3. Back up `/var/lib/docker/volumes/towonel-data/_data`: `invite_hash.key`
   and `operator.key` identify the hub. Losing them invalidates every invite.

## Granting another hostname

The hub only serves SNI patterns on the invite. Add the pattern to
`towonel_hub_invite_hostnames`, then on the VPS:

```sh
sudo docker exec -e TOWONEL_HUB_OPERATOR_API_KEY_PATH=/data/operator.key towonel \
  towonel invite add-hostnames --id <invite-id> --hostnames '<pattern>'
```

Then add it to `[addons.towonel].hostnames` in `cluster.toml`, re-render, and
restart the agent: the agent publishes its SNI list only at session start.
