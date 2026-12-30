# Talos nodes in Terraform (config and OS image)

`proxmox-talos` manages each Talos node with `talos_machine` (Talos provider
0.12.0). It sends the machine config, like `talos_machine_configuration_apply`
did before, and it also owns the installed OS image. An OS upgrade or a new
system extension is now a change in Git and a `make apply`.

- Each node's extensions are listed in `config/vars/homelab.json`
  (`"talos_extensions"`, default none). Image Factory turns the list into a
  schematic, and the node's image is
  `factory.talos.dev/installer/<schematic>:<talos_os_version>`
  (`proxmox-talos/talos-images.tf`).
- `talos_os_version` is the installed Talos version. `talos_version` stays the
  machine config contract: changing it regenerates every node's config, so it
  is a separate, deliberate step.
- Kubernetes is not managed by this. `kubernetes_version` still only feeds the
  generated config; upgrade Kubernetes with `talosctl upgrade-k8s` as before.

| Node | Extensions | Schematic |
|---|---|---|
| talos-worker-00 | none | `376567988ad3…` (stock image) |
| talos-worker-02 | `siderolabs/amdgpu` | `74b14c6bce8d…` |
| talos-worker-06 | none | `376567988ad3…` (stock image) |

## How `make apply` keeps one node down at a time

`make apply` runs `scripts/talos/apply.sh`. It saves the plan, works out what
`talos_machine` would do to each node, and applies exactly that plan.

1. **Which nodes reboot.** A node reboots when its image changes (provider:
   any change of `image` upgrades) or when a config change needs a reboot
   (Talos' own `apply-config --dry-run --mode=auto` says so). For a node being
   taken over for the first time, the provider upgrades only if the running
   Talos version or Image Factory schematic differs from `image`; the script
   reads both from the node and compares.
2. **At most one.** If more than one node would reboot, it stops before
   applying. A destroy or replace of a `talos_machine` also stops it
   (`prevent_destroy` blocks it in Terraform too).
3. **Healthy first.** Before a reboot it checks that every node is Ready,
   etcd has all 3 members answering, and every Mayastor volume is Online. It
   saves the Terraform state and an etcd snapshot to `~/homelab-backups`.
4. **Healthy after.** It applies with `-parallelism=1`, then waits for the node
   to be Ready, etcd to have 3 members again, and every volume to be Online.
   The next node needs its own `make apply`, which checks everything again.

Talos below v1.13 cordons and drains a node itself during an upgrade, so the
provider's own drain is off (`drain_on_upgrade = false`). Revisit after the
Talos upgrade.

`make apply-unguarded` is the old plain `terraform apply`, for emergencies when
kubectl or talosctl can't reach the cluster. It has none of these checks.

## The switch (one-off)

Nothing in the switch restarts a node: the old resources leave state with
`removed { destroy = false }`, and `talos_machine` is created for each node
with the image it already runs and the config it already has. The script
proves both before applying, and stops if either differs.

Needs Terraform 1.7 or newer (`terraform version`), talosctl and kubectl
pointed at the cluster, and every Mayastor volume Online.

1. **Backup.** From `proxmox-talos`:

   ```sh
   mkdir -p ~/homelab-backups
   make prep
   terraform state pull > ~/homelab-backups/tfstate-before-talos-machine.json
   ```

   The state holds secrets: keep it out of the repo folder.

2. **Check the running images.** The schematic of each node must match the
   table above (`talos-worker-02` after its manual amdgpu upgrade):

   ```sh
   for n in talos-worker-00 talos-worker-02 talos-worker-06; do
     ip=$(kubectl get node $n -o jsonpath='{.status.addresses[?(@.type=="InternalIP")].address}')
     echo "$n $(kubectl get node $n -o jsonpath='{.status.nodeInfo.osImage}')"
     talosctl -e $ip -n $ip get extensions | grep -E 'schematic|amdgpu'
   done
   ```

3. **Plan.** `make plan` should show only:
   - 3 `talos_image_factory_schematic.node` to create,
   - 3 `talos_machine.controller` to create,
   - 3 `talos_machine_configuration_apply.controller` to be removed from state
     (not destroyed),

   and no change to the Proxmox VMs or `talos_machine_bootstrap`.

4. **Apply.** `make apply`. It first offers to create the 3 schematics (only a
   call to factory.talos.dev), plans again, and then prints for every node
   `create, takes over the node as it runs … no restart` and `machine config
   unchanged`. If any node says `UPGRADES` or `REBOOTS`, answer anything but
   `yes`, and paste the output.

5. **Check.** `make plan` again shows no changes.

### Way back

The nodes are never changed by the switch, so going back is state only:

1. Revert the PR (provider back to 0.11.0, `talos_machine_configuration_apply`
   back).
2. `make prep`, then put the old state back:

   ```sh
   terraform state push -force ~/homelab-backups/tfstate-before-talos-machine.json
   ```

   `-force` is needed because the saved state has a lower serial.
3. `make plan` shows the 3 config updates you know (or nothing).

## Later changes

- **Add or remove an extension on one node:** edit its `talos_extensions`, PR,
  `make apply`. The script creates the new schematic first, then reboots that
  one node.
- **Talos upgrade:** bump `talos_os_version`. All three images change, so a
  plain `make apply` stops ("restarts 3 nodes"). Roll it through one node at a
  time; each run waits until the cluster is whole before it returns:

  ```sh
  make apply TALOS_NODE=talos-worker-06
  make apply TALOS_NODE=talos-worker-02
  make apply TALOS_NODE=talos-worker-00
  make apply   # the rest of the plan, nothing left to reboot
  ```

- Before bumping the provider, read its changelog: `talos_machine` is new and
  its upgrade logic changes between releases. The version is pinned exactly.
