# Server hardware and free capacity

What is in each Proxmox server, the NAS and the network, which slots and bays are free, and what each
box can take. Use it to plan upgrades (GPU, RAM, disks, network cards).

No IP addresses, serial numbers or MAC addresses go in this file: the repo is
public.

Each fact is marked with where it comes from:

- **[read]**: read from the server itself (dmidecode, lspci, zpool, Proxmox).
- **[spec]**: HP/HPE QuickSpecs for the model. True for the model, not checked on this box.
- **[guess]**: inferred, needs a check.
- **[unknown]**: not known yet. See [Refreshing this page](#refreshing-this-page).

Last updated: 2027-01-02 (RAM swap, hp-z-server-b disk and PSU).

## Summary

| | hp-gpu | hp-z-server-a | hp-z-server-b |
|---|---|---|---|
| Model | HPE ProLiant ML350 Gen9 [read] | HP Z440 [read] | HP Z440 [read] |
| CPU | 2x Xeon E5-2682 v4, 64 threads [read] | 1x Xeon E5-2682 v4, 32 threads [read] | 1x Xeon E5-2682 v4, 32 threads [read] |
| RAM installed | 96 GB = 6x 16 GB DDR4-2133 [read] | 128 GB = 8x 16 GB, rated 2666, runs at 2400 [read] | 128 GB = 8x 16 GB, rated 2666, runs at 2400 [read] |
| DIMM slots free | **18 of 24** [read] | none [read] | none [read] |
| RAM max (model) | 768 GB RDIMM / 3 TB LRDIMM [spec] | 256 GB [spec] | 256 GB [spec] |
| Boot (`rpool`) | 2x Samsung PM981 256 GB NVMe, mirror, on PCIe cards [read] | same [read] | same [read] |
| Data (`storage`) | 2x 900 GB SAS 10k 2.5" (Toshiba AL14SEB090N), mirror [read] | 2x 1 TB SATA 3.5" (Seagate ST1000NM0011), mirror [read] | 2x 1 TB SATA 3.5" (Seagate ST1000DM003 + WD Blue WD10EZEX), mirror [read] |
| GPU | none (iLO's Matrox G200 only) [read] | AMD RX 470 8 GB, passed to talos-worker-02 [read] | NVIDIA Quadro 400 (display only, too old for compute) [read] |
| PCIe slots free | **7 of 9** (1-7) [read] | **3 of 6** (1, 3, 6) [read] | **3 of 6** (1, 3, 6) [read] |
| Free x16 slot | 1 (x8 lanes), 3, 6 [read+spec] | none [read] | none [read] |
| Power | 2x 1400 W, both OK [read] | [unknown] 525 W or 700 W, read the PSU label | 700 W [read, PSU label] |
| Onboard network | 4x 1GbE Broadcom BCM5719 (HPE 331i) + iLO port [read] | 1x 1GbE Intel I218-LM [read] | 1x 1GbE Intel I218-LM [read] |
| Proxmox VMs on it | 300 talos-worker-00 + others | 302 talos-worker-02 + others | 303 talos-worker-06 |

All three servers share one unmanaged 1 Gbit switch, linked to the NAS through a second switch. See [Network and NAS](#network-and-nas).

## hp-gpu: HPE ProLiant ML350 Gen9

### CPU and memory

- 2x Intel Xeon E5-2682 v4 (16 cores / 32 threads each), 64 threads total [read].
- 6x 16 GB SK hynix DDR4-2133 registered, dual rank, 3 per CPU [read],
  so RAM runs at 2133 MT/s. These came from hp-z-server-a in the RAM swap
  of 2027-01-02; hp-gpu's own twelve 2666 sticks went to the two Z440s.
- Filled: PROC 1 and PROC 2 DIMM 1, 9, 12 [read].
  **Free: the other 9 slots on each CPU** (18 slots) [read].
- VM 300 (talos-worker-00) was cut from 144 GB to 80 GB to fit.
- 24 slots, 4 channels per CPU, 3 DIMMs per channel [spec]. Use RDIMMs (not
  LRDIMMs) to match what is in. Add sticks in pairs per CPU, the same on
  both CPUs, following HPE's population order (the label inside the side
  panel). Speed may drop to 2133 MT/s with 3 DIMMs on a channel [spec].
- Cheapest jump: more 16 GB 2Rx4 DDR4 RDIMMs, in sets of 2 (one per CPU).

### PCIe slots

From `dmidecode -t slot` and `lspci` [read], with HPE's lane widths [spec]:

| Slot | CPU | Gen | Lanes (HPE spec) | In it [read] | Notes |
|---|---|---|---|---|---|
| 1 | 1 | 3 | x8 in x16 connector | free | GPU slot per HPE |
| 2 | 1 | 3 | x4 | free | |
| 3 | 1 | 3 | **x16** | free | Best GPU slot on CPU 1 |
| 4 | 1 | 3 | x4 | free | |
| 5 | 2 | 2 | x4, half length | free | |
| 6 | 2 | 3 | **x16** | free | GPU slot on CPU 2 |
| 7 | 2 | 3 | x4 | free | |
| 8 | 2 | 3 | **x16** | PM981 NVMe card (boot) | |
| 9 | 2 | 3 | x4 | PM981 NVMe card (boot) | |

dmidecode prints x8 for slots 2, 4, 7 and 9; that is the connector, HPE
gives x4 lanes. Moving the slot 8 NVMe card to slot 7 (x4 is plenty for one
PM981) frees a third x16 slot. That is a power-off job; check
`zpool status rpool` afterwards.

### GPU notes

- No compute GPU yet [read].
- Each GPU needs HPE's Graphic Card Support Kit 726565-B21 (bracket + power
  cable), except low-power cards with no power plug [spec].
- More than two double-width GPUs needs the X4 RPS enablement kit
  802988-B21 for extra power connectors [spec].
- An RTX 3060 12 GB (170 W, one 8-pin, dual slot) would go in slot 3 or 6,
  but the current candidate is hp-z-server-b (see below), because hp-gpu is
  loud and may be replaced. Nothing is bought yet.

### Storage

- `rpool`: mirror of 2x Samsung PM981 256 GB NVMe in slots 8 and 9; 17 GB of 236 GB used [read].
- `storage`: mirror of 2x Toshiba AL14SEB090N 900 GB SAS 10k 2.5" (SFF); 81 GB of 832 GB used [read].
- Base model has 8 hot-plug SFF bays; extra cages go up to 48 SFF [spec].
  2 bays used [read]. Bays fitted in this box [unknown], count the front caddies.
- Optional: 6-bay SFF NVMe Express Bay kit 726551-B21 (needs slot 3, 6 or 8) [spec].

### Power and network

- 2x 1400 W Flex Slot PSUs, both "Present, OK" [read]. Up to 4 with the RPS kit [spec].
- 4x 1GbE (Broadcom BCM5719, HPE 331i), plus a dedicated iLO port [read].

## hp-z-server-a and hp-z-server-b: HP Z440

Both are the same model, so the specs are shared. What differs is below.

### Z440 model specs [spec]

- 1 socket, LGA2011-3.
- 8 DDR4 DIMM slots, ECC registered (RDIMM) only, 4/8/16/32 GB sticks,
  256 GB max (the BIOS reports 512 GB, HP supports 256 GB). More than 4
  DIMMs, or any 32 GB stick, needs HP's memory cooling fan fitted.
- PCIe slots (HP lane widths; dmidecode prints the connector size):

  | Slot | Gen | Lanes | Notes |
  |---|---|---|---|
  | 1 (top) | 2 | x1 (x4 connector) | |
  | 2 | 3 | **x16** | GPU slot |
  | 3 | 2 | x4 (x8 connector) | |
  | 4 | 3 | x8 | |
  | 5 | 3 | **x16** | GPU slot |
  | 6 | PCI 32-bit | | legacy, useless for new cards |

- Power supply is either 525 W (no 6-pin graphics cable) or 700 W (two
  graphics cables, 225 W of graphics max). The OS can't tell which: read the
  label on the PSU.
- With more than 4 DIMMs the BIOS wants HP's memory cooling fan; without it,
  POST stops on errors 517/520 until someone presses Enter.
- Drives: 2 internal 3.5" bays, 2 external 5.25" bays (each can take one
  3.5" drive, or two 2.5" in a carrier), 1 slim optical bay.
- 6 SATA 6 Gb/s ports (2 SATA + 4 sSATA), in RAID mode on both boxes [read].
  No M.2 slot on the board: NVMe needs a PCIe card.
- 1x 1GbE Intel I218-LM.

### Slots in use on both Z440s [read]

| Slot | hp-z-server-a | hp-z-server-b |
|---|---|---|
| 1 | free | free |
| 2 (x16) | RX 470 | Quadro 400 |
| 3 | free | free |
| 4 (x8) | PM981 NVMe card (boot) | PM981 NVMe card (boot) |
| 5 (x16) | PM981 NVMe card (boot) | PM981 NVMe card (boot) |
| 6 | free (PCI) | free (PCI) |

So neither Z440 has a free x16 slot. To free slot 5, move its NVMe card to
slot 3 (Gen2 x4, about 2 GB/s: slower but fine for a boot mirror) [guess].
That leaves slot 1 (x1) as the only free PCIe slot for anything else.

### hp-z-server-a

- CPU: 1x Xeon E5-2682 v4, 32 threads [read].
- RAM: 8x 16 GB DDR4 registered, dual rank, rated 2666, from hp-gpu (RAM
  swap 2027-01-02) [read]. Runs at 2400 MT/s. All 8 slots full. It boots
  without a memory fan message [read].
- GPU: Sapphire RX 470 8 GB in slot 2, passed through to VM 302
  (talos-worker-02) for llama.cpp [read]. It has a 6-pin plug, so this box most
  likely has the 700 W PSU [guess].
- Boot: 2x PM981 256 GB NVMe in slots 4 and 5; 4 GB of 236 GB used [read].
- Data: `storage` mirror of 2x Seagate ST1000NM0011 (1 TB enterprise SATA)
  in the 2 internal bays; 74 GB of 928 GB used [read].
- Free: both 5.25" bays [guess].

### hp-z-server-b

- CPU: 1x Xeon E5-2682 v4, 32 threads [read].
- RAM: 8x 16 GB DDR4-2666 registered, dual rank: its own 4 Micron sticks
  plus 4 from hp-gpu (RAM swap 2027-01-02) [read]. Runs at 2400 MT/s. All 8
  slots full.
- **Memory fan missing**: POST stops on 517/520 at every boot until Enter is
  pressed, so this box can't restart unattended. Fix: HP memory cooling fan
  748799-001 (J2R52AA), not bought yet.
- GPU: Quadro 400 in slot 2, used as the display card [read]. Candidate
  upgrade: RTX 3060 12 GB in slot 2 (needs the 700 W PSU's graphics cable,
  likely a dual 6-pin to 8-pin adapter). Not bought.
- Boot: 2x PM981 256 GB NVMe in slots 4 and 5; 4 GB of 236 GB used [read].
  Keep those cards in those slots.
- Data: `storage` mirror of Seagate ST1000DM003 + WD Blue WD10EZEX (1 TB
  CMR), ONLINE [read]. The WD Blue replaced a dead Toshiba DT01ABA100 on
  2026-12-31 and resilvered with 0 errors. Steps used:
  [storage-local-disks.md](storage-local-disks.md).
- CMOS battery (CR2032) replaced 2027-01-02.
- PSU: 700 W [read, PSU label].

## Network and NAS

### Connection diagram

```mermaid
flowchart LR
  router["Router: pfSense on a mini PC<br/>Celeron N5105, 1 WAN + 4 LAN<br/>~1 Gbit/s internet"]
  nas["ASUSTOR AS1104T NAS<br/>2.5GbE port, runs at 1 Gbit here"]
  managed["Managed switch<br/>Netgear GS316EPP (inferred)<br/>16x 1GbE PoE+, 1x SFP (1G)"]
  ap1["UniFi AP 1<br/>1 Gbit link"]
  ap2["UniFi AP 2<br/>100 Mbit link (was 1 Gbit)"]
  nvr["Camera recorder (NVR)"]
  alarm["Alarm system"]
  unmanaged["Unmanaged switch<br/>[unknown model]"]
  gpu["hp-gpu<br/>ML350 Gen9<br/>4x 1GbE"]
  za["hp-z-server-a<br/>Z440, 1x 1GbE"]
  zb["hp-z-server-b<br/>Z440, 1x 1GbE"]

  router --- managed
  nas -- "1 Gbit" --- managed
  ap1 -- "1 Gbit + PoE" --- managed
  ap2 -- "100 Mbit + PoE" --- managed
  nvr --- managed
  alarm --- managed
  managed -- "~10 m cable, 1 Gbit" --- unmanaged
  unmanaged -- "1 Gbit" --- gpu
  unmanaged -- "1 Gbit" --- za
  unmanaged -- "1 Gbit" --- zb
```

Where the router plugs in is [unknown]; the diagram assumes the managed switch.

The key limit: **the NAS and all three servers share the single 1 Gbit
cable between the two switches**. Anything the servers read from or write to
the NAS (Plex media, NAS-backed VM disks, backups) competes on that link.
Moving app data to local disks (see
[storage-local-disks.md](storage-local-disks.md)) took most of that load off.

### Wi-Fi access points

- 2 UniFi access points [read, from Anto]. One links at 1 Gbit, the other
  at 100 Mbit although it used to link at 1 Gbit. A link that drops to
  100 Mbit almost always means a bad cable, plug or wall jack (only 2 of
  the 4 pairs work): re-terminate or swap the cable first [guess].
- Both plug into the Netgear GS316EPP, which powers them over PoE [read, from Anto].

### Router

- Mini PC running pfSense: Intel Celeron N5105, 4 cores, AES-NI [read, from Anto].
- 5 network ports: 1 WAN + 4 LAN [read, from Anto]. Port speed [unknown];
  most N5105 router boxes have 2.5GbE Intel i225/i226 ports [guess]. Which
  switch the LAN side plugs into [unknown].
- Internet: about 1 Gbit/s measured [read, from Anto].

### Switches

| | Managed switch | Unmanaged switch |
|---|---|---|
| Model | Netgear GS316EPP [read, from Anto]; that it is the one by the NAS is inferred (it powers the APs) | [unknown] |
| Ports | 16x 1GbE RJ-45, all PoE+ (231 W budget), 1x SFP [spec] | [unknown] |
| Fast uplink | **No SFP+**: the SFP port is 1 Gbit only [spec] | [unknown] |
| Management | Netgear "Easy Smart" (web UI: VLANs, LAG, QoS, port stats) [spec] | none |
| What plugs in | NAS, uplink to the unmanaged switch, camera recorder (NVR), alarm system [read, from Anto]; both UniFi APs with PoE [read, from Anto]; likely the router [guess] | the 3 servers [read] |

Netgear's GS316EPP page: <https://www.netgear.com/business/wired/switches/easy-smart/gs316epp/>

The GS316EPP supports link aggregation (LAG). hp-gpu has 4 ports, so a
2-port LAG between the two switches would double the shared uplink without
buying anything, but only if the other switch is replaced by a managed one:
an unmanaged switch can't do LAG [guess, check the GS316EPP manual].

### NAS: ASUSTOR AS1104T

- ARM CPU, 1 GB RAM, 4x 3.5" bays, 1x 2.5GbE port [read/spec]. The port runs
  at 1 Gbit because both switches are 1 Gbit.
- Runs Plex (not in the cluster). Holds the `asustorNAS` Proxmox storage:
  other VMs' disks (haos, wordpress, cloudflared, homebridge, unifi and
  others), cloud-init drives, and talos-worker-06's old Mayastor pool until
  its move is done.
- Disks in it, sizes and RAID level [unknown].
- Its 1 GB RAM makes it a poor place for anything beyond file serving.

### Getting past 1 Gbit

Nothing in the network is faster than 1 Gbit today. A real step up needs a
switch with 2.5 or 10 Gbit ports (or SFP+), plus a 10 GbE card in the
servers (hp-gpu has free x8 slots; each Z440 only has slot 4, which holds an
NVMe card). The NAS tops out at 2.5 Gbit.

## Upgrade notes

- **GPU**: hp-gpu is the best home for a bigger card: free x16 slots on both
  CPUs, 2x 1400 W, and 18 free DIMM slots, but it is loud. The Z440s have
  no free x16 slot without moving an NVMe card; hp-z-server-b's slot 2
  (Quadro 400) is the quiet option, and it has the 700 W PSU.
- **RAM**: All three take DDR4 ECC registered DIMMs, so 16 GB 2Rx4 RDIMMs fit
  any box. Free slots: hp-gpu 18, the Z440s none (their next step is 32 GB
  sticks, up to 256 GB, which also needs the memory fan). The E5-2682 v4 runs RAM at
  2400 MT/s at most, so faster sticks don't help. Mixed speeds run at the
  slowest stick's speed.
- **Network**: All three boxes and the NAS share one 1 Gbit link (see [Network and NAS](#network-and-nas)). A 10 GbE
  card needs an x8 slot (hp-gpu slots 1-4 or 7; on a Z440 only slot 4 has
  x8, and it holds an NVMe card). It only helps with a 10 GbE switch to match.

## Refreshing this page

Run on each Proxmox host as root. Read-only; output has no serials or MACs.

```sh
hostname
dmidecode -s system-product-name
lscpu | grep -E 'Model name|Socket|^CPU\(s\)'
dmidecode -t 17 | grep -E 'Locator:|Size:|Type:|Speed:|Rank:|Part Number:' | grep -v 'Bank'
dmidecode -t slot | grep -E 'Designation|Type:|Current Usage|Bus Address'
lspci -nn | grep -Ev 'Intel Corporation (Xeon|C6|8 Series|Sky|Broad)'
lsblk -d -o NAME,SIZE,ROTA,TRAN,MODEL
zpool list -o name,size,alloc,free,health
dmidecode -t 39 | grep -E 'Name|Max Power|Status'
```

Mark each new fact as [read] when you update the tables.

Sources for [spec] facts: HP Z440 QuickSpecs and HPE ProLiant ML350 Gen9
QuickSpecs.
