# F202 – 00019 dual indoor heating sensors

**Agent:** 0.1.201  
**Scope:** FANDA `F800711-TNG-00019` local thermostat only.

## Behaviour
- **ON** when kitchen **or** hallway temperature ≤ target − 0.3 °C.
- **OFF** when kitchen temperature ≥ target (kitchen-only OFF wins over hallway demand).
- Both Zigbee residential sensors are always verified; single Regulační čidlo is optional for display/legacy commissioning only.

## Deploy
1. Publish Agent **0.1.201** via git; update the unit from TNGIQFANDA vyvoj portal (no SSH deploy).
2. Publish matching cloud portal/thermostat changes so Vytápění shows **Teplota chodba**.
3. Confirm heartbeat `software_version=0.1.201`, thermostat `physical_control_active`, and pump OFF when kitchen ≥ Protizámrz/Komfort target.
