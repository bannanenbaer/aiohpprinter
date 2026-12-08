# hp_color_laserjet_pro_mfp_3302

**Provenance: real, user-contributed.** The endpoint responses were
downloaded by hand from the printer's EWS (firmware 6.28.3) and redacted by
hand. This firmware no longer serves `/DevMgmt/*.xml` (HTTP 404); it speaks
the JSON CDM API instead, so only the CDM endpoints `aiohpprinter` reads
are included. `scripts/capture_fixture.py` does not capture CDM endpoints.

Printer model: **HP Color LaserJet Pro MFP 3302**

- `cdm_system_status.json` (/cdm/system/v1/status)
- `cdm_system_identity.json` (/cdm/system/v1/identity)
- `cdm_supply_suppliesPublic.json` (/cdm/supply/v1/suppliesPublic)
- `cdm_deviceUsage_lifetimeCounters.json` (/cdm/deviceUsage/v1/lifetimeCounters)

## Sanitization

Serial numbers, the device UUID and supply unique IDs were replaced with
placeholder values (`VNF0000000`, `00000000-...`, `10000000`,
`redacted0`, ...).
