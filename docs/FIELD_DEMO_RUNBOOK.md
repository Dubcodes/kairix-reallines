# RealLines field demo runbook

This workflow is intentionally offline-capable. It does not bridge or route the
setup hotspot to venue Ethernet and does not expose network mutation through the
Engineering HTTP application.

## One-time Pi network installation

Raspberry Pi OS must be using NetworkManager. Do not install this alongside
`dhcpcd` or another network manager.

```bash
systemctl is-active NetworkManager.service
nmcli general status
sudo apt-get install -y dnsmasq-base
cd /home/reallines/kairix-reallines
sudo python3 scripts/reallines_network.py hotspot install
```

The final command prompts for an 8–63 character WPA2 password, installs the
root-only helper as `/usr/local/sbin/reallines-network`, and enables:

- SSID: `RealLines-Setup`
- Pi address: `10.77.0.1/24`
- Engineering: `http://10.77.0.1:8080/engineering`
- client DHCP range: `10.77.0.20`–`10.77.0.200`, on Wi-Fi only
- no advertised router, DNS, Internet forwarding or Ethernet bridge

If the current SSH route uses Wi-Fi, installation refuses to disconnect it.
Reconnect over Ethernet first. The explicit
`--allow-wifi-ssh-disconnect` override is for local-console recovery only.

Show the installed credentials and address:

```bash
sudo reallines-network hotspot show
```

Remove only the hotspot configuration:

```bash
sudo reallines-network hotspot remove
```

## Venue Ethernet

Ethernet defaults to DHCP. Every Ethernet activation arms a two-minute rollback
*before* changing the interface. Run it from the hotspot or a local console when
possible.

```bash
# DHCP
sudo reallines-network ethernet apply --interface eth0 --yes

# Static example
sudo reallines-network ethernet apply --interface eth0 \
  --address 192.168.40.20/24 --gateway 192.168.40.1 \
  --dns 192.168.40.1 --yes
```

The command prints a token. From a working connection, confirm it before the
timer expires:

```bash
sudo reallines-network ethernet confirm TOKEN
```

If the new address is wrong or SSH is lost, the timer deletes the candidate and
reactivates the previous NetworkManager connection. To roll back immediately:

```bash
sudo reallines-network ethernet rollback TOKEN
```

The helper rejects invalid addresses, gateways and DNS values, and any Ethernet
subnet overlapping `10.77.0.0/24`. It never runs DHCP on Ethernet. Engineering
shows actual interfaces, link state, IPv4 addresses, active connection names,
reachable URLs and subnet conflicts, but cannot change them.

## Fast field setup

1. Power the rig and Pi. Join `RealLines-Setup` and open Engineering at
   `http://10.77.0.1:8080/engineering`.
2. Confirm the field-network section shows the hotspot and no subnet conflict.
3. Confirm the dedicated owner/web, Pico packet freshness and shared-memory
   handoff are ready. Investigate any `NEEDS SETUP`; do not hide it with the
   provisional graphics override.
4. Reference physical Pan, Tilt and Zoom at known positions. A service or Pico
   restart requires new references.
5. Confirm camera FOV. Capture physical Zoom Wide and Tight endpoints when Zoom
   mapping is used.
6. Complete the calibration procedure below, then open `/gfx` and verify the
   mixer/HDMI path before rehearsal.

## Fastest available venue calibration

1. In Engineering, reference Pan, Tilt and Zoom. Confirm all raw counts move in
   the expected direction and no axis reports `SUSPECT` integrity.
2. Enter measured camera/tripod height and an initial horizontal lens FOV. If a
   physical Zoom encoder is used, capture Wide and Tight endpoint FOVs first.
3. Open Camera Calibration. Prefer a measured rectangular target or stable track
   landmarks whose identities and dimensions can be reused throughout the demo.
4. Save a baseline Dot Calibration observation with at least four identified
   points. Move Pan/Tilt/Zoom to several useful views, stop the camera, retain
   every visible matching marker and save each observation. Tight views may use
   a single retained marker when its identity is unambiguous.
5. Use the existing OBS WebSocket still capture or manual camera-only still
   import. Teach the target once, run constrained OpenCV detection, review the
   proposed gold points, then save through the normal Dot workflow. Detection
   never silently changes calibration.
6. Run the existing refinement/automatic fit. Inspect before/after pixel RMS,
   per-view residuals, worst marker, angular RMS and confidence. Apply only an
   explicit, credible proposal. A venue solve above the existing one-degree RMS
   limit remains rejected.
7. If capture, lighting or marker detection is unreliable, stop Vision
   Calibration and use the unchanged manual gold-marker workflow. Preserve the
   previous good solve until the replacement is verified on real landmarks.

For OBS, configure WebSocket v5 host, port, source and password in Camera
Calibration. The password remains server-side. OBS capture uses two stills and
stable encoder counts as a settling guard; it is not frame-accurate camera/Pico
synchronisation.

## Deferred local USB and USB-SDI capture

The smallest future interface is one bounded still-capture adapter returning
encoded image bytes plus device/format/timestamp metadata to the existing
`VisionCalibrationService.analyse(image, immutable_context, source=...)`
boundary. A Linux V4L2/UVC adapter should expose device path, input, pixel format,
resolution and timeout, capture one frame off the event loop, and never own or
modify tracking. USB-SDI devices that expose V4L2 can use the same adapter;
vendor-SDK devices need a separate adapter behind that identical still-image
contract. Continuous capture, drivers and device selection UI are deferred.

## Before leaving the venue

- Export diagnostics if any preflight item was not READY.
- Do not assume encoder references survive restart or power loss.
- Keep the hotspot enabled for recovery even when venue Ethernet is working.
- Do not use provisional or experimental calibration as production-ready output.
