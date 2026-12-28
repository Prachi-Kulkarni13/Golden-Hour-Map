# Golden Hour Map – Telangana: dashboard (Streamlit)
# Reads only files already in the Drive folder "Golden Hour Map - Facilities Pipeline". No API key, no live requests.
# Run it with the launcher notebook (notebooks/Task 6 - Dashboard) or on Streamlit Community Cloud (reads ./data).
# Design: "control panel" layout (sidebar, switches, KPI cards) + "map explorer" Map page (click a district for its profile).
import gzip, json, math, os
from html import escape
import pandas as pd, altair as alt, folium, shapely, streamlit as st
from shapely.geometry import shape
from streamlit_folium import st_folium

DRIVE_BASE = '/content/drive/MyDrive/Golden Hour Map - Facilities Pipeline'      # Colab (team Drive folder)
REPO_BASE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data')       # GitHub / Streamlit Community Cloud
BASE = os.environ.get('GHM_BASE') or (DRIVE_BASE if os.path.isdir(DRIVE_BASE) else REPO_BASE)
OUT, AN = f'{BASE}/output', f'{BASE}/analysis'
FORM = 'https://docs.google.com/forms/d/e/1FAIpQLScZSr_pHn2_mL_08ixhPQ8E39Tc8inoeGPAZpfKoXiYmjePAw/viewform'
P = 'Pop_2026_500m_Cell'
PAGES = ['Overview', 'Map', 'Underserved areas', 'Simulator', 'Changes', 'Data health', 'About']
# Colour-blind-safe palettes: cream -> dark orange for gaps, blues for coverage/hospitals, purple for suggested sites.
GAP = [(0.5, '#fff7e6', '< 0.5%'), (3, '#fde4b8', '0.5–3%'), (10, '#f9b36b', '3–10%'), (20, '#e8743b', '10–20%'), (101, '#a8381b', '> 20%')]
BANDS = [('≤ 15 min', '#1d4ed8'), ('15–30 min', '#60a5fa'), ('30–60 min', '#bfdbfe'), ('> 60 min', '#f59e0b')]
LEVEL_COLOURS = {'Trauma-capable': '#1e3a8a', 'Emergency-confirmed': '#2563eb', 'Likely emergency': '#93c5fd'}
FAR_COLOUR, SITE_COLOUR, COMMUNITY_COLOUR, BLUE = '#7c2d12', '#6d28d9', '#0f766e', '#1d4ed8'
# Data sources, shown as bullets in every page footer (short text) and on the About page (full text).
SOURCES = [
    {'name': 'OpenStreetMap', 'url': 'https://www.openstreetmap.org/copyright',
     'short': 'free, volunteer-built map of the world. Used for hospital locations, roads, district boundaries and place search',
     'long': 'A free map of the world built by volunteers. We use it for hospital and clinic locations, the road network (through '
             'openrouteservice), district boundaries, and place-name search (Nominatim) to locate hospitals from their addresses.',
     'credit': '© OpenStreetMap contributors, Open Database License (ODbL)'},
    {'name': 'Ayushman Bharat PM-JAY hospital list', 'url': 'https://hospitals.pmjay.gov.in/Search/empnlWorkFlow.htm?actionFlag=ViewRegisteredHosptlsNew',
     'short': "the Government of India's public health insurance scheme (run by the National Health Authority). Its list of "
              'empanelled hospitals shows which hospitals are approved for trauma, burns and emergency care (our copy: 15 Dec 2026)',
     'long': "PM-JAY (Pradhan Mantri Jan Arogya Yojana) is the Government of India's public health insurance scheme, run by the "
             'National Health Authority (NHA). Hospitals join (are \'empanelled\') for specific specialties. We use the official '
             'list of empanelled hospitals in Telangana (downloaded on 15 Dec 2026 from the PM-JAY hospital search) to tell which '
             'hospitals can treat trauma (polytrauma and burns specialties) and emergencies. We also spot-checked hospitals on the '
             'NHA HEM 2.0 portal (hem.nha.gov.in). Scheme information: pmjay.gov.in.',
     'credit': 'Public data from the National Health Authority, Government of India'},
    {'name': 'openrouteservice', 'url': 'https://openrouteservice.org',
     'short': 'route-planning service by HeiGIT. Used to draw the 15/30/60-minute driving zones around each hospital',
     'long': 'A route-planning service run by HeiGIT (Heidelberg Institute for Geoinformation Technology) on OpenStreetMap roads. '
             'We use it to calculate the area reachable by car within 15, 30 and 60 minutes of each hospital, and for some address searches.',
     'credit': '© openrouteservice.org by HeiGIT | Map data © OpenStreetMap contributors (CC BY-SA 4.0)'},
    {'name': 'WorldPop', 'url': 'https://www.worldpop.org',
     'short': 'population estimates (University of Southampton). Used to count how many people live in each 500 m square',
     'long': 'A research programme at the University of Southampton that estimates where people live. We use its 2026 estimates, '
             'added up into 500 m squares (2.9 lakh squares for Telangana). These are model estimates, not census counts.',
     'credit': 'CC BY 4.0'},
    {'name': 'geoBoundaries', 'url': 'https://www.geoboundaries.org',
     'short': 'open map of administrative boundaries (William & Mary geoLab). Used to give each population square its district and mandal name',
     'long': 'An open database of administrative boundaries from the William & Mary geoLab. Its India district (ADM2) and sub-district '
             '(ADM3, mandal) boundaries were used to label each 500 m population square with its district and mandal.',
     'credit': 'geoBoundaries India ADM2/ADM3, licence as given by the original source (CC BY 2.5 India / ODbL 1.0)'},
]
DISCLAIMER = 'Planning estimates only. Not for emergency navigation. In an emergency call 112 / 108.'
SCEN_SHORT = {'trauma': 'Trauma care', 'main': 'Any emergency care'}
SCEN_LABEL = {'trauma': 'Trauma-capable hospitals', 'main': 'All emergency-capable hospitals'}
CHIP = {'blue': ('#eff6ff', '#1d4ed8'), 'amber': ('#fffbeb', '#b45309'), 'orange': ('#fff7ed', '#c2410c'),
        'violet': ('#f5f3ff', '#6d28d9'), 'green': ('#ecfdf5', '#047857'), 'grey': ('#f3f4f6', '#374151')}

CSS = """<style>
html, body, .stApp, .stMarkdown, .stMarkdown p, .stMarkdown li, label, input, textarea, .stHtml { font-family: Inter, "Segoe UI", Roboto, system-ui, -apple-system, sans-serif; }
[data-testid="stIconMaterial"], .material-symbols-rounded { font-family: "Material Symbols Rounded" !important; }
.filters { margin: 2px 0 4px 0; }
.block-container { padding-top: 1.4rem; padding-bottom: 2rem; max-width: 1440px; }
[data-testid="stSidebar"] { background: #f9fafb; border-right: 1px solid #e5e7eb; }
[data-testid="stSidebar"] [role="radiogroup"] { gap: 2px; }
[data-testid="stSidebar"] [role="radiogroup"] label { width: 100%; padding: 7px 10px; border-radius: 8px; margin: 0; }
[data-testid="stSidebar"] [role="radiogroup"] label:hover { background: #f1f3f5; }
[data-testid="stSidebar"] [role="radiogroup"] label:has(input:checked) { background: #ffffff; box-shadow: 0 1px 2px rgba(16,24,40,.08), 0 0 0 1px #e5e7eb; }
[data-testid="stSidebar"] [role="radiogroup"] label:has(input:checked) p { font-weight: 600; color: #111827; }
[data-testid="stSidebar"] [role="radiogroup"] label > div:first-child { display: none; }
[data-testid="stVerticalBlockBorderWrapper"] { border-radius: 12px !important; border-color: #e5e7eb !important; background: #ffffff; }
.brand { display: flex; gap: 10px; align-items: center; margin: 0 0 6px 2px; }
.brand .logo { width: 34px; height: 34px; border-radius: 9px; background: #1d4ed8; display: grid; place-items: center; font-size: 18px; }
.brand b { font-size: 16px; color: #111827; display: block; line-height: 1.2; }
.brand span { font-size: 12px; color: #6b7280; }
.ph h1 { font-size: 26px; font-weight: 650; color: #111827; margin: 0; padding: 0; line-height: 1.25; }
.ph p { font-size: 14px; color: #6b7280; margin: 4px 0 0 0; }
.headline { font-size: 20px; font-weight: 500; line-height: 1.45; letter-spacing: -0.01em; color: #111827; background: #f8fafc;
            border: 1px solid #e5e7eb; border-left: 4px solid #1d4ed8; border-radius: 10px; padding: 14px 18px; }
.headline em { font-style: normal; color: #a8381b; }
.kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 12px; }
.kpi { border: 1px solid #e5e7eb; border-radius: 12px; background: #fff; padding: 14px 16px; }
.kpi .l { font-size: 13px; color: #6b7280; }
.kpi .v { font-size: 28px; font-weight: 650; color: #111827; line-height: 1.2; margin-top: 4px; font-variant-numeric: tabular-nums; }
.kpi .v.s { font-size: 19px; line-height: 1.35; margin-top: 6px; }
.kpi .v.red { color: #a8381b; }
.kpi .f { margin-top: 8px; font-size: 12px; color: #6b7280; display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
.chip { padding: 2px 7px; border-radius: 6px; font-size: 12px; font-weight: 500; white-space: nowrap; }
.kpis.compact .kpi { padding: 10px 14px; } .kpis.compact .kpi .v { font-size: 21px; }
.strip { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); border: 1px solid #e5e7eb; border-radius: 12px; background: #f9fafb; }
.strip > div { padding: 10px 14px; border-right: 1px solid #e5e7eb; }
.strip > div:last-child { border-right: none; }
.strip .l { font-size: 12px; color: #6b7280; } .strip .v { font-size: 20px; font-weight: 650; color: #111827; font-variant-numeric: tabular-nums; }
.ct { font-size: 15px; font-weight: 600; color: #111827; margin: 0 0 2px 0; }
.cs { font-size: 13px; color: #6b7280; margin: 0 0 8px 0; }
.rows .r { margin: 0 0 11px 0; }
.rows .t { display: flex; justify-content: space-between; font-size: 14px; color: #374151; }
.rows .t b { color: #111827; font-variant-numeric: tabular-nums; }
.track { position: relative; height: 7px; border-radius: 99px; background: #f1f3f5; margin-top: 4px; overflow: hidden; }
.track > div { position: absolute; top: 0; bottom: 0; left: 0; border-radius: 99px; }
.stack { display: flex; height: 28px; border-radius: 7px; overflow: hidden; margin: 3px 0 12px 0; }
.stack > div { display: flex; align-items: center; justify-content: center; font-size: 12px; font-variant-numeric: tabular-nums; }
.key { display: flex; flex-wrap: wrap; gap: 4px 14px; font-size: 12px; color: #4b5563; align-items: center; }
.key i { display: inline-block; width: 11px; height: 11px; border-radius: 3px; margin-right: 5px; vertical-align: -1px; border: 1px solid rgba(0,0,0,.08); }
.key i.dot { border-radius: 50%; }
.svgmap svg { width: 100%; height: auto; display: block; }
.svgmap path:hover { stroke: #111827; stroke-width: 1.6; }
table.tb { width: 100%; border-collapse: collapse; font-size: 14px; }
table.tb th { text-align: left; font-size: 12px; font-weight: 500; color: #6b7280; background: #f9fafb; padding: 8px 10px; border-bottom: 1px solid #e5e7eb; }
table.tb td { padding: 8px 10px; border-bottom: 1px solid #f1f3f5; color: #374151; font-variant-numeric: tabular-nums; }
table.tb .n { text-align: right; }
.eyebrow { font-size: 11px; letter-spacing: .08em; text-transform: uppercase; color: #6b7280; }
.pname { font-size: 22px; font-weight: 650; color: #111827; margin: 2px 0; }
.mini { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin: 12px 0; }
.mini > div { background: #f9fafb; border: 1px solid #eef0f3; border-radius: 10px; padding: 10px 12px; }
.mini .l { font-size: 12px; color: #6b7280; } .mini .v { font-size: 24px; font-weight: 650; color: #111827; font-variant-numeric: tabular-nums; }
.mini .v small { font-size: 13px; color: #6b7280; font-weight: 400; }
.note { background: #f5f3ff; border: 1px solid #ddd6fe; color: #5b21b6; border-radius: 10px; padding: 10px 12px; font-size: 14px; margin-top: 10px; }
.note.grey { background: #f9fafb; border-color: #e5e7eb; color: #4b5563; }
.info { background: #eff6ff; border: 1px solid #dbeafe; color: #1e3a8a; border-radius: 10px; padding: 12px 14px; font-size: 14px; }
.ok { background: #ecfdf5; border: 1px solid #a7f3d0; color: #065f46; border-radius: 10px; padding: 12px 14px; font-size: 14px; }
.bad { background: #fef2f2; border: 1px solid #fecaca; color: #991b1b; border-radius: 10px; padding: 12px 14px; font-size: 14px; }
.st-key-foot { border-top: 1px solid #e5e7eb; margin-top: 14px; padding-top: 8px; }
.st-key-foot p, .st-key-foot li { font-size: 12.5px !important; color: #6b7280; margin-bottom: 2px; }
.st-key-foot strong { color: #374151; }
.updated { font-size: 12px; color: #6b7280; margin: 4px 2px; }
.updated b { color: #111827; font-weight: 600; }
/* the (i) explainer: click to open, click again to close (no JavaScript) */
.kpi, .mini > div, .tt { position: relative; }
.kpi .l, .mini .l, .tt .ct { padding-right: 26px; }
details.ii > summary { position: absolute; top: 10px; right: 10px; list-style: none; cursor: pointer; width: 19px; height: 19px;
                       border-radius: 50%; border: 1px solid #cbd5e1; color: #64748b; background: #fff; font: italic 600 12px/17px Georgia, serif;
                       text-align: center; user-select: none; }
.tt details.ii > summary { top: 0; right: 0; }
details.ii > summary::-webkit-details-marker { display: none; }
details.ii > summary:hover { border-color: #1d4ed8; color: #1d4ed8; }
details.ii[open] > summary { background: #1d4ed8; border-color: #1d4ed8; color: #fff; }
details.ii > div { margin: 8px 0 6px 0; background: #f8fafc; border: 1px solid #e5e7eb; border-radius: 8px; padding: 9px 11px;
                   font-size: 12.5px; line-height: 1.5; color: #374151; font-weight: 400; }
</style>"""


# ---------------------------------------------------------------- small helpers
def inr(n):
    """Indian digit grouping: 2,00,686."""
    s = str(int(round(float(n))))
    head, tail = s[:-3], s[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:]); head = head[:-2]
    return ','.join(([head] if head else []) + groups + [tail])


def lakh(v):
    return f'{v / 1e7:.2f} crore' if v >= 1e7 else f'{v / 1e5:.1f} lakh'


def gap_colour(pct_out):
    return next(c for t, c, _ in GAP if pct_out < t)


def chip(text, tone):
    bg, fg = CHIP[tone]
    return f'<span class="chip" style="background:{bg};color:{fg}">{text}</span>'


def info(text):
    """The (i) button: a native <details> element, so it works without JavaScript."""
    return f'<details class="ii"><summary title="What does this mean?">i</summary><div>{text}</div></details>' if text else ''


def kpi(label, value, sub='', tag=None, small=False, red=False, tip=None):
    cls = 'v' + (' s' if small else '') + (' red' if red else '')
    return (f'<div class="kpi"><div class="l">{label}</div>{info(tip)}<div class="{cls}">{value}</div>'
            + (f'<div class="f">{chip(*tag) if tag else ""}<span>{sub}</span></div>' if (sub or tag) else '') + '</div>')


def kpi_row(cards, compact=False):
    st.html(f'<div class="kpis{" compact" if compact else ""}">{"".join(cards)}</div>')


def header(title, sub=''):
    st.html(f'<div class="ph"><h1>{title}</h1><p>{sub}</p></div>')


def card_title(title, sub='', tip=None):
    st.html(f'<div class="tt"><div class="ct">{title}</div>{info(tip)}' + (f'<div class="cs">{sub}</div>' if sub else '') + '</div>')


def gap_key(what='trauma care', extra=''):
    items = ''.join(f'<span><i style="background:{c}"></i>{l}</span>' for _, c, l in GAP)
    return f'<div class="key"><span>People more than 60 min from {what}:</span>{items}{extra}</div>'


def band_key():
    return '<div class="key">' + ''.join(f'<span><i style="background:{c}"></i>{l}</span>' for l, c in BANDS) + '</div>'


def stack_bar(x, label):
    vals = [x.pop_15, x.pop_30 - x.pop_15, x.pop_60 - x.pop_30, x.pop_outside_60]
    segs = ''.join(f'<div style="width:{100 * v / x.pop_total:.2f}%;background:{c};color:{"#fff" if i == 0 else "#111827"}" '
                   f'title="{l}: {100 * v / x.pop_total:.1f}%">{f"{100 * v / x.pop_total:.0f}%" if 100 * v / x.pop_total >= 6 else ""}</div>'
                   for i, (v, (l, c)) in enumerate(zip(vals, BANDS)))
    return f'<div style="font-size:12px;color:#6b7280">{label}</div><div class="stack">{segs}</div>'


def bar_rows(items, colour=BLUE):
    """items: (label, value_text, pct 0-100)."""
    return '<div class="rows">' + ''.join(
        f'<div class="r"><div class="t"><span>{escape(l)}</span><b>{v}</b></div>'
        f'<div class="track"><div style="width:{p:.1f}%;background:{colour}"></div></div></div>' for l, v, p in items) + '</div>'


def footer():
    with st.container(key='foot'):
        st.markdown(f'**{DISCLAIMER}**\n\n**Data sources and credits** (more on the About page)\n'
                    + '\n'.join(f"- **[{s['name']}]({s['url']})**: {s['short']}. {s['credit']}." for s in SOURCES)
                    + f'\n- **[Community reports]({FORM})**: hospitals that users report as missing. Shown on the map after checks; '
                      'not counted in coverage.')


def tidy(chart):
    return chart.configure_view(strokeWidth=0).configure_axis(gridColor='#eef0f3', domainColor='#e5e7eb', tickColor='#e5e7eb',
                                                              labelColor='#6b7280', titleColor='#6b7280', labelFontSize=12, titleFontSize=12)


# ---------------------------------------------------------------- data (loaded once, then cached)
@st.cache_resource   # loaded once and shared (st.cache_data would copy the tables on every page switch)
def load_tables():
    fac = pd.read_csv(f'{BASE}/facilities_CURRENT.csv')
    sens = pd.read_csv(f'{BASE}/facilities_sensitivity_CURRENT.csv')
    cov = pd.read_csv(f'{AN}/coverage_summary.csv')
    pr = pd.read_csv(f'{AN}/priority_ranking.csv')
    top = pd.read_csv(f'{AN}/candidate_sites.csv')
    ranked = pd.read_csv(f'{AN}/candidate_sites_all_ranked.csv')
    curve = pd.read_csv(f'{AN}/new_centres_curve.csv')
    cands = pd.read_csv(f'{AN}/candidates_all.csv')
    report = json.load(open(f'{OUT}/run_report.json'))
    try:
        community = pd.read_csv(f'{OUT}/community_layer.csv')
    except (FileNotFoundError, pd.errors.EmptyDataError):
        community = pd.DataFrame()
    return fac, sens, cov, pr, top, ranked, curve, cands, report, community


@st.cache_resource
def load_cells():
    p = f'{AN}/cell_travel_band.csv'
    return pd.read_csv(p if os.path.exists(p) else p + '.gz')     # the GitHub copy is compressed


@st.cache_resource
def load_zones():
    z = {}
    p = f'{AN}/candidate_zones.jsonl'
    for line in (open(p) if os.path.exists(p) else gzip.open(p + '.gz', 'rt')):
        try:
            d = json.loads(line); z[d['blk']] = shape(d['geometry']).buffer(0)
        except ValueError:
            pass
    return z


@st.cache_resource
def load_districts():
    """District outlines, simplified once (~300 m) so maps send ~0.6 MB to the browser instead of ~6 MB."""
    from shapely.geometry import Polygon, mapping
    out = {}
    for name, d in json.load(open(f'{BASE}/cache/districts.json')).items():
        polys = [Polygon([(lon, lat) for lat, lon in r]).buffer(0) for r in d['rings'] if len(r) >= 4]
        out[name] = json.loads(json.dumps(mapping(shapely.union_all(polys).simplify(0.003, preserve_topology=True))))
    return out


def _polys(g):
    return [g['coordinates']] if g['type'] == 'Polygon' else g['coordinates']


@st.cache_resource
def svg_paths(W=560):
    """District outlines as SVG paths (a light, static map: no map library, instant to draw)."""
    D = load_districts()
    pts = [p for g in D.values() for poly in _polys(g) for ring in poly for p in ring]
    x0, x1 = min(p[0] for p in pts), max(p[0] for p in pts)
    y0, y1 = min(p[1] for p in pts), max(p[1] for p in pts)
    H = round(W * (y1 - y0) / ((x1 - x0) * math.cos(math.radians(18))))
    X = lambda x: (x - x0) / (x1 - x0) * (W - 8) + 4
    Y = lambda y: (y1 - y) / (y1 - y0) * (H - 8) + 4
    paths = {n: ' '.join('M' + 'L'.join(f'{X(p[0]):.1f},{Y(p[1]):.1f}' for p in ring) + 'Z' for poly in _polys(g) for ring in poly)
             for n, g in D.items()}
    return paths, W, H, X, Y


def svg_map(fill, tip, sites=None):
    paths, W, H, X, Y = svg_paths()
    body = ''.join(f'<path d="{d}" fill="{fill(n)}" fill-rule="evenodd" stroke="#ffffff" stroke-width="0.9"><title>{escape(tip(n))}</title></path>'
                   for n, d in paths.items())
    if sites is not None:
        body += ''.join(f'<g><title>{escape(f"Suggested site #{r.rank}: {r.Mandal} ({r.District}), +{inr(r.new_people_60)} people")}</title>'
                        f'<circle cx="{X(r.lon):.1f}" cy="{Y(r.lat):.1f}" r="9" fill="{SITE_COLOUR}" stroke="#fff" stroke-width="1.5"/>'
                        f'<text x="{X(r.lon):.1f}" y="{Y(r.lat) + 4:.1f}" text-anchor="middle" fill="#fff" font-size="11" font-weight="600">{r.rank}</text></g>'
                        for r in sites.itertuples())
    return (f'<!doctype html><html><head><meta charset="utf-8"><style>html,body{{margin:0;padding:0;background:#fff}}'
            f'svg{{width:100%;height:auto;display:block}}path:hover{{stroke:#111827;stroke-width:1.6}}'
            f'text{{font-family:Inter,"Segoe UI",Roboto,sans-serif;pointer-events:none}}</style></head><body>'
            f'<svg viewBox="0 0 {W} {H}" xmlns="http://www.w3.org/2000/svg">{body}</svg></body></html>')


def show_svg_map(doc):
    """st.html removes SVG, so the map is shown in a small iframe (st.iframe; older Streamlit: components.html)."""
    _, W, H, _, _ = svg_paths()
    if hasattr(st, 'iframe'):
        st.iframe(doc, height='content')
    else:
        import streamlit.components.v1 as components
        components.html(doc, height=int(H * 1.15))


def points_layer(lons, lats, tips, radii, colours):
    """Many points as ONE map layer (much faster than one map object per point)."""
    return {'type': 'FeatureCollection', 'features': [
        {'type': 'Feature', 'properties': {'tip': t, 'r': float(r), 'c': c}, 'geometry': {'type': 'Point', 'coordinates': [round(float(x), 4), round(float(y), 4)]}}
        for x, y, t, r, c in zip(lons, lats, tips, radii, colours)]}


@st.cache_resource
def far_blocks(band_col):
    """People more than 60 min away, grouped into ~5 km blocks (drawing all 294,921 squares would be too slow)."""
    c = load_cells()
    f = c[c[band_col] == '> 60 min']
    g = f.assign(bx=(f.Lon / 0.05).round() * 0.05, by=(f.Lat / 0.05).round() * 0.05).groupby(['bx', 'by'])[P].sum().reset_index()
    return points_layer(g.bx, g.by, [f'{inr(v)} people > 60 min' for v in g[P]], [min(7, 1 + v ** 0.5 / 22) for v in g[P]], [FAR_COLOUR] * len(g))


def add_points(m, layer, weight=0, opacity=0.45, stroke=None):
    folium.GeoJson(layer, marker=folium.CircleMarker(),
                   style_function=lambda f, w=weight, o=opacity, s=stroke: {
                       'radius': f['properties']['r'], 'color': s or f['properties']['c'], 'fillColor': f['properties']['c'],
                       'weight': w, 'fill': True, 'fillOpacity': o},
                   tooltip=folium.GeoJsonTooltip(fields=['tip'], labels=False)).add_to(m)


def base_map(fill=None, tooltip=None, opacity=0.7):
    m = folium.Map(location=[17.9, 79.1], zoom_start=7, tiles=None, prefer_canvas=True)   # no outside tiles: OSM blocks them, CARTO needs a key
    m.get_root().header.add_child(folium.Element('<style>.leaflet-container{background:#f8fafc}</style>'))
    feats = [{'type': 'Feature', 'properties': {'dname': n, 'tip': tooltip(n) if tooltip else n, 'fill': fill(n) if fill else '#ffffff'}, 'geometry': g}
             for n, g in load_districts().items()]
    folium.GeoJson({'type': 'FeatureCollection', 'features': feats},     # all 33 districts as ONE layer
                   style_function=lambda f, o=opacity: {'fillColor': f['properties']['fill'], 'color': '#9ca3af', 'weight': 0.8, 'fillOpacity': o},
                   highlight_function=lambda f: {'weight': 2.2, 'color': '#111827'},
                   tooltip=folium.GeoJsonTooltip(fields=['tip'], labels=False)).add_to(m)
    return m


def site_marker(m, lat, lon, text, tip):
    html = (f'<div style="width:22px;height:22px;border-radius:50%;background:{SITE_COLOUR};color:#fff;font:600 11px sans-serif;'
            f'display:flex;align-items:center;justify-content:center;border:1.5px solid #fff;box-shadow:0 1px 3px rgba(0,0,0,.35)">{text}</div>')
    folium.Marker([lat, lon], icon=folium.DivIcon(html=html, icon_size=(22, 22), icon_anchor=(11, 11)), tooltip=tip).add_to(m)


@st.cache_resource
def facility_layer(scen):
    f = main_fac[main_fac.in_trauma == True] if scen == 'trauma' else main_fac
    tips = [f'{r.name} – {r.level}' + (' (outside Telangana)' if r.outside_state == True else '') for r in f.itertuples()]
    return points_layer(f.lon, f.lat, tips, [4 if l == 'Trauma-capable' else 3 for l in f.level], [LEVEL_COLOURS.get(l, '#777') for l in f.level])


def curve_chart(height=280):
    c = curve
    x = alt.X('new_centres:Q', title='Number of new trauma centres')
    y = alt.Y('trauma_pct_60:Q', title='% within 60 min of trauma care',
              scale=alt.Scale(domain=[math.floor(c.trauma_pct_60.min() * 2) / 2, round(c.trauma_pct_60.max() + 0.3, 1)]))
    tip = [alt.Tooltip('new_centres:Q', title='New centres'), alt.Tooltip('trauma_pct_60:Q', title='% within 60 min'),
           alt.Tooltip('people_still_beyond_60:Q', title='People still > 60 min', format=',.0f')]
    hits = [(x_, c[c.trauma_pct_60 >= x_].new_centres.min()) for x_ in (97.0, 97.5, 98.0)]
    marks = pd.DataFrame([{'new_centres': int(n), 'trauma_pct_60': x_, 'label': f'{int(n)} centres → {x_}%'} for x_, n in hits if pd.notna(n)])
    ceil = c.trauma_pct_60.iloc[-1]
    notes = pd.DataFrame([{'new_centres': c.new_centres.max(), 'trauma_pct_60': ceil, 'label': f'ceiling {ceil}% (all {len(ranked)} useful sites)'}])
    today = pd.DataFrame([{'new_centres': 0, 'trauma_pct_60': c.trauma_pct_60.iloc[0], 'label': f'today {c.trauma_pct_60.iloc[0]}%'}])
    layers = [alt.Chart(notes).mark_rule(strokeDash=[4, 4], color='#9ca3af').encode(y=y),
              alt.Chart(notes).mark_text(align='right', dy=-8, color='#6b7280', fontSize=12).encode(x=x, y=y, text='label:N'),
              alt.Chart(c).mark_line(color=SITE_COLOUR, strokeWidth=2.5).encode(x=x, y=y),
              alt.Chart(c).mark_circle(size=50, opacity=0).encode(x=x, y=y, tooltip=tip),
              alt.Chart(today).mark_text(align='left', dx=6, dy=10, color='#374151', fontSize=12).encode(x=x, y=y, text='label:N')]
    if len(marks):
        layers += [alt.Chart(marks).mark_circle(size=70, color=SITE_COLOUR, opacity=1).encode(x=x, y=y),
                   alt.Chart(marks).mark_text(align='left', dx=8, dy=14, color='#374151', fontSize=12).encode(x=x, y=y, text='label:N')]
    return tidy(alt.layer(*layers).properties(height=height)), hits


def sites_table(rows):
    body = ''.join(f'<tr><td style="color:#6b7280">{r.rank}</td><td style="color:#111827">{escape(str(r.Mandal))}</td><td>{escape(str(r.District))}</td>'
                   f'<td class="n">+{inr(r.new_people_60)}</td><td class="n" style="color:#6b7280">{inr(r.cumulative_new_people_60)}</td></tr>'
                   for r in rows.itertuples())
    return ('<table class="tb"><thead><tr><th>#</th><th>Area (mandal)</th><th>District</th><th class="n">People newly within 60 min</th>'
            f'<th class="n">Running total</th></tr></thead><tbody>{body}</tbody></table>')


# ---------------------------------------------------------------- shared numbers
fac, sens, cov, pr, top, ranked, curve, cands, report, community = load_tables()
state = cov[cov.level == 'state'].set_index('scenario')
dcov = cov[cov.level == 'district'].set_index(['scenario', 'District'])
dist = cov[cov.level == 'district'].pivot_table(index='District', columns='scenario', values='pct_60')
dist_out = cov[(cov.level == 'district') & (cov.scenario == 'trauma')].set_index('District').pop_outside_60
main_fac = fac[fac.in_main == True]
ins = main_fac[main_fac.outside_state != True]
dpr = pr[pr.level == 'district'].sort_values('priority_index', ascending=False).reset_index(drop=True)
mpr = pr[pr.level == 'mandal']
crore = state.loc['main', 'pop_total'] / 1e7


def dpct(scen, d, band):
    r = dcov.loc[(scen, d)]
    return float(r.pct_60) if band == 60 else round(100 * r[f'pop_{band}'] / r.pop_total, 1)


def pct_out(d, scen):
    r = dcov.loc[(scen, d)]
    return 100 * r.pop_outside_60 / r.pop_total


def dist_tip(n):
    return (f"{n}: {dist.loc[n, 'trauma']:.1f}% within 60 min of trauma care, {dist.loc[n, 'main']:.1f}% of any emergency care; "
            f"{inr(dist_out.get(n, 0))} people > 60 min from trauma care") if n in dist.index else n


st.set_page_config(page_title='Golden Hour Map – Telangana', page_icon='🚑', layout='wide')
st.html(CSS)
st.sidebar.html('<div class="brand"><div class="logo">🚑</div><div><b>Golden Hour Map</b><span>Telangana · emergency care by road</span></div></div>')
page = st.sidebar.radio('Page', PAGES, label_visibility='collapsed')
st.sidebar.link_button('➕ Report a missing hospital', FORM, width='stretch')
st.sidebar.html(f"<div class='updated'>Last updated <b>{pd.Timestamp(report['run_date']):%d %b %Y}</b><br>Data refreshes automatically every month.</div>")

TIP_BAND = ('Share of Telangana\'s people (WorldPop 2026 estimates) who live where the nearest {h} can be reached by car within '
            '{b} minutes, using typical road speeds without traffic. Hospitals just across the state border count too, because '
            'people do cross the border for care.')
MANDAL_DEF = ('A <b>mandal</b> is a sub-division of a district and the local unit of government in Telangana (like a tehsil or taluk in '
              'other states). Each mandal is a group of villages and towns, run by a Mandal Revenue Officer. Telangana\'s 33 districts '
              'have about 610–620 mandals.')
TIP_HOSP = ('<b>Trauma care</b> = hospitals approved under PM-JAY for polytrauma or burns, plus major government hospitals (district, '
            'general and teaching hospitals), which can treat serious injuries. <b>Any emergency care</b> = trauma-capable hospitals plus '
            'hospitals with other public evidence of emergency services: PM-JAY emergency-room or ICU specialties, an "emergency" tag in '
            'OpenStreetMap, 24/7 opening hours, government area or community hospitals, or names such as "multi-speciality" or "trauma".')

# ---------------------------------------------------------------- Overview
if page == 'Overview':
    t, m, s = state.loc['trauma'], state.loc['main'], state.loc['sensitivity']
    header('Overview', f'Telangana · {crore:.2f} crore people · {len(ins)} emergency-capable hospitals '
                       f'({int((ins.in_trauma == True).sum())} trauma-capable)')
    top2 = dist_out.sort_values(ascending=False).head(2)
    st.html(f'<div class="headline">{round(t.pct_60)} in every 100 people in Telangana can reach trauma care within an hour by road, '
            f'but <em>{lakh(t.pop_outside_60)} cannot</em>; {100 * top2.sum() / t.pop_outside_60:.0f}% of them live in '
            f'{top2.index[0]} and {top2.index[1]}.</div>')
    with st.container(key='ov_filters'):
        a, b, _ = st.columns([1.6, 1.4, 1], vertical_alignment='bottom')
        scen = a.segmented_control('Hospitals', ['trauma', 'main'], default='trauma', format_func=SCEN_SHORT.get, key='ov_scen') or 'trauma'
        band = b.segmented_control('Reached within', [15, 30, 60], default=60, format_func=lambda v: f'{v} min', key='ov_band') or 60

    x, o = state.loc[scen], state.loc['main' if scen == 'trauma' else 'trauma']
    oname = SCEN_SHORT['main' if scen == 'trauma' else 'trauma'].lower()
    pw, po = 100 * x[f'pop_{band}'] / x.pop_total, 100 * o[f'pop_{band}'] / o.pop_total
    worst = sorted(dist.index, key=lambda d: dpct(scen, d, band))
    c10 = curve[curve.new_centres == len(top)].trauma_pct_60
    c10 = c10.iloc[0] if len(c10) else float('nan')
    hname = 'trauma-capable hospital' if scen == 'trauma' else 'emergency-capable hospital'
    kpi_row([
        kpi(f'People within {band} min', f'{pw:.1f}%', f'vs {po:.1f}% for {oname}', (SCEN_SHORT[scen], 'blue'),
            tip=TIP_BAND.format(h=hname, b=band) + f' The grey text compares it with {oname}. Use the switches above to change the '
                'hospital type and time limit. ' + TIP_HOSP),
        kpi(f'People beyond {band} min', lakh(x.pop_total - x[f'pop_{band}']), f'{100 - pw:.1f}% of {crore:.2f} crore people', ('Gap', 'amber'),
            tip=f'Number of people who live more than {band} minutes by car from the nearest {hname}. 1 lakh = 1,00,000 people; '
                '1 crore = 100 lakh. The "golden hour" idea: the first 60 minutes after a serious injury matter most for survival.'),
        kpi('Least-served district', worst[0], f'{dpct(scen, worst[0], band)}% within {band} min', ('Lowest', 'orange'), small=True,
            tip=f'The district with the lowest share of people within {band} minutes of a {hname}. Open the Map page and click '
                'the district for its full profile.'),
        kpi(f'{len(top)} new trauma centres', '+' + lakh(top.cumulative_new_people_60.iloc[-1]), 'more people within 60 min of trauma care',
            (f'{curve.trauma_pct_60.iloc[0]}% → {c10}%', 'violet'),
            tip=f'If new trauma centres were opened at the {len(top)} best sites, this many more people would be within 60 minutes of '
                f'trauma care, raising coverage from {curve.trauma_pct_60.iloc[0]}% to {c10}%. Sites are chosen one at a time, each '
                'time picking the place that reaches the most people not yet covered (a "greedy" search). Each site is a ~5 km area, '
                'not an exact plot. See the Simulator page.')])

    left, right = st.columns([3, 2])
    with left.container(border=True):
        card_title('Where the gaps are', f"Share of each district's people more than 60 min from {SCEN_SHORT[scen].lower()}. "
                                         'Purple circles = best sites for new trauma centres (number = rank).',
                   tip='Each district is coloured by the share of its people who live more than 60 minutes by car from the nearest '
                       f'{hname}: cream = almost everyone is within reach, dark orange = more than 1 in 5 people are not. Hover over '
                       'a district to see its numbers, or over a purple circle to see the suggested site. Colours are chosen to be '
                       'readable for colour-blind people.')
        show_svg_map(svg_map(lambda n: gap_colour(pct_out(n, scen)), dist_tip, top))
        st.html(gap_key(SCEN_SHORT[scen].lower(), f'<span><i class="dot" style="background:{SITE_COLOUR}"></i>Suggested new trauma centre</span>'))
    with right.container(border=True):
        card_title(f'Lowest coverage · within {band} min', f"% of each district's people who can reach {SCEN_SHORT[scen].lower()} "
                                                           f'within {band} minutes. Longer bar = better.',
                   tip=f'The 15 districts with the lowest share of people within {band} minutes of a {hname}, worst first. '
                       'Change the switches at the top to compare hospital types and time limits.')
        st.html(bar_rows([(f'{i + 1}. {d}', f'{dpct(scen, d, band)}%', dpct(scen, d, band)) for i, d in enumerate(worst[:15])]))

    left, right = st.columns([1, 1])
    with left.container(border=True):
        card_title('Travel time to the nearest hospital', f"Share of Telangana's {crore:.2f} crore people by driving time.",
                   tip='Each bar splits all of Telangana\'s people by how long it takes to drive to the nearest hospital of that type: '
                       'dark blue = up to 15 min, mid blue = 15–30 min, light blue = 30–60 min, orange = more than 60 min. '
                       'Small shares are not labelled; hover over a segment to see it. ' + TIP_HOSP)
        st.html(stack_bar(m, 'Any emergency-capable hospital') + stack_bar(t, 'Trauma-capable hospital') + band_key())
        extra = sens[(sens.in_main == True) & sens.coord_accuracy.astype(str).str.startswith('sensitivity')]
        same = 'the same as the main figure' if round(s.pct_60, 1) == round(m.pct_60, 1) else f'vs {m.pct_60:.1f}% in the main figure'
        st.html(f'<div class="note grey">Best case ({len(extra)} hospitals we couldn\'t locate, placed in their district): '
                f'<b>{s.pct_60:.1f}%</b> within 60 min, {same}. Leaving them out doesn\'t change the conclusions '
                '(details on the Data health page).</div>')
    with right.container(border=True):
        lv = ins.level.value_counts()
        n_border = int((main_fac.outside_state == True).sum())
        card_title('Emergency-capable hospitals used', f'{len(ins)} in Telangana, by strength of evidence, + {n_border} just across the border.',
                   tip='How sure we are that each hospital can handle emergencies, from public data. <b>Trauma-capable</b>: approved under '
                       'PM-JAY for polytrauma or burns, or a major government hospital (district, general or teaching hospital). '
                       '<b>Emergency-confirmed</b>: an "emergency" tag in OpenStreetMap or a PM-JAY emergency-room/ICU specialty. '
                       '<b>Likely emergency</b>: e.g. government area or community hospitals (required to run 24x7 emergency services under '
                       'India\'s public health standards), or 24/7 and multi-speciality hospitals. Hospitals just across the border count '
                       'too, because people near the border use them. Each hospital\'s evidence is shown when you hover over it on the Map page.')
        mx = max(lv.max(), 1)
        st.html('<div class="rows">' + ''.join(
            f'<div class="r"><div class="t"><span><i style="display:inline-block;width:10px;height:10px;border-radius:50%;background:{c};'
            f'margin-right:6px"></i>{l}</span><b>{int(lv.get(l, 0))}</b></div><div class="track"><div style="width:{100 * lv.get(l, 0) / mx:.1f}%;'
            f'background:{c}"></div></div></div>' for l, c in LEVEL_COLOURS.items()) + '</div>')
        st.html('<div class="note grey">See how many new trauma centres are needed, and try your own combinations, on the '
                '<b>Simulator</b> page.</div>')

    with st.container(border=True):
        card_title(f'Best {len(top)} sites for new trauma centres', 'Try your own combinations on the Simulator page.',
                   tip='"People newly within 60 min" counts only people not already reached by a higher-ranked site, so the numbers '
                       'can be added up (that is the running total). ' + MANDAL_DEF + ' Choosing the actual '
                       'building or plot is for planners.')
        st.html(sites_table(top))
    footer()

# ---------------------------------------------------------------- Map (map explorer)
elif page == 'Map':
    header('Map', 'Click any district to open its profile. Hover over districts, hospitals and dots for details.')
    with st.container(key='map_filters'):
        a, b, _ = st.columns([1.4, 2.4, 0.6], vertical_alignment='bottom')
        scen = a.segmented_control('Colour districts by', ['trauma', 'main'], default='trauma', format_func=SCEN_SHORT.get, key='map_scen') or 'trauma'
        layers = b.pills('Show on map', ['Hospitals', 'People > 60 min', 'Suggested sites'], selection_mode='multi',
                         default=['Hospitals', 'People > 60 min', 'Suggested sites'], key='map_layers') or []
    t, m = state.loc['trauma'], state.loc['main']
    kpi_row([kpi('Trauma care ≤ 60 min', f'{t.pct_60:.1f}%', tip=TIP_BAND.format(h='trauma-capable hospital', b=60)),
             kpi('Any emergency care ≤ 60 min', f'{m.pct_60:.1f}%', tip=TIP_BAND.format(h='emergency-capable hospital', b=60)),
             kpi('People beyond 60 min (trauma)', lakh(t.pop_outside_60), tip='People who live more than 60 minutes by car from the nearest trauma-capable hospital.'),
             kpi(f'{len(top)} new centres would reach', lakh(top.cumulative_new_people_60.iloc[-1]),
                 tip=f'Extra people brought within 60 minutes of trauma care by new centres at the {len(top)} best sites (see the Simulator page).')],
            compact=True)

    left, right = st.columns([3, 2])
    with left.container(border=True):
        card_title('Gaps, hospitals and suggested sites', '',
                   tip='<b>District colour</b>: share of people more than 60 min from the chosen hospital type (cream = small gap, dark '
                       'orange = big gap). <b>Blue dots</b>: hospitals, darker = stronger evidence of emergency care: Trauma-capable '
                       '(PM-JAY polytrauma/burns or a major government hospital), Emergency-confirmed (emergency tag, or PM-JAY '
                       'emergency-room/ICU specialty), Likely emergency (e.g. government area hospitals, 24/7 or multi-speciality '
                       'hospitals). <b>Brown dots</b>: people more than 60 min away, grouped into ~5 km blocks '
                       '(bigger = more people). <b>Purple numbers</b>: suggested new trauma centres. <b>Green dots</b>: hospitals '
                       'reported by users, not counted in coverage. Scroll to zoom; click a district to see its profile on the right.')
        fm = base_map(fill=lambda n: gap_colour(pct_out(n, scen)), tooltip=dist_tip, opacity=0.75)
        if 'People > 60 min' in layers:
            add_points(fm, far_blocks(f'band_{scen}'), opacity=0.5)
        if 'Hospitals' in layers:
            add_points(fm, facility_layer(scen), weight=0.8, opacity=0.95, stroke='#ffffff')
            if len(community):
                add_points(fm, points_layer(community.lon, community.lat, [f'{n} – community-reported (not counted in coverage)' for n in community.name],
                                            [4] * len(community), [COMMUNITY_COLOUR] * len(community)), weight=0.8, opacity=0.95, stroke='#ffffff')
        if 'Suggested sites' in layers:
            for r in top.itertuples():
                site_marker(fm, r.lat, r.lon, r.rank, f'Suggested site #{r.rank}: {r.Mandal} ({r.District}), +{inr(r.new_people_60)} people')
        out = st_folium(fm, height=600, use_container_width=True, returned_objects=['last_active_drawing'], key='main_map')
        clicked = ((out or {}).get('last_active_drawing') or {}).get('properties', {}).get('dname')
        if clicked and clicked != st.session_state.get('last_click'):
            st.session_state.last_click = clicked
            st.session_state.district_pick = clicked      # set before the selector below is drawn
        lvk = ''.join(f'<span><i class="dot" style="background:{c}"></i>{l}</span>' for l, c in LEVEL_COLOURS.items())
        st.html(gap_key(SCEN_SHORT[scen].lower()) + f'<div class="key" style="margin-top:6px">{lvk}'
                f'<span><i class="dot" style="background:{FAR_COLOUR}"></i>People > 60 min (bigger = more)</span>'
                f'<span><i class="dot" style="background:{SITE_COLOUR}"></i>Suggested site (number = rank)</span>'
                f'<span><i class="dot" style="background:{COMMUNITY_COLOUR}"></i>Community-reported (not in coverage)</span></div>')
        st.caption('Facility categories are evidence levels from public data, not verdicts about any named hospital.')

    with right.container(border=True):
        names = list(dpr.District)
        d = st.selectbox('District (or click the map)', names, key='district_pick',
                         format_func=lambda n: f'#{names.index(n) + 1}  {n}')
        tr, mn = dcov.loc[('trauma', d)], dcov.loc[('main', d)]
        f = ins[ins.district == d]
        rank = names.index(d) + 1
        pi = dpr.priority_index.iloc[rank - 1]
        reach = ''.join(
            f'<div class="r"><div class="t"><span>within {b_} min</span><b>{dpct("trauma", d, b_)}% · {dpct("main", d, b_)}%</b></div>'
            f'<div class="track" style="height:9px"><div style="width:{dpct("main", d, b_)}%;background:#bfdbfe"></div>'
            f'<div style="width:{dpct("trauma", d, b_)}%;background:{BLUE}"></div></div></div>' for b_ in (15, 30, 60))
        sites = top[top.District == d]
        site_html = (''.join(f'<div class="note"><b>Suggested site #{r.rank}: {escape(str(r.Mandal))}</b><br>would bring {inr(r.new_people_60)} more '
                             f'people within 60 min of trauma care.</div>' for r in sites.itertuples())
                     or f'<div class="note grey">None of the top {len(top)} suggested sites is in this district.</div>')
        mand = mpr[(mpr.District == d) & (mpr.pop_outside_60 > 0)].sort_values('pop_outside_60', ascending=False).head(5)
        mand_html = ('<div class="tt" style="margin-top:14px"><div class="ct">Mandals with the most people beyond 60 min</div>'
                     + info('Mandals (sub-districts) in this district with the most people more than 60 minutes from trauma care, and '
                            'the share of the mandal\'s people that this is. Tiny border pieces of mandals are left out. ' + MANDAL_DEF)
                     + '</div><table class="tb"><thead><tr><th>Mandal</th><th class="n">People</th><th class="n">Share</th></tr></thead><tbody>'
                     + ''.join(f'<tr><td>{escape(str(r.Mandal))}</td><td class="n">{inr(r.pop_outside_60)}</td><td class="n">{r.pct_outside_60:.1f}%</td></tr>'
                               for r in mand.itertuples()) + '</tbody></table>') if len(mand) else \
            '<div class="note grey" style="margin-top:10px">Everyone in this district is within 60 min of trauma care.</div>'
        st.html(f'<div class="tt"><div class="eyebrow">District profile</div>'
                + info('A summary of one district. Pick another from the list above or click it on the map. "Emergency-capable '
                       'hospitals" counts hospitals inside the district only; people can also use hospitals in neighbouring districts, '
                       'which the coverage numbers include.')
                + f'</div><div class="pname">{escape(d)}</div>'
                f'<div class="cs">{inr(tr.pop_total)} people · {len(f)} emergency-capable hospitals ({int((f.in_trauma == True).sum())} trauma-capable)</div>'
                f'<div class="mini"><div><div class="l">Trauma care ≤ 60 min</div>{info("Share of the district’s people within 60 minutes by car of a trauma-capable hospital (inside or outside the district).")}<div class="v">{tr.pct_60:.1f}%</div></div>'
                f'<div><div class="l">People beyond 60 min</div>{info("Number of the district’s people more than 60 minutes from trauma care.")}'
                f'<div class="v" style="color:{"#a8381b" if tr.pop_outside_60 > 0 else "#111827"}">{inr(tr.pop_outside_60)}</div></div>'
                f'<div><div class="l">Priority rank</div>{info("Rank among the 33 districts by Priority Index (0–100): half based on how many people are beyond 60 min of trauma care, half on what share of the district that is. #1 = needs help most.")}'
                f'<div class="v">#{rank} <small>of {len(names)} · index {pi:.1f}</small></div></div>'
                f'<div><div class="l">Any emergency care ≤ 60 min</div>{info("Share of the district’s people within 60 minutes of any emergency-capable hospital (trauma-capable or not).")}<div class="v">{mn.pct_60:.1f}%</div></div></div>'
                f'<div class="tt"><div class="ct">Reach by driving time</div>'
                + info('For 15, 30 and 60 minutes: the share of the district\'s people who can reach trauma care (dark blue, first number) '
                       'and any emergency care (light blue, second number).')
                + f'</div><div class="key" style="margin-bottom:8px"><span><i style="background:{BLUE}"></i>trauma care</span>'
                f'<span><i style="background:#bfdbfe"></i>any emergency care</span></div><div class="rows">{reach}</div>{site_html}{mand_html}')
    footer()

# ---------------------------------------------------------------- Underserved areas
elif page == 'Underserved areas':
    header('Underserved areas', 'Which districts and mandals need help first (trauma care, 60 minutes).')
    t = state.loc['trauma']
    top2 = dist_out.sort_values(ascending=False).head(2)
    kpi_row([
        kpi('Districts below 90%', str(int((dist.trauma < 90).sum())), f'of {len(dist)}: fewer than 90% of people reach trauma care in 60 min', ('Districts', 'blue'),
            tip='Number of districts where fewer than 90 in 100 people can reach a trauma-capable hospital within 60 minutes by car.'),
        kpi('Mandals mostly cut off', str(int((mpr.pct_outside_60 > 50).sum())), f'of {len(mpr)} mandal areas have more than half their people beyond 60 min',
            ('Mandals', 'orange'),
            tip=MANDAL_DEF + ' This counts mandal areas where more than half of the people live more than '
                '60 minutes from trauma care. Small pieces of mandals that spill into a neighbouring district on our maps (because the '
                'mandal and district boundary maps don\'t line up exactly) are left out of the mandal list; their people are still '
                'counted in the district and state numbers.'),
        kpi('Concentration of the gap', f'{100 * top2.sum() / t.pop_outside_60:.0f}%', f'of people beyond 60 min live in {top2.index[0]} and {top2.index[1]}',
            ('2 districts', 'amber'), tip='Share of everyone in Telangana who is more than 60 min from trauma care that lives in just these two districts.'),
        kpi('People beyond 60 min', lakh(t.pop_outside_60), f'{100 - t.pct_60:.1f}% of Telangana', ('Gap', 'amber'),
            tip='People who live more than 60 minutes by car from the nearest trauma-capable hospital.')])
    st.html('<div class="info"><b>Priority Index</b> (0–100) = 0.5 × number of people more than 60 min away (scaled 0–100) + 0.5 × share of '
            'people more than 60 min away (scaled 0–100). High = many people affected <b>and</b> poorly served.</div>')
    level = st.segmented_control('Show', ['district', 'mandal'], default='district', format_func=lambda s_: s_.title() + 's', key='und_level') or 'district'
    if level == 'mandal':
        st.html(f'<div class="note grey" style="margin:0 0 6px 0">{MANDAL_DEF}</div>')
    tbl = pr[pr.level == level].sort_values('priority_index', ascending=False).drop(columns='level')
    left, right = st.columns([2, 3])
    with left.container(border=True):
        card_title(f'Top 15 {level}s by Priority Index', 'Bar colour = share of people beyond 60 min (same scale as the map).',
                   tip=f'The 15 {level}s that need help most. Bar length = Priority Index (the number at the end of the bar). Colour = '
                       'the share of their people more than 60 min from trauma care (cream = small, dark orange = more than 20%). '
                       'Hover over a bar for the number of people.')
        c15 = tbl.head(15).copy()
        c15['name'] = c15.District if level == 'district' else c15.Mandal + ' (' + c15.District + ')'
        c15['colour'] = c15.pct_outside_60.apply(gap_colour)
        base = alt.Chart(c15).encode(y=alt.Y('name:N', sort=None, title=None, axis=alt.Axis(labelLimit=220)),
                                     x=alt.X('priority_index:Q', title='Priority Index', scale=alt.Scale(domain=[0, 110])))
        bars = base.mark_bar(cornerRadiusEnd=3, stroke='#e5b98a', strokeWidth=0.5).encode(
            color=alt.Color('colour:N', scale=None),
            tooltip=[alt.Tooltip('name:N', title=level.title()), alt.Tooltip('priority_index:Q', title='Priority Index', format='.1f'),
                     alt.Tooltip('pop_outside_60:Q', title='People > 60 min', format=',.0f'), alt.Tooltip('pct_outside_60:Q', title='% > 60 min')])
        st.altair_chart(tidy((bars + base.mark_text(align='left', dx=4, color='#374151').encode(text=alt.Text('priority_index:Q', format='.1f')))
                             .properties(height=430)), width='stretch')
    with right.container(border=True):
        card_title(f'All {level}s', 'Sorted by Priority Index. Click a column header to sort.',
                   tip='"People > 60 min" = people more than 60 minutes from trauma care. "% > 60 min" = that number as a share of all '
                       'people there. Use "Download" to get the table as a spreadsheet (CSV).')
        if level == 'mandal':
            pick = st.multiselect('Filter by district', sorted(tbl.District.unique()))
            if pick:
                tbl = tbl[tbl.District.isin(pick)]
        else:
            tbl = tbl.drop(columns='Mandal')
        tbl.insert(0, 'Rank', range(1, len(tbl) + 1))
        cfg = {'priority_index': st.column_config.ProgressColumn('Priority Index', min_value=0, max_value=100, format='%.1f'),
               'pop_outside_60': st.column_config.NumberColumn('People > 60 min', format='%d'),
               'pct_outside_60': st.column_config.NumberColumn('% > 60 min', format='%.1f%%')}
        st.dataframe(tbl, column_config=cfg, hide_index=True, width='stretch', height=420)
        st.download_button('Download this table (CSV)', tbl.to_csv(index=False), file_name=f'priority_{level}s.csv')
    footer()

# ---------------------------------------------------------------- Simulator
elif page == 'Simulator':
    header('New trauma centre simulator', 'See how many people new trauma centres would bring within 60 minutes. All zones were '
                                          'calculated in advance, so this page makes no live requests.')
    cells, zones = load_cells(), load_zones()
    with st.container(border=True):
        card_title('How many new trauma centres are needed?', 'Trauma coverage as the best sites are added one by one.',
                   tip='Each point is the share of people within 60 minutes of trauma care after adding that many new trauma centres at '
                       'the best sites (each time picking the site that reaches the most people not yet covered). The curve flattens '
                       'because the remaining people live in small, scattered pockets. Hover over the line for exact numbers.')
        chart, hits = curve_chart(280)
        st.altair_chart(chart, width='stretch')
        st.html(f'<div class="note grey">Today <b>{curve.trauma_pct_60.iloc[0]}%</b> · '
                + ' · '.join(f'<b>{int(n)}</b> centres → <b>{x_}%</b>' for x_, n in hits if pd.notna(n))
                + f' · all {len(ranked)} useful sites → <b>{curve.trauma_pct_60.iloc[-1]}%</b> (the ceiling). About '
                f'<b>{lakh(curve.people_still_beyond_60.iloc[-1])}</b> people live in small, scattered pockets that new centres can\'t reach; '
                'they need other measures (108 ambulances, roads, stabilisation at primary health centres).</div>')

    cs = cands[cands.blk.isin(list(zones))].reset_index(drop=True)
    rank_of = {}
    for r in ranked.itertuples():
        hit = cs.index[((cs.lat - r.lat).abs() < 1e-4) & ((cs.lon - r.lon).abs() < 1e-4)]
        if len(hit):
            rank_of[int(hit[0])] = int(r.rank)
    order = sorted(cs.index, key=lambda i: rank_of.get(i, 10_000))
    label = {i: (f'#{rank_of[i]} ' if i in rank_of else '') + f'{cs.loc[i, "Mandal"]}, {cs.loc[i, "District"]}' for i in order}
    with st.container(border=True):
        card_title('Try a combination of new centres', '# = rank in the best-sites list.',
                   tip=f'Pick up to 5 of the {len(cs)} candidate sites (the places with the most people beyond 60 minutes). For each one, '
                       'the 60-minute driving zone was calculated in advance; the page counts the people beyond 60 minutes today who '
                       'fall inside the chosen zones. Sites near each other overlap, so their gains don\'t simply add up.')
        c1, c2 = st.columns([2.4, 1.6])
        picks = c1.multiselect('Choose up to 5 locations', order, default=order[:3], format_func=label.get, max_selections=5)
        scen = c2.segmented_control('Compare against', ['trauma', 'main'], default='trauma', format_func=SCEN_SHORT.get, key='sim_scen') or 'trauma'
        if picks:
            band = f'band_{scen}'
            area = shapely.union_all([zones[b_] for b_ in cs.loc[picks, 'blk']])
            far = cells[cells[band] == '> 60 min']
            newly = far[shapely.contains_xy(area, far.Lon.values, far.Lat.values)]
            tot = cells.groupby('District')[P].sum()
            before = cells[cells[band] != '> 60 min'].groupby('District')[P].sum().reindex(tot.index, fill_value=0)
            gain = newly.groupby('District')[P].sum().reindex(tot.index, fill_value=0)
            b_pct, a_pct = 100 * before.sum() / tot.sum(), 100 * (before.sum() + gain.sum()) / tot.sum()
            kpi_row([kpi('People newly within 60 min', inr(gain.sum()), f'with {len(picks)} new centre{"s" if len(picks) > 1 else ""}', ('Gain', 'violet'),
                         tip='People who are more than 60 minutes from care today but would be within 60 minutes of at least one of the chosen sites.'),
                     kpi('Telangana within 60 min', f'{a_pct:.1f}%', f'today {b_pct:.1f}%', (f'{a_pct - b_pct:+.1f} pts', 'green'),
                         tip='Share of all Telangana\'s people within 60 minutes after adding the chosen sites. "pts" = percentage points.'),
                     kpi('Today', f'{b_pct:.1f}%', SCEN_LABEL[scen].lower(), (SCEN_SHORT[scen], 'blue'),
                         tip='Share of people within 60 minutes today, before any new centres.')])
            l2, r2 = st.columns([3, 2])
            with l2:
                card_title('Where the chosen sites help', '', tip='Purple areas = 60-minute driving zones of the chosen sites. Brown dots = '
                                                                  'people more than 60 min away today (~5 km blocks, bigger = more). '
                                                                  'Dots inside purple areas are the people who would gain.')
                fm = base_map(opacity=0.0)
                add_points(fm, far_blocks(band), opacity=0.5)
                folium.GeoJson(shapely.geometry.mapping(area.simplify(0.002)),
                               style_function=lambda f_: {'color': SITE_COLOUR, 'weight': 0.8, 'fillColor': SITE_COLOUR, 'fillOpacity': 0.18}).add_to(fm)
                for i in picks:
                    site_marker(fm, cs.loc[i, 'lat'], cs.loc[i, 'lon'], rank_of.get(i, '•'), label[i])
                st_folium(fm, height=500, use_container_width=True, returned_objects=[])
                st.html(f'<div class="key"><span><i style="background:{SITE_COLOUR};opacity:.4"></i>60-minute zones of the chosen sites</span>'
                        f'<span><i class="dot" style="background:{FAR_COLOUR}"></i>People > 60 min today</span></div>')
            with r2:
                card_title('Gain by district', '', tip='For each district that gains: people newly within 60 minutes, and the district\'s '
                                                       'coverage before and after (% of its people within 60 minutes).')
                tbl = pd.DataFrame({'Newly covered': gain.round(0), 'Before (%)': (100 * before / tot).round(1),
                                    'After (%)': (100 * (before + gain) / tot).round(1)})
                st.dataframe(tbl[tbl['Newly covered'] > 0].sort_values('Newly covered', ascending=False), width='stretch',
                             column_config={'Newly covered': st.column_config.NumberColumn(format='%d')})
        st.caption('Suggested sites are ~5 km areas, not specific plots; choosing a building is for planners.')
    footer()

# ---------------------------------------------------------------- Changes
elif page == 'Changes':
    header('Changes since the last refresh', 'What changed in the hospital list at the last monthly update.')
    types = pd.DataFrame([
        ('Newly empanelled', 'A hospital appears in the new PM-JAY list (it joined the government insurance scheme)'),
        ('Newly mapped', 'A hospital was added to OpenStreetMap (it may be old, just newly mapped)'),
        ('Likely new hospital', 'Newly mapped and recently created in OpenStreetMap (best available hint of a new opening)'),
        ('Moved', 'Location changed by more than 100 m'), ('Level changed', 'e.g. gained trauma or emergency specialties'),
        ('De-empanelled / removed from map', 'Dropped from the PM-JAY list or from OpenStreetMap')], columns=['Change type', 'Meaning'])
    if report['run_date'] <= '2026-12-18':
        st.html(f"<div class='info'>This is the <b>first snapshot</b> (OpenStreetMap {pd.Timestamp(report['sources']['osm_snapshot'][:10]):%d %b %Y}, "
                f"PM-JAY list {pd.Timestamp(report['sources']['pmjay_snapshot']):%d %b %Y}). From the next monthly refresh, this page lists every "
                'change automatically.</div>')
    else:
        try:
            ch = pd.read_csv(f'{OUT}/changes.csv')
        except (FileNotFoundError, pd.errors.EmptyDataError):
            ch = pd.DataFrame()
        kpi_row([kpi('Changes', str(len(ch)), f"refresh of {pd.Timestamp(report['run_date']):%d %b %Y}", ('This month', 'blue'),
                     tip='Number of hospitals that were added, removed, moved or changed level since the previous monthly refresh.')]
                + [kpi(k, str(v), '', None, tip=dict(types.values).get(k)) for k, v in (ch.change_type.value_counts().head(3).items() if len(ch) else [])])
        if len(ch):
            st.dataframe(ch, hide_index=True, width='stretch')
    with st.container(border=True):
        card_title('What each change type means', '', tip='Every month the pipeline compares the new hospital list with the previous one '
                                                          'and labels each difference with one of these types.')
        st.dataframe(types, hide_index=True, width='stretch')
        st.caption('Public data doesn\'t record hospital opening dates, so "newly mapped" doesn\'t always mean "newly opened".')
    footer()

# ---------------------------------------------------------------- Data health
elif page == 'Data health':
    header('Data health', 'Where the data comes from, how complete it is and what the automatic checks found.')
    c = report['counts']; src = report['sources']
    ok = report.get('status') == 'OK'
    st.html(f"<div class='{'ok' if ok else 'bad'}'>Last data refresh {pd.Timestamp(report['run_date']):%d %b %Y}: status <b>{report.get('status')}</b>"
            + (' (all automatic checks passed)' if ok else ' – see warnings below') + '</div>')
    extra = sens[(sens.in_main == True) & sens.coord_accuracy.astype(str).str.startswith('sensitivity')]
    m, s = state.loc['main'], state.loc['sensitivity']
    kpi_row([kpi('Emergency-capable hospitals', inr(len(ins)), f"in Telangana + {int((main_fac.outside_state == True).sum())} across the border",
                 (f"{int((ins.in_trauma == True).sum())} trauma", 'blue'),
                 tip='Hospitals used in the coverage numbers: those with public evidence of emergency care. Hospitals up to 60 km across '
                     'the state border are included because people near the border use them.'),
             kpi('PM-JAY hospitals matched', inr(c['pmjay_matched']), f"of {inr(c['pmjay_hospitals'])} also found in OpenStreetMap", ('PM-JAY', 'grey'),
                 tip='PM-JAY is the Government of India\'s health insurance scheme; its hospital list gives specialties but no map location. '
                     'A match means we found the same hospital in OpenStreetMap and took its exact location from there. The others were '
                     'located from their address where possible.'),
             kpi('Hospitals not located', inr(c['unresolved_location']), f'PM-JAY hospitals; {len(extra)} of them emergency-capable', ('Gap', 'amber'),
                 tip='PM-JAY hospitals whose address was too vague to place on the map with confidence. They are left out of the main '
                     'numbers. See "How this affects the results" below.'),
             kpi('Suspicious locations', str(c['verification_problems']), f"flagged by automatic checks; {c['verification_locations_removed']} removed",
                 ('Checked', 'green'),
                 tip='The pipeline checks every location, e.g. a hospital whose name mentions a town but whose point is far from that town, '
                     'or two different hospitals placed on the same spot. Doubtful locations are removed rather than guessed.')])

    with st.container(border=True):
        top_d = extra.district.value_counts().head(5)
        dsens = cov[cov.level == 'district'].pivot_table(index='District', columns='scenario', values='pop_outside_60')
        dgain = (dsens['main'] - dsens['sensitivity']).sort_values(ascending=False)
        lv = extra.level.value_counts()
        card_title('How the hospitals we couldn\'t locate affect the results', '',
                   tip='To test whether leaving these hospitals out changes our conclusions, we ran a "best case": each one was placed in its '
                       'district (at the district headquarters or the middle of the district\'s other PM-JAY hospitals) and coverage was '
                       'calculated again. This is generous, so the true effect is probably even smaller.')
        st.html(f'<div class="rows" style="font-size:14px;color:#374151;line-height:1.6">'
                f'<p style="margin:0 0 8px 0"><b>{inr(c["unresolved_location"])}</b> PM-JAY hospitals could not be placed on the map. '
                f'<b>{len(extra)}</b> of them would count as emergency-capable ({lv.get("Trauma-capable", 0)} trauma-capable). '
                'They are left out of the main numbers, so our coverage figures are slightly <b>conservative</b>: real coverage can only '
                'be the same or a little higher.</p>'
                f'<p style="margin:0 0 8px 0"><b>Best case</b> (all {len(extra)} placed in their district): coverage of any emergency care stays at '
                f'<b>{s.pct_60:.1f}%</b> (main figure {m.pct_60:.1f}%). People more than 60 min away fall from {inr(m.pop_outside_60)} to '
                f'{inr(s.pop_outside_60)}, just <b>{inr(m.pop_outside_60 - s.pop_outside_60)}</b> fewer. The biggest change is in '
                f'{dgain.index[0]} ({inr(dgain.iloc[0])} people).</p>'
                f'<p style="margin:0 0 8px 0"><b>Why so small?</b> Most of them are in cities that are already fully covered: '
                + ', '.join(f'{k} ({v})' for k, v in top_d.items()) + '.</p>'
                f'<p style="margin:0"><b>Trauma care:</b> a separate best case for trauma care was not calculated. Most of the '
                f'{lv.get("Trauma-capable", 0)} unlocated trauma-capable hospitals are in the same well-covered cities, so the effect on '
                'the trauma gap is likely small, but it is not measured.</p></div>')
        st.download_button('Download the list of hospitals we couldn\'t locate (CSV)',
                           extra[['name', 'district', 'level', 'pmjay_id', 'pmjay_address']].to_csv(index=False) if 'pmjay_address' in extra
                           else extra[['name', 'district', 'level']].to_csv(index=False), file_name='hospitals_not_located.csv')

    acc_label = {'osm': 'matched to an OpenStreetMap hospital (exact)', 'osm-health-point': 'matched to an OpenStreetMap clinic/health point',
                 'facility': 'address search found the hospital itself', 'locality': 'address search: locality (approximate)',
                 'town': 'address search: town centre (approximate)', 'ors-geocode': 'address search with openrouteservice',
                 'town-neighbour-district': 'town centre, in a neighbouring district', 'town-other-district': 'town centre, in another district',
                 'facility-neighbour-district': 'hospital found, in a neighbouring district'}
    acc = c.get('by_coord_accuracy', {})
    chk = report.get('checks', {})
    CHECK_LABEL = {'all_in_state_points_inside_a_district': 'every Telangana hospital lies inside a district',
                   'no_excluded_keywords_in_main': 'no non-emergency facility types (e.g. dental or eye clinics) in the hospital list',
                   'osm_count_change_ok': f"OpenStreetMap hospital count changed by {chk.get('osm_count_change_pct', 0)}% since the last refresh (OK if small)",
                   'districts_ok': f"all {chk.get('districts_found', 33)} districts found"}

    def check_text(k, v):
        if k == 'districts_found':
            return ''
        mark = '✔' if v is True else ('✘' if v is False else str(v))
        return f"{CHECK_LABEL.get(k, k.replace('_', ' '))} {mark}"
    rows = [
        ('Data dates', f"OpenStreetMap {pd.Timestamp(src['osm_snapshot'][:10]):%d %b %Y} · PM-JAY hospital list {pd.Timestamp(src['pmjay_snapshot']):%d %b %Y} · "
                       'WorldPop 2026 population estimates'),
        ('OpenStreetMap health facilities read', f"{inr(c['osm_facilities'])} (Telangana + 60 km border band); {c['osm_duplicates_merged']} duplicates merged"),
        ('PM-JAY hospitals', f"{inr(c['pmjay_hospitals'])} ({c['pmjay_duplicate_rows_merged']} duplicate rows merged); {c['pmjay_matched']} matched to an OpenStreetMap hospital"),
        ('Emergency-capable facilities used', f"{inr(len(ins))} in Telangana ({int((ins.in_trauma == True).sum())} trauma-capable) + "
                                              f"{int((main_fac.outside_state == True).sum())} just across the border"),
        ('How locations were found', ' · '.join(f'{acc_label.get(k, k)}: {inr(v)}' for k, v in acc.items())),
        ('Could not be located', f"{c['unresolved_location']} PM-JAY hospitals ({len(extra)} emergency-capable; covered by the best-case check above)"),
        ('Automatic verification', f"{c['verification_problems']} suspicious locations flagged, {c['verification_locations_removed']} removed"),
        ('Population', f"{inr(len(load_cells()))} squares of 500 m · {state.loc['main', 'pop_total'] / 1e7:.2f} crore people (WorldPop estimates)"),
        ('Community reports', f"{sum(c.get('community_reports', {}).values())} received; {c.get('community_layer', 0)} shown on the map as community-reported"),
        ('Quality checks', ' · '.join(check_text(k, v) for k, v in report.get('checks', {}).items() if k not in ('osm_count_change_pct', 'districts_found'))),
    ]
    with st.container(border=True):
        card_title('Details', '', tip='Counts from the latest data refresh. Approximate locations (town centre, locality) are accurate to a '
                                      'few km, which is fine for 15/30/60-minute zones but not for navigation.')
        st.html('<table class="tb"><tbody>' + ''.join(f'<tr><td style="width:30%;color:#6b7280">{escape(k)}</td><td>{escape(str(v))}</td></tr>'
                                                       for k, v in rows) + '</tbody></table>')
    for wmsg in report.get('warnings', []):
        st.warning(wmsg)
    footer()

# ---------------------------------------------------------------- About
elif page == 'About':
    header('About', 'What this tool is, how it works and what it can\'t tell you.')
    left, right = st.columns([3, 2])
    with left.container(border=True):
        st.markdown("""
**What this is.** A planning tool for state and district health departments, road-safety committees, hospital chains,
insurers and NGOs. It shows where people are more than the "golden hour" away from emergency and trauma care, which
areas need help most, and where new trauma centres would bring the most people within reach.

**How it works**
1. **Hospitals:** OpenStreetMap and the PM-JAY hospital list, matched and checked automatically. Emergency capability
   comes from PM-JAY specialties (polytrauma, burns, emergency room, ICU), OpenStreetMap tags, and hospital names and
   types (e.g. government district and area hospitals).
2. **Travel times:** 15/30/60-minute driving zones around each hospital from openrouteservice.
3. **Population:** 500 m squares from WorldPop 2026 estimates.
4. **Analysis:** coverage for the state, districts and mandals; a Priority Index; a best-case check for hospitals we
   couldn't locate; and a search for the best new trauma-centre sites.
5. **Updates:** the data refreshes every month.
""")
    with right.container(border=True):
        st.markdown("""
**Limitations**
- Typical road speeds, no live traffic, so times are optimistic in congested areas.
- {c_unres} PM-JAY hospitals couldn't be located (the best-case check shows this barely changes the results).
- Emergency capability is inferred from public data and isn't a guarantee of service.
- WorldPop population figures are estimates, not census counts.
- Suggested sites are ~5 km areas, not specific plots.
""".replace('{c_unres}', str(report['counts']['unresolved_location'])))
        st.link_button('➕ Report a missing hospital', FORM)
    with st.container(border=True):
        st.markdown('**Data sources and credits**\n\n' + '\n'.join(f"- **[{s_['name']}]({s_['url']})**: {s_['long']}  \n  *{s_['credit']}*"
                                                                   for s_ in SOURCES)
                    + f'\n- **[Community reports]({FORM})**: hospitals that users report as missing through our Google Form. They are '
                      'checked and shown on the map as "community-reported", but not counted in coverage.'
                    + '\n\nBuilt by Team 6, GIAP C3.')
    with st.container(border=True):
        glossary = [
            ('Golden hour', 'the first 60 minutes after a serious injury, when emergency treatment matters most for survival.'),
            ('Trauma-capable hospital', 'a hospital approved under PM-JAY for polytrauma or burns, or a major government hospital '
                                        '(district, general or teaching hospital).'),
            ('Emergency-capable hospital', 'a trauma-capable hospital, or one with other public evidence of emergency services '
                                           '(e.g. an emergency room or ICU).'),
            ('PM-JAY', "Ayushman Bharat Pradhan Mantri Jan Arogya Yojana, the Government of India's public health insurance scheme."),
            ('District', 'Telangana is divided into 33 districts.'),
            ('Mandal', MANDAL_DEF.replace('<b>mandal</b>', 'mandal').replace('A mandal is ', '')),
            ('Coverage', 'the share of people who can reach a hospital by car within a time limit (15, 30 or 60 minutes).'),
            ('Priority Index', '0–100 score combining how many people are more than 60 min from trauma care and what share of the '
                               'area that is. Higher = needs help first.'),
            ('Lakh / crore', '1 lakh = 1,00,000 (100 thousand); 1 crore = 100 lakh (10 million).'),
        ]
        st.markdown('**Words used in this dashboard**\n\n' + '\n'.join(f'- **{k}**: {v}' for k, v in glossary))
    st.warning(DISCLAIMER)
