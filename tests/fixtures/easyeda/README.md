# Recorded EasyEDA answers

EasyEDA Pro's answers for the parts of `../resolve/`, recorded on 2026-11-30 from `pro.easyeda.com` with the vendored jlcfootprint client (`EasyEdaClient`, PR 918 head), one request every 1.2 s. `RecordedEasyEda` in `tests/test_resolve.py` serves them in place of the network.

| File | Request | Content |
| --- | --- | --- |
| `devices.json` | `POST /api/devices/searchByCodes` | `codes`: the LCSC numbers asked for in one call; `body`: EasyEDA's answer, unchanged |
| `components/<uuid>.json` | `GET /api/components/<uuid>` | One footprint or symbol document per uuid the lookup named, the answer unchanged |

| LCSC | EasyEDA package | Used for |
| --- | --- | --- |
| C9138 | `IDC-TH_40P-P2.54_C9138` | J108, 2x20 IDC header |
| C7430406 | `HDR-TH_20P-P2.54-V-M-R2-C10-S2.54` | J115 (top) and J119 (bottom), 2x10 header |
| C32677 | `SOT-23-3_L3.0-W1.7-P0.95-LS2.9-BR` | D22 (top) and D23 (bottom) |
| C2922538 | `SOP-8_L4.9-W3.9-P1.27-LS6.0-BL` | U41, SOIC-8 with a BL token |
| C25804 | `R0603` | R15, 0603 resistor |
| C84267 | `LED0603-RD_1` | D7, green LED |
| C2286 | `LED-SMD_L1.6-W0.8-R-RD` | D8, red LED |
| C99999999 | none | asked for and absent from the answer: a part EasyEDA does not know |

## Licence notice

These answers are EasyEDA's library data (the LCSC part library), not this project's work, and this repository's MIT licence does not cover them. EasyEDA's Terms of Service (https://easyeda.com/legal, effective 2026-09-21, read 2026-11-30), section VII "Copyright and Intellectual Property", say that the content of the service belongs to EasyEDA, its licensors, vendors or content providers; allow viewing, printing and downloading it for personal, informational and noncommercial use; forbid modifying, copying, distributing or creating derivative works from it; and reserve the rights for text and data mining, with no automated bulk access without EasyEDA's written authorisation.

Keep these files out of any public repository and out of any distribution of this package. They are in their own commit, so they can be dropped from the history before the repository is published.
