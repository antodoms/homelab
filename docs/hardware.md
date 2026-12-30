# Server hardware and free capacity

What is in each Proxmox server, which slots and bays are free, and what each
box can take. Use it to plan upgrades (GPU, RAM, disks, network cards).

No IP addresses, serial numbers or MAC addresses go in this file: the repo is
public.

Each fact is marked with where it comes from:

- **[read]**: read from the server itself (dmidecode, lspci, zpool, Proxmox).
- **[spec]**: HP/HPE QuickSpecs for the model. True for the model, not checked on this box.
- **[guess]**: inferred, needs a check.
- **[unknown]**: not known yet. See [Refreshing this page](#refreshing-this-page).

Last updated: 2026-12-30.

## Summary

| | hp-gpu | hp-z-server-a | hp-z-server-b |
|---|---|---|---|
| Model | HPE ProLiant ML350 Gen9 [read] | HP Z440 [read] | HP Z440 [read] |
| CPU | 2x Xeon E5-2682 v4, 64 threads [read] | 1x Xeon E5-2682 v4, 32 threads [read] | 1x Xeon E5-2682 v4, 32 threads [read] |
| RAM installed | ~192 GB (188.7 GiB seen) [read] | ~96 GB (94.2 GiB seen) [read] | ~64 GB (62.7 GiB seen) [read] |
| DIMM slots | 24 (12 per CPU) [spec] | 8 [spec] | 8 [spec] |
| Free DIMM slots | [unknown] | [unknown] | [unknown] |
| RAM max | 768 GB RDIMM / 3 TB LRDIMM [spec] | 256 GB (8x 32 GB RDIMM) [spec] | 256 GB [spec] |
| Boot (`rpool`) | 2x Samsung PM981 256 GB NVMe, mirror, on PCIe cards [read] | same [read] | same [read] |
| Data (`storage`) | 2x 900 GB SAS 10k 2.5", mirror [read] | 2x 1 TB SATA 3.5", mirror [read] | 1x 1 TB SATA 3.5", mirror **DEGRADED** [read] |
| GPU | none (iLO's Matrox G200 only) [read] | AMD RX 470 8 GB, passed to talos-worker-02 [read] | NVIDIA Quadro 400 (display only, too old for compute) [read] |
| Free PCIe slots | 7 of 9 [read] | [unknown] | [unknown] |
| Power | 2x 1400 W, both OK [read] | [unknown] (525 W or 700 W) | [unknown] (525 W or 700 W) |
| Onboard network | 4x 1GbE (HPE 331i) + iLO port [spec] | 1x 1GbE (Intel I218-LM) [spec] | 1x 1GbE (Intel I218-LM) [spec] |
| Proxmox VMs on it | 300 talos-worker-00 + others | 302 talos-worker-02 + others | 303 talos-worker-06 |

All three servers share one unmanaged 1 Gbit switch with the NAS uplink.

## hp-gpu: HPE ProLiant ML350 Gen9

### CPU and memory

- 2x Intel Xeon E5-2682 v4 (16 cores / 32 threads each), 64 threads total [read].
- 188.7 GiB usable, which is about 192 GB installed [read]. Stick sizes and layout [unknown].
- 24 DIMM slots, 12 per CPU, 4 channels per CPU, 3 DIMMs per channel [spec].
- DDR4 RDIMM or LRDIMM, never mixed. Don't mix 2133 and 2400 sticks. Speed
  drops to 2133/1866 with more DIMMs per channel [spec].
- Fill both CPUs evenly: each CPU only reaches the slots on its own side, and
  an uneven split makes one NUMA node bigger than the other.

### PCIe slots

From `dmidecode -t slot` [read], with HPE's lane widths [spec]:

| Slot | CPU | Gen | Lanes (HPE spec) | Use now [read] | Notes |
|---|---|---|---|---|---|
| 1 | 1 | 3 | x8 in x16 connector | Available | GPU slot per HPE |
| 2 | 1 | 3 | x4 (x8 per dmidecode) | Available | |
| 3 | 1 | 3 | **x16** | Available | GPU slot, best for a GPU on CPU 1 |
| 4 | 1 | 3 | x4 (x8 per dmidecode) | Available | |
| 5 | 2 | 2 | x4, half length | Available | |
| 6 | 2 | 3 | **x16** | Available | GPU slot |
| 7 | 2 | 3 | x4 (x8 per dmidecode) | Available | |
| 8 | 2 | 3 | **x16** | In use | Probably an NVMe boot card [guess] |
| 9 | 2 | 3 | x4 (x8 per dmidecode) | In use | Probably the other NVMe boot card [guess] |

dmidecode's "Current Usage" can be wrong; check the bus addresses against
`lspci` before buying. dmidecode and HPE disagree on some widths: HPE's
QuickSpecs are the safer guide.

If slot 8 holds an NVMe card, moving it to slot 7 (x4 is enough for one
PM981) frees a third x16 slot. Moving a boot drive card is a power-off job;
check `zpool status rpool` afterwards.

### GPU notes

- No compute GPU yet. Only the iLO's Matrox G200 (01:00.1) [read].
- Each GPU needs HPE's Graphic Card Support Kit 726565-B21 (bracket + power
  cable), except low-power cards with no power plug [spec].
- More than two double-width GPUs needs the X4 RPS enablement kit
  802988-B21 for extra power connectors [spec].
- Planned card: RTX 3060 12 GB (170 W, one 8-pin, dual slot). It needs an
  8-pin from the support kit's cable; check that cable's connector before
  buying [guess]. 2x 1400 W PSUs are plenty.

### Storage

- `rpool`: mirror of 2x Samsung PM981 256 GB NVMe on PCIe cards [read]. Proxmox boots from it.
- `storage`: mirror of 2x 900 GB SAS 10k 2.5" (SFF) [read].
- Base model has 8 hot-plug SFF bays; extra cages go up to 48 SFF [spec].
  Bays used: 2 [read]. Number of bays fitted in this box [unknown].
- Optional: 6-bay SFF NVMe Express Bay kit 726551-B21 (needs slot 3, 6 or 8) [spec].

### Power and network

- 2x 1400 W Flex Slot PSUs, both "Present, OK" [read]. Up to 4 with the RPS kit [spec].
- HPE 331i: 4x 1GbE RJ-45, plus a dedicated iLO port [spec]. Ports in use [unknown].

## hp-z-server-a and hp-z-server-b: HP Z440

Both are the same model, so the specs are shared. What differs is below.

### Z440 model specs [spec]

- 1 socket, LGA2011-3.
- 8 DDR4 DIMM slots, ECC registered (RDIMM) only, 4/8/16/32 GB sticks,
  256 GB max. More than 4 DIMMs, or any 32 GB stick, needs HP's memory
  cooling fan (shroud) fitted.
- PCIe slots:

  | Slot | Gen | Lanes | Notes |
  |---|---|---|---|
  | 1 (top) | 2 | x1 | half length |
  | 2 | 3 | **x16** | GPU slot |
  | 3 | 2 | x4 (open-ended) | |
  | 4 | 3 | x8 (open-ended) | |
  | 5 | 3 | **x16** | GPU slot |
  | 6 | PCI 32-bit | | legacy |

- Power supply is either 525 W (no 6-pin graphics cable) or 700 W (two
  graphics cables, 225 W of graphics max).
- Drives: 2 internal 3.5" bays, 2 external 5.25" bays (each can take one
  3.5" drive or two 2.5" in a carrier), 1 slim optical bay.
- 6 SATA 6 Gb/s ports (2 SATA + 4 sSATA). No M.2 slot on the board: NVMe
  needs a PCIe card.
- 1x 1GbE Intel I218-LM.

### hp-z-server-a

- CPU: 1x Xeon E5-2682 v4, 32 threads [read].
- RAM: 94.2 GiB usable, about 96 GB installed [read]. Sticks and free slots
  [unknown]. 96 GB is an odd total (6x 16 GB, or 4x 16 GB + 4x 8 GB), so
  either 2 slots are free or the mix should be checked before adding.
- GPU: Sapphire RX 470 8 GB, passed through to VM 302 (talos-worker-02) for
  Ollama [read]. Slot [unknown]. It has a 6-pin plug, so this box most likely
  has the 700 W PSU [guess].
- Boot: 2x PM981 256 GB NVMe on PCIe cards [read]. Slots [unknown].
- Data: `storage` mirror of 2x 1 TB SATA 3.5" in the 2 internal bays [read].
- Free: both 5.25" bays [guess].

### hp-z-server-b

- CPU: 1x Xeon E5-2682 v4, 32 threads [read].
- RAM: 62.7 GiB usable, about 64 GB installed [read]. Sticks and free slots [unknown].
- GPU: Quadro 400, used as the display card [read]. Slot [unknown].
- Boot: 2x PM981 256 GB NVMe on PCIe cards in slots 4 and 5 [read]. Keep
  those cards in those slots. That leaves slot 2 as the only free x16 GPU
  slot [guess, if the Quadro isn't in it].
- Data: `storage` mirror is **DEGRADED**: the Toshiba DT01ABA100 is dead, the
  Seagate ST1000DM003 runs alone [read]. A used 1 TB 3.5" CMR replacement is
  planned. Steps: [storage-local-disks.md](storage-local-disks.md).
- CMOS battery (CR2032) is flat: replace it when the case is open.
- PSU [unknown].

## Upgrade notes

- **GPU**: hp-gpu is the best home for a bigger card (x16 slots on both CPUs,
  2x 1400 W, lots of RAM). In a Z440, a 170 W card needs the 700 W PSU.
- **RAM**: Use the same type and speed as the sticks already in. All Z440 and
  ML350 Gen9 RAM is DDR4 ECC registered; the E5-2682 v4 runs it at 2400 MT/s
  at most.
- **Network**: All three boxes and the NAS share one 1 Gbit switch. A 10 GbE
  card fits an x8 slot (ML350 slots 2/4/7, Z440 slot 4) but only helps with a
  10 GbE switch and cabling to match.

## Refreshing this page

Run on each Proxmox host as root. Read-only; output has no serials or MACs.

```sh
hostname
dmidecode -s system-product-name
lscpu | grep -E 'Model name|Socket|^CPU\(s\)'
dmidecode -t 17 | grep -E 'Locator:|Size:|Type:|Speed:|Rank:' | grep -v 'Bank'
dmidecode -t slot | grep -E 'Designation|Type:|Current Usage|Bus Address'
lspci -nn | grep -Ev 'Intel Corporation (Xeon|C6|8 Series|Sky|Broad)'
lsblk -d -o NAME,SIZE,ROTA,TRAN,MODEL
zpool list -o name,size,alloc,free,health
dmidecode -t 39 | grep -E 'Name|Max Power|Status'
```

Mark each new fact as [read] when you update the tables.

Sources for [spec] facts: HP Z440 QuickSpecs and HPE ProLiant ML350 Gen9
QuickSpecs.
