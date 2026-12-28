# Golden Hour Map – Telangana

**How many people in Telangana can reach emergency and trauma care within the "golden hour" by road, where are the gaps, and where would new trauma centres help most?**

An interactive dashboard (Streamlit web app) and a reproducible data pipeline built only from free, public data.
Capstone project, Team 6, GIAP C3 (December 2026).

> **Planning estimates only. Not for emergency navigation. In an emergency call 112 / 108.**

---

## Key findings (data of 27 Dec 2026, all numbers checked by `validation/verify_all.py`)

| | Result |
|---|---|
| People within 60 min of a **trauma-capable** hospital | **95.8%** of 4.37 crore; **18.4 lakh** people are further away |
| People within 60 min of **any emergency-capable** hospital | **97.3%**; 11.6 lakh further away |
| Within 15 min (trauma / any emergency) | 57.8% / 68.0% |
| Worst-served districts (trauma, 60 min) | **Komaram Bheem Asifabad 42.4%**, Mancherial 72.3%; together they hold **37%** of the trauma gap |
| Districts at 100% / below 90% | 7 / 8 (of 33) |
| Mandal areas where more than half the people are beyond 60 min | 24 of 619 |
| Best 3 new trauma-centre sites | +4.06 lakh people within 60 min (95.8% → 96.7%) |
| Best 10 sites | +6.61 lakh (→ 97.3%) |
| New centres needed for 97% / 97.5% / 98% | 6 / 14 / 37 |
| Ceiling with all 122 useful sites | 98.13%; about 8.2 lakh people live in scattered pockets that need ambulances and roads rather than new hospitals |

<p align="center"><img src="docs/gap_map.png" width="480" alt="Share of people more than 60 min from trauma care, by district, with the 10 suggested new trauma-centre sites"></p>

![How many new trauma centres are needed](docs/new_centres_curve.png)

## The dashboard

| Page | What it shows |
|---|---|
| Overview | Headline, switches for hospital type (trauma / any emergency) and time (15 / 30 / 60 min), gap map with suggested sites, lowest-coverage districts, travel-time split, best sites |
| Map | Interactive map: districts coloured by gap, hospitals by evidence level, people beyond 60 min, suggested sites. Click a district for its profile |
| Underserved areas | Priority Index for districts and mandals, chart and downloadable table |
| Simulator | How many new trauma centres are needed, and "try your own combination" of up to 5 sites (pre-computed, no live requests) |
| Changes | What changed in the hospital list since the last monthly refresh |
| Data health | Sources, completeness, automatic checks, and how hospitals we could not locate affect the results |
| About | Method, limitations, glossary, credits |

Every card has an **(i)** button that explains the metric in plain language.

### Run it on your computer

```bash
pip install -r requirements.txt
streamlit run app.py
```
The app reads the files in `data/` (the validated 27 Dec 2026 results). No API key is needed.

### Run it in Google Colab

Open `notebooks/4_dashboard_launcher.ipynb` in Colab and run both cells.

## How it works

```
OpenStreetMap hospitals ─┐
                         ├─► 1. Facilities pipeline ─► emergency-capable hospitals (with evidence level)
PM-JAY hospital list ────┘          (pipeline/)              │
                                                              ▼
openrouteservice ───────────────► 2. Travel-time zones: 15 / 30 / 60 min by car around each hospital
                                                              │
WorldPop 2026 (500 m squares) ──► 3. Coverage: which squares fall in which zone → state, district, mandal
geoBoundaries (district, mandal)        Priority Index · best-case check · greedy search for new sites
                                                              │
                                                              ▼
                                  4. Dashboard (app.py)  +  validation (validation/)
```

1. **Hospitals** (`pipeline/facilities_pipeline.py`, notebook 1): downloads OpenStreetMap health facilities for Telangana and a 60 km border band, matches them with the official PM-JAY list, and classifies each one on an evidence ladder:
   - **Trauma-capable**: PM-JAY approval for polytrauma or burns, or a major government hospital (district, general, teaching hospital).
   - **Emergency-confirmed**: OpenStreetMap `emergency=yes` or a PM-JAY emergency-room / ICU specialty.
   - **Likely emergency**: government area / community health centres (required to run 24x7 emergency services under India's IPHS 2022 standards), 24/7 or multi-speciality hospitals.
   - Name words such as "maternity" are not accepted as evidence on their own. Every rule lives in `pipeline/config.json`.
   - PM-JAY hospitals without a map match are located from their address; doubtful locations are removed by automatic checks.
2. **Travel times** (notebook 2): 15 / 30 / 60-minute driving zones from openrouteservice for every hospital (results are cached, so monthly refreshes only request new or moved hospitals).
3. **Coverage, priority and new sites** (notebook 3):
   - every 500 m population square gets its travel-time band for each scenario;
   - totals for the state, 33 districts and 619 mandal areas;
   - **Priority Index** (0–100) = 0.5 × scaled number of people beyond 60 min + 0.5 × scaled share beyond 60 min;
   - **best case**: hospitals we could not locate are placed in their district, to show how much they could change the result (0.1 points at most);
   - **new sites**: greedy maximum coverage over 200 candidate areas (~5 km), leaving out areas within 10 km of an existing trauma-capable hospital.

## Validation

- `validation/verify_all.py` re-computes the results with independent code (63 checks: data integrity, travel-time zones, population bands on a 5,000-square sample, every district total, the Priority Index formula, every greedy step, and every headline number). Result: **63 of 63 passed** (`validation/results_2026-12-27.txt`).
- `validation/manual_spot_checks.csv`: 40 manual checks against OpenStreetMap and the NHA HEM portal (30 hospitals, 10 travel times). 35 were correct; the 5 wrong ones all came from one rule ("maternity" in a hospital's name counted as emergency evidence), which was fixed and re-run.

## Limitations

- Typical road speeds without live traffic, so times are optimistic in congested areas.
- Travel-time zones only cover land near roads mapped in OpenStreetMap. About 1.4 lakh of the people counted as "beyond 60 min" live within 5 km of a trauma-capable hospital but away from mapped roads, so their real access is probably better than shown.
- 213 PM-JAY hospitals could not be located (195 of them emergency-capable). The best-case check shows this changes coverage by at most 0.1 points.
- The PM-JAY hospital list is a snapshot of 15 Dec 2026 (the PM-JAY home page now redirects to the HEM 2.0 portal, but the hospital search and download page still works).
- Emergency capability is inferred from public data and is not a guarantee of service.
- WorldPop population figures are model estimates, not census counts.
- Mandal names come from a boundary map that does not match the 33-district map exactly; small border pieces of mandals are left out of the mandal ranking (their people are still counted in district and state totals).
- Suggested sites are ~5 km areas, not specific plots.

## Repository layout

| Path | Contents |
|---|---|
| `app.py`, `requirements.txt`, `.streamlit/` | The dashboard |
| `data/` | Validated results used by the dashboard (two large files are gzip-compressed) |
| `pipeline/` | Facilities pipeline and its rules (`config.json`) |
| `notebooks/` | Colab notebooks: 1 facilities, 2 travel times, 3 coverage and new sites, 4 dashboard launcher |
| `validation/` | Independent verification script, results, manual spot checks |

## Data sources and credits

- **[OpenStreetMap](https://www.openstreetmap.org/copyright)**: hospital locations, road network, district boundaries and place search (Nominatim). © OpenStreetMap contributors, [Open Database License (ODbL)](https://opendatacommons.org/licenses/odbl/).
- **[Ayushman Bharat PM-JAY](https://pmjay.gov.in)**: the Government of India's public health insurance scheme, run by the National Health Authority. Its list of empanelled hospitals ([hospital search and download](https://hospitals.pmjay.gov.in/Search/empnlWorkFlow.htm?actionFlag=ViewRegisteredHosptlsNew)) shows which hospitals are approved for trauma, burns and emergency care. Our copy was downloaded on 15 Dec 2026. Individual hospitals were spot-checked on the NHA [HEM 2.0 portal](https://hem.nha.gov.in).
- **[openrouteservice](https://openrouteservice.org)**: driving-time zones. © openrouteservice.org by HeiGIT | Map data © OpenStreetMap contributors.
- **[WorldPop](https://www.worldpop.org)**: 2026 population estimates (University of Southampton), CC BY 4.0.
- **[geoBoundaries](https://www.geoboundaries.org)**: district and mandal names for each population square (William & Mary geoLab).

The files in `data/` that are derived from OpenStreetMap (`facilities_*`, `cache/districts.json`) are made available under the ODbL: © OpenStreetMap contributors. The code is licensed under the Apache License 2.0 (`LICENSE`).
