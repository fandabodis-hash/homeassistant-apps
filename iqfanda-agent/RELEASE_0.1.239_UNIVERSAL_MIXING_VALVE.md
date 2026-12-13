# Agent 0.1.239 — universal mixing valve property

## Summary
Three-point mixing valve can be enabled per FANDA via cloud install property
`mixing_valve_v1`. Regulation stays local (offline-capable). Lacina 00013
keeps the existing facade and on-disk paths.

## Keep from 0.1.238
- Band law without AKU clamp, 48 °C calibrate-to-0, OPEN endstop 100 %
- OTA harden from 0.1.237
- Admin Zigbee servo remap to local manual

## Deploy
Git only. Fanda updates units via portal after merge. No auto-deploy.
