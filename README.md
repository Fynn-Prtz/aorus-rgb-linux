# aorus-rgb-linux

Control the fan, side and top RGB of Gigabyte **AORUS RTX 30 MASTER / XTREME** graphics cards
(the ones with the side LCD) on Linux. One Python file, no dependencies.

OpenRGB does not support these cards (see its issues
[#3364](https://gitlab.com/CalcProgrammer1/OpenRGB/-/issues/3364) and
[#4438](https://gitlab.com/CalcProgrammer1/OpenRGB/-/issues/4438)); on Windows they need Gigabyte
Control Center or SignalRGB.

> **Use at your own risk.** This writes to an I2C bus on your graphics card. The tool is built to be
> careful (see [Safety](#safety)), but it comes with no warranty. It was written with heavy AI
> assistance; the protocol was cross-checked against two independent sources before anything was
> sent to real hardware.

## Supported cards

| Card | PCI subsystem | Status |
|---|---|---|
| AORUS GeForce RTX 3080 Ti MASTER 12G | `1458:4081` | **tested** (LED firmware 1.4) |
| AORUS GeForce RTX 3080 MASTER 10G | `1458:403d`, `1458:403e` | untested |
| AORUS GeForce RTX 3080 MASTER 12G | `1458:40a5` | untested |
| AORUS GeForce RTX 3080 Ti XTREME 12G | `1458:4080` | untested |
| AORUS GeForce RTX 3090 XTREME 24G | `1458:4041` | untested |

The untested cards are listed because SignalRGB drives them with the same controller at the same
address. If `probe` works on yours, please open an issue with the output so the table can be
updated. Find your id with `lspci -nn -v -d 10de: | grep Subsystem`.

What has been verified on the tested card: the probe, static colours (whole card, per zone and
per LED). The effect modes are sent exactly as Gigabyte's software builds them and the card accepts
them, but how each one looks has not been catalogued yet. `save` has not been tried on hardware.

## Setup

Needs the proprietary NVIDIA driver (it provides the card's I2C adapters) and Python 3.10+.

```bash
sudo modprobe i2c-dev                                   # once; to keep it: echo i2c-dev | sudo tee /etc/modules-load.d/i2c-dev.conf
ls -l /dev/i2c-*                                        # you need read/write access to the NVIDIA adapter
```

If you get "Permission denied", either run the tool with `sudo` or give your user access to the
i2c devices (on most distributions: add yourself to the `i2c` group and log in again).

## Usage

Every command is a **dry run** that only prints the packets. Add `--send` to write to the card.

```bash
./aorus_led.py probe --send                             # is this a supported card? prints the LED firmware
./aorus_led.py set --color 00ff00 --send                # everything green
./aorus_led.py set --zone top --color ff0000 --send     # one zone: fan1 fan2 fan3 side top
./aorus_led.py set --zone fan1 --color ff0000,00ff00,0000ff --send   # per LED (fans/side: 3, top: 6)
./aorus_led.py set --bright 4 --color ffffff --send     # brightness 0-10
./aorus_led.py set --mode wave --speed 4 --send         # effect running on the card
./aorus_led.py set --mode pulse --color 0040ff --send
./aorus_led.py off --send
```

Modes: `static pulse cycle flash gradient colorshift wave dflash tricolor`. Speed is 1-6.
`--reverse` flips the direction of wave, gradient, colorshift and tricolor. For the multi-colour
effects `--color a,b,c,…` replaces the default palette.

Settings are lost when the PC loses power (the card falls back to whatever was last saved by
Gigabyte's software). `./aorus_led.py save --send` asks the card to store the current lighting;
this is the packet Gigabyte's "Apply" button sends, but it is untested here — and it is a flash
write, so do not call it in a loop.

### As a library

```python
from aorus_led import AorusLed

led = AorusLed()
print(led.open())                                  # probes the chip, returns the firmware version
led.set_all([(255, 80, 0)])                        # whole card, one colour
led.set_zone("top", [(255, 0, 0)] * 3 + [(0, 0, 255)] * 3)
led.set_all([(0, 64, 255)], mode="pulse", speed=3)
led.close()
```

`set_zone` skips the write when the zone already shows exactly that.

**Do not stream animations to the card.** Each packet takes about 8 ms of busy CPU time inside the
NVIDIA driver (its I2C is bit-banged), so 4 frames per second already cost about 19 % of a core.
Use the card's own effects for anything that moves: one write, then no load at all.

## Safety

- Dry run by default.
- Only 7-bit address `0x60` on the card's *adapter 1* is ever used. The card's other I2C adapters
  are display (DDC) lines and are never touched.
- Only cards on the list above are opened (matched by PCI subsystem id).
- The chip must answer the probe correctly before anything else is sent.
- Only three packet types exist in the code (`D6`, `E6`, `AA`), and every field is limited to the
  range Gigabyte's own software sends.
- There is no scanning and no probing of other addresses. Please keep it that way: other devices
  on a GPU's I2C buses include the voltage controller and firmware EEPROMs.

## Protocol

Raw I2C writes (no register byte) of exactly 64 bytes to address `0x60`, unused bytes zero.
Gigabyte's software waits 10 ms after each one.

| Packet | Bytes |
|---|---|
| Probe | `D6`, then read 4 bytes: `D6`, firmware (high nibble . low nibble), 2 more |
| Set zone | `E6 zone mode brightness speed direction count` then `count` × `R G B` |
| Save | `AA` |

| Field | Values |
|---|---|
| zone | `02` `03` `04` fans (3 LEDs each), `05` side (3 LEDs), `06` top (6 LEDs) |
| mode | `01` static, `02` pulse, `03` colour cycle, `04` flash, `05` gradient, `06` colour shift, `07` wave, `08` double flash, `0B` tricolor |
| brightness | percent in steps of ten, `00`-`64` |
| speed | `01`-`06` |
| direction | `03` or `04` |
| count | number of colours that follow, up to 8. Static: one per LED. Single-colour effects: the colour repeated per LED. Multi-colour effects: the palette (8, gradient 6, tricolor 3) |

The LCD on the same cards is a separate device at `0x61` and is not handled here.

### Where this comes from

- Static analysis of Gigabyte Control Center's LED library (the class that also talks to the LCD at
  `0x61`) and its UI code for the field meanings and value ranges.
- SignalRGB's open plugin for these cards, which lists the same subsystem ids at `0x60` and sends
  the same `E6 zone 01 64 02 03 count RGB…` packet.

No Gigabyte or SignalRGB code is included in this repository.

## Licence

MIT
