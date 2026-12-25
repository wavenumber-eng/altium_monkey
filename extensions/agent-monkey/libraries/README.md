# Starter Generic Libraries

Agent Monkey includes a bundled, self-contained set of generic schematic symbols
(`symbols/`) and standard PCB footprints (`footprints/`) so AI agents can place
common passives, discretes, and analog blocks right away instead of drawing them
from scratch.

## Generic Schematic Symbols (`symbols/`)

| Family | Files |
| --- | --- |
| Resistors | `R_2P.SchLib`, `R_2P_2S.SchLib` |
| Capacitors | `C_2P_NP.SchLib`, `C_2P_P.SchLib` |
| Inductors | `L_2P.SchLib`, `L_2P_POL.SchLib`, `L_COMMON_MODE.SchLib` |
| Diodes & LEDs | `Diode.SchLib`, `Diode-ESD.SchLib`, `Diode-Schottky.SchLib`, `Diode-Zener.SchLib`, `LED.SchLib`, `LED-RED.SchLib`, `LED-GREEN.SchLib`, `LED-BLUE.SchLib`, `LED-AMBER.SchLib`, `LED-YELLOW.SchLib` |
| BJTs | `BJT-NPN.SchLib`, `BJT-NPN-1B2C3E.SchLib`, `BJT-NPN-1B2E3C.SchLib`, `BJT-PNP.SchLib`, `BJT-PNP-1B2E3C.SchLib` |
| MOSFETs | `MOSFET-N-CH.SchLib`, `MOSFET-N-CH-1G2S3D.SchLib`, `MOSFET-N-CH-SOT23-1G2S3D.SchLib`, `MOSFET-P-CH.SchLib`, `MOSFET-P-CH-1G2S3D.SchLib`, `MOSFET-P-CH-1G2D4D3S.SchLib`, `MOSFET-P-CH-1G3S4D.SchLib` |
| Op-Amps | `opamp-generic.SchLib`, `opamp-sc70-5.SchLib`, `opamp-sot23-5.SchLib`, `opamp-sot23-5-split.SchLib` |
| Protection, Switches & Test Points | `Fuse.SchLib`, `switch-no.SchLib`, `tp-template.SchLib` |

## Generic PCB Footprints (`footprints/`)

| Family | Files |
| --- | --- |
| Chip Resistors (Medium Density) | `R0402_MD.PcbLib`, `R0603_MD.PcbLib`, `R0805_MD.PcbLib`, `R1206_MD.PcbLib`, `R1210_MD.PcbLib` |
| Chip Capacitors (Medium Density) | `C0402_MD.PcbLib`, `C0603_MD.PcbLib`, `C0805_MD.PcbLib`, `C1206_MD.PcbLib`, `C1210_MD.PcbLib` |
| Diodes & Transistors | `SOT-23.PcbLib`, `SOT223.PcbLib`, `SMB.PcbLib`, `SMC.PcbLib` |
| SOIC Packages | `SOIC8-WIDE.PcbLib`, `SOIC127P600X175-14N.PcbLib` |

All starter libraries are self-contained and safe to open, query, copy into
project libraries, or reference during live co-design.
