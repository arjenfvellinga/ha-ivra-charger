# ha-ivra-charger

Home Assistant integration for the c-Go2 battery charger (24V12A) over Bluetooth LE.

It finds the charger automatically, connects every minute, reads what the
official app shows and disconnects again. Live values are read on every
connection. Device information and charge history are read every 30 minutes,
or straight away when a new cycle appears. It is **read-only**: it only sends the
query commands the app uses and never changes a setting.

## Installation

**HACS:** add this repository as a custom repository (type *Integration*),
install *IVRA Charger* and restart Home Assistant.

**Manual:** copy `custom_components/ivra_charger` into your Home Assistant
`config/custom_components/` folder and restart.

The charger is then discovered under *Settings → Devices & services*. You can
also add it by hand with *Add integration → IVRA Charger*. The charger must be
within reach of Home Assistant's Bluetooth adapter or an ESPHome Bluetooth proxy.

The charger accepts only one Bluetooth connection at a time. While the phone app
is connected, Home Assistant can't read it, and the other way around.

If a poll fails (out of range, the app is connected, a Bluetooth hiccup), the
entities keep their last values. They only become unavailable after 4 failed
polls in a row, about 4 minutes.

## Entities

| Entity | App screen | Example |
|---|---|---|
| Charge state, Voltage, Current, Charged, Charge time, Temperature, Error | Realtime | Bulk charge, 27.75 V, 10.1 A, 0.01 Ah, 1 min, 20 °C, 0 |
| Charging (binary) | Realtime | on |
| Nominal voltage, Max. current | General information | 24 V, 12 A |
| Charge current | General information | 10 A |
| Charge curve (attributes: curve voltages) | General information | Gel-combicurve |
| Cable compensation | General information | 20 mΩ |
| Hours charging, Cycles started / completed / interrupted, Charged Ah, Deep discharges, Contact problems | Charge history | 118.23 h, 12 / 11 / 1, 272 Ah, 0, 0 |
| Last cycle time, capacity, state, voltage, current, error, temperature, U-PWM | Cycle details | 304 min, 20 Ah, Absorption charge, 28.8 V, 1.1 A, 0, 36 °C, 54 % |
| Last cycle completed / deep discharge / contact problem (binary) | Cycle details | off / off / off |

*Cycles started* has a `history` attribute with the 20 newest cycles. *Charge
state* has a `raw` attribute with all `meas` fields, including the ones not
understood yet.

## Protocol

The charger uses the Nordic UART Service (`6e400001-b5a3-f393-e0a9-e50e24dcca9e`)
and advertises as `<serial>_____<date code>`, e.g. `26177600003_____2412`.
Commands are ASCII lines ending in `\r`; replies end in `\r\n`.

| Command | Reply | Meaning |
|---|---|---|
| `SN=` | `sn=26177600003_____,3` | Serial number |
| `SW:` | `sw:c-Go2 V1.20 Mar 27 2025` | Firmware |
| `HW:` | `hw:24V12A` | Nominal voltage and max. current |
| `CURVES:` | `curves:5,0` + `cu:` lines | Number of curves, active curve; one line per curve |
| `CABLE=` | `cable=20` | Cable compensation (mΩ) |
| `REDUCE=` | `reduce=2` | Current reduction (A) |
| `NR_CYCLES:` | `nr_cycles:0,12` | Range of stored cycles |
| `CYCLES:0,12` | `cycles:0,12` + `cy:` lines | Charge history, newest first |
| `MEAS:` | `meas:` line | Live values; the app sends it about once a second |

`cu`, `cy` and `meas` lines end in `*XX`: the XOR of every character between
`:` and `*`. Long replies are split over several notifications. The integration
checks each line and asks again if a line is damaged.

`cy:<index>,<minutes>,<V>,<A>,<U-PWM %>,<°C>,<Ah>,<state>,<deep discharge>,<contact problem>,<error>,<completed>`

`cu:<index>,<curve code>,?,<absorption mV>,<post-charge mV>,<float mV>,…`

`meas:<V>,<A>,<°C>,<state>,<error>,<charge minutes>,<charged Ah>,…` (8 more fields not understood yet)

States: 0 Not charging (no battery connected), 2 Bulk charge, 3 Absorption charge, 4 Post charge.

### Not verified yet

These are based on two captures and may be wrong:

- **Charge current** is calculated as max. current − `reduce` (12 − 2 = 10 A).
- The **curve name** is only known for code 10 (Gel-combicurve). Other curves show as `Curve <code>`.
- **Charge states**: 0, 2, 3 and 4 are known. Others show as `Unknown (<n>)`. The app's label for 0 wasn't captured; "Not charging" is a guess.
- The order of the deep discharge, contact problem and error fields in `cy` lines: they were all 0 in the capture.
- **Error** in `meas` lines is assumed to be field 5; it was 0 throughout.
- **Fan voltage and fan RPM** (Realtime tab) aren't mapped: they were 0 throughout, as were several other `meas` fields, so it's unclear which is which. A capture with the fan running would settle it.

## Development

```sh
uv run --no-project --with pytest pytest tests/test_protocol.py   # protocol only
pip install pytest-homeassistant-custom-component && pytest          # everything
```

`tests/fixtures/capture.json` holds the commands and notifications from a
Bluetooth capture of the official app while charging. The tests replay it and check the values
the app showed.

## Releasing

HACS shows the GitHub release tag as the version. To release:

1. Set `version` in `custom_components/ivra_charger/manifest.json` (e.g. `0.2.0`) and commit.
2. Tag and push: `git tag v0.2.0 && git push origin main v0.2.0`.

The release workflow checks that the tag matches `manifest.json` and publishes
the GitHub release with generated notes.
