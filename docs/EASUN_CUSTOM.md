# EASUN Custom Edition

This fork is based on upstream DessMonitor v2.5.0.

## Extended functionality

- Extended PI30 QPIGS telemetry for EASUN 11 kW.
- Separate PV1 and PV2 measurements.
- Local production and accumulated load energy.
- Extended inverter settings and diagnostic sensors.
- QPIWS warning status.
- QFLAG feature flags.
- QBEQI battery equalization settings.
- QDI factory settings.
- QMCHGCR and QMUCHGCR charging current ranges.
- Installation-specific hybrid device matching.
- Restricted local PI30 priority controls.
- Reduced diagnostic log verbosity.

## Installation profile

Copy dessmonitor_profiles.example.json to:

    /config/dessmonitor_profiles.json

Replace the example values with your actual identifiers:

    {
        "cloud_serial": "YOUR_CLOUD_SERIAL",
        "local_serial": "YOUR_LOCAL_SERIAL",
        "collector_pn": "YOUR_COLLECTOR_PN"
    }

Keep this file outside custom_components/dessmonitor.

Do not publish your actual device identifiers.

Restart Home Assistant after creating or modifying the profile.

Without a profile, installation-specific extensions are disabled.
An invalid profile prevents successful integration setup.

## Local controls

Local priority writes require matching device and collector
identities and additional PI30 validation.

Supported local charging priority values:

- Solar + Utility
- Only Solar Charging Permitted

Supported local output priority values:

- Utility Solar Bat
- Solar Bat Utility

Charging priority writes have been verified on the author's
EASUN 11 kW installation.

Output priority writes have not yet been verified on hardware.

Compatibility with other inverter models and firmware versions
is not guaranteed.

## Credits

Original integration:
https://github.com/andreas-glaser/ha-dessmonitor

The original MIT license is retained.
