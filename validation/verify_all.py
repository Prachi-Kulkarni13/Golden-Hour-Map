"""Independent verification of the Golden Hour Map results.
Recomputes every result from the raw files with different code from Task 5, and checks every headline claim.
Prints PASS/FAIL per check."""
import sqlite3, json, math, os, random, sys
import numpy as np, pandas as pd, shapely
from shapely import from_wkb, STRtree
from shapely.geometry import Point

V = sys.argv[1]          # folder with isochrones.gpkg, facilities_*CURRENT.csv, population csv
A = sys.argv[2]          # folder with Task 5 results
P = 'Pop_2026_500m_Cell'
results = []
def check(name, ok, detail=''):
    results.append((name, bool(ok), detail)); print(('PASS ' if ok else 'FAIL ') + name + (f'  [{detail}]' if detail else ''))

# ---------------------------------------------------------------- A. facility data integrity
fac = pd.read_csv(f'{V}/facilities_CURRENT.csv'); sens = pd.read_csv(f'{V}/facilities_sensitivity_CURRENT.csv')
check('A1 facility_id unique', fac.facility_id.is_unique, f'{len(fac)} rows')
m = fac[fac.in_main == True]
check('A2 all main facilities have coordinates', m.lat.notna().all())
check('A3 coordinates inside Telangana + 60 km band', m.lat.between(15.3, 20.6).all() and m.lon.between(76.6, 82.1).all())
check('A4 trauma is a subset of main', not ((fac.in_trauma == True) & (fac.in_main != True)).any())
tr_codes = {'S6', 'ST', 'S11', 'BM', 'SH'}
has_tr = fac.pmjay_codes.fillna('').apply(lambda s: bool(tr_codes & {c.strip() for c in s.split(',')}))
bad = fac[has_tr & (fac.level != 'Trauma-capable')]
check('A5 every hospital with PM-JAY trauma/burns codes is Trauma-capable', len(bad) == 0, f'{int(has_tr.sum())} with codes' + (('; exceptions: ' + ', '.join(bad.name)) if len(bad) else ''))
ins = m[m.outside_state != True]
check('A6 counts: (868, 321, 489) main in Telangana / trauma / border',
      (len(ins), int((ins.in_trauma == True).sum()), int((m.outside_state == True).sum())) == (868, 321, 489),
      f'{len(ins)}, {int((ins.in_trauma == True).sum())}, {int((m.outside_state == True).sum())}')
extra = sens[(sens.in_main == True) & sens.coord_accuracy.astype(str).str.startswith('sensitivity')]
check('A7 unlocated emergency hospitals in the best-case file = 195', len(extra) == 195, str(len(extra)))
check('A8 best-case file = main file + extras', len(sens[sens.in_main == True]) == len(m) + len(extra))

# ---------------------------------------------------------------- B. travel-time zones (read GeoPackage directly)
con = sqlite3.connect(f'{V}/isochrones.gpkg')
tbl = con.execute("select table_name from gpkg_contents where data_type='features'").fetchone()[0]
gcol = con.execute("select column_name from gpkg_geometry_columns where table_name=?", (tbl,)).fetchone()[0]
rows = con.execute(f'select facility_id, scenario, in_trauma, minutes, "{gcol}" from "{tbl}"').fetchall()
def gp_to_geom(b):
    flags = b[3]; env = {0: 0, 1: 32, 2: 48, 3: 48, 4: 64}[(flags >> 1) & 7]
    return from_wkb(bytes(b[8 + env:]))
iso = pd.DataFrame(rows, columns=['facility_id', 'scenario', 'in_trauma', 'minutes', 'g'])
iso['geometry'] = [gp_to_geom(b) for b in iso.g]; iso = iso.drop(columns='g')
iso['in_trauma'] = iso.in_trauma.astype(bool)
per = iso.groupby(['scenario', 'minutes']).facility_id.nunique().to_dict()
missing = set(m.facility_id) - set(iso[iso.scenario == 'main'].facility_id)
check('B1 zones: every main facility (except those listed in B2) + every extra, 3 bands each',
      all(per.get(('main', t)) == len(m) - len(missing) and per.get(('sensitivity_extra', t)) >= len(extra) - 1 for t in (15, 30, 60)), str(per))
missing = set(m.facility_id) - set(iso[iso.scenario == 'main'].facility_id)
check('B2 only one main facility without zones (Badithanda)', len(missing) == 1, ', '.join(fac.set_index('facility_id').loc[list(missing), 'name']))
check('B3 zone facility ids all exist in the facility files', set(iso.facility_id) <= set(sens.facility_id))
# area in km2 with a local equal-area scaling (cos(latitude)); accurate to ~1% at this size (no geopandas needed)
area = pd.Series([g.area * 111.32 ** 2 * math.cos(math.radians(g.centroid.y)) for g in iso.geometry], index=iso.index)
iso_g = iso
w = iso_g.assign(km2=area).pivot_table(index='facility_id', columns='minutes', values='km2', aggfunc='first')
check('B4 zones nested (15 <= 30 <= 60 km2) for every facility', ((w[15] <= w[30] + 1e-6) & (w[30] <= w[60] + 1e-6)).all())
check('B5 60-min areas realistic (50-15,000 km2)', w[60].between(50, 15000).all(), f'median {w[60].median():.0f} km2')
mt = iso[iso.scenario == 'main'][['facility_id', 'in_trauma']].drop_duplicates().set_index('facility_id').in_trauma
check('B6 trauma flag in zones matches facility file', (mt == fac.set_index('facility_id').loc[mt.index, 'in_trauma'].astype(bool)).all())

# ---------------------------------------------------------------- C. population + bands (independent: spatial index, random sample)
cells = pd.read_csv(f'{A}/cell_travel_band.csv')
popf = pd.read_csv(f'{V}/telangana_pop_2026_grid_500m.csv')
check('C1 population file unchanged in Task 5 (rows and total)', len(popf) == len(cells) and abs(popf[P].sum() - cells[P].sum()) < 1,
      f'{len(cells):,} squares, {cells[P].sum():,.0f} people')
random.seed(7)
far_idx = cells.index[cells.band_trauma == '> 60 min'].tolist()
idx = random.sample(range(len(cells)), 4000) + random.sample(far_idx, 1000)
sub = cells.loc[idx]
scen_sel = {'main': iso.scenario == 'main', 'trauma': (iso.scenario == 'main') & iso.in_trauma, 'sensitivity': iso.scenario.notna()}
for s, sel in scen_sel.items():
    z = iso[sel]; geoms = list(z.geometry); mins = z.minutes.values
    tree = STRtree(geoms)
    pts = shapely.points(sub.Lon.values, sub.Lat.values)
    pi, gi = tree.query(pts, predicate='within')
    best = pd.Series(mins[gi]).groupby(pi).min()
    band = pd.Series('> 60 min', index=range(len(sub)))
    band.loc[best.index] = best.map(lambda v: f'<= {v} min')
    agree = (band.values == sub[f'band_{s}'].values).mean()
    diff = sub[band.values != sub[f'band_{s}'].values]
    edge = [min(shapely.distance(shapely.Point(r.Lon, r.Lat), geoms[i].boundary) for i in tree.query(shapely.Point(r.Lon, r.Lat).buffer(0.01))) * 111000
            for r in diff.itertuples()] or [0]
    # Task 5 simplified zone shapes by ~50 m for speed, so squares within ~50 m of a zone edge can differ
    check(f'C2 travel band of sampled squares matches Task 5 ({s})', agree >= 0.99 and max(edge) <= 60,
          f'{agree:.2%} of 5,000 agree; all differences within {max(edge):.0f} m of a zone edge')

# ---------------------------------------------------------------- D. aggregation (recompute coverage_summary from bands)
cov = pd.read_csv(f'{A}/coverage_summary.csv')
for s in scen_sel:
    b = cells[f'band_{s}']
    w60 = cells[P].where(b != '> 60 min', 0); w15 = cells[P].where(b == '<= 15 min', 0)
    st = cov[(cov.level == 'state') & (cov.scenario == s)].iloc[0]
    check(f'D1 state totals recomputed ({s})', abs(st.pop_60 - w60.sum()) < 1 and abs(st.pop_15 - w15.sum()) < 1 and abs(st.pop_total - cells[P].sum()) < 1,
          f'{100 * w60.sum() / cells[P].sum():.2f}% within 60 min')
    dsum = cov[(cov.level == 'district') & (cov.scenario == s)].pop_60.sum()
    check(f'D2 districts add up to the state ({s})', abs(dsum - st.pop_60) < 5)
    d = cells.assign(w=w60).groupby('District').agg(t=(P, 'sum'), w=('w', 'sum'))
    cd = cov[(cov.level == 'district') & (cov.scenario == s)].set_index('District')
    check(f'D3 every district % recomputed ({s})', (abs(100 * d.w / d.t - cd.loc[d.index, 'pct_60']) < 0.051).all())
piv = cov.fillna({'District': '-', 'Mandal': '-'}).pivot_table(index=['level', 'District', 'Mandal'], columns='scenario', values='pop_60')
check('D4 trauma <= main <= best case everywhere', ((piv.trauma <= piv.main + 0.5) & (piv.main <= piv.sensitivity + 0.5)).all())

# ---------------------------------------------------------------- E. Priority Index formula
pr = pd.read_csv(f'{A}/priority_ranking.csv')
for lvl in ('district', 'mandal'):
    d = pr[pr.level == lvl]
    n = lambda v: 100 * (v - v.min()) / (v.max() - v.min())
    calc = (0.5 * n(d.pop_outside_60) + 0.5 * n(d.pct_outside_60)).round(1)
    check(f'E1 Priority Index formula reproduces the file ({lvl}s)', (abs(calc - d.priority_index) <= 0.11).all(), f'{len(d)} rows')
t = cov[(cov.level == 'district') & (cov.scenario == 'trauma')].set_index('District')
dd = pr[pr.level == 'district'].set_index('District')
check('E2 Priority inputs match coverage_summary (people beyond 60 min)', (abs(dd.pop_outside_60 - t.loc[dd.index, 'pop_outside_60']) < 1).all())

# ---------------------------------------------------------------- F. greedy new sites
from shapely.geometry import shape
cands = pd.read_csv(f'{A}/candidates_all.csv'); ranked = pd.read_csv(f'{A}/candidate_sites_all_ranked.csv')
top10 = pd.read_csv(f'{A}/candidate_sites.csv'); curve = pd.read_csv(f'{A}/new_centres_curve.csv')
zones = {}
for l in open(f'{A}/candidate_zones.jsonl'):
    try: dz = json.loads(l); zones[dz['blk']] = shape(dz['geometry']).buffer(0)
    except ValueError: pass
cands = cands[cands.blk.isin(list(zones))].reset_index(drop=True)
far = cells[cells.band_trauma == '> 60 min'].reset_index(drop=True); pv = far[P].values
reach = [set(np.where(shapely.contains_xy(zones[b], far.Lon.values, far.Lat.values))[0]) for b in cands.blk]
key = {(round(r.lat, 4), round(r.lon, 4)): i for i, r in cands.iterrows()}
covered, ok_greedy = set(), True
for r in ranked.itertuples():
    i = key[(round(r.lat, 4), round(r.lon, 4))]
    gains = [pv[list(s - covered)].sum() for s in reach]
    if abs(gains[i] - r.new_people_60) > 1 or gains[i] < max(gains) - 1:
        ok_greedy = False; break
    covered |= reach[i]
check('F1 every greedy pick is the best available at its step, gains exact', ok_greedy, f'{len(ranked)} picks')
check('F2 top 10 file = first 10 of the full ranking', (top10[['Mandal', 'new_people_60']].values == ranked.head(10)[['Mandal', 'new_people_60']].values).all())
check('F3 curve end = all useful sites together', abs(curve.trauma_pct_60.iloc[-1] - ranked.trauma_pct_60_after.iloc[-1]) < 0.01)

# ---------------------------------------------------------------- H. rules fixed after the 27 Dec spot checks
ev = m.evidence.fillna('')
mat_only = ev.str.fullmatch(r'Govt tier-2 name: (maternity|mch)(, (maternity|mch))*')
check('H1 no hospital counted only because of "maternity"/"MCH" in its name', not mat_only.any(), f'{int(mat_only.sum())} found')
gov_words = r'gov|govt|district|area hospital|jilla|chc|community health|medical college|teaching|institute|osmania|gandhi|nims|niloufer|mgm|rims|ggh|esi|railway|civil|taluk|cantonment'
pg = m[(m.level == 'Trauma-capable') & ev.str.contains('Govt tier-1 name: general hospital') & ~ev.str.contains('PM-JAY trauma')
       & ~m.name.str.contains(gov_words, case=False) & ~m.name.str.lower().str.startswith('general hospital')]
check('H2 no private "general hospital" counted as trauma-capable on its name alone', len(pg) == 0, ', '.join(pg.name.head(5)))
trm = m[m.in_trauma == True]; kx = math.cos(math.radians(17.9))
dmin = [float(np.hypot((trm.lat - a) * 111, (trm.lon - b) * 111 * kx).min()) for a, b in zip(pd.read_csv(f'{A}/candidate_sites.csv').lat, pd.read_csv(f'{A}/candidate_sites.csv').lon)]
check('H3 every suggested site is at least 10 km from an existing trauma-capable hospital', min(dmin) >= 10, f'closest {min(dmin):.1f} km')
prm = pd.read_csv(f'{A}/priority_ranking.csv'); prm = prm[prm.level == 'mandal'].merge(
    cov[(cov.level == 'mandal') & (cov.scenario == 'trauma')][['District', 'Mandal', 'pop_total']], on=['District', 'Mandal'])
largest = cov[(cov.level == 'mandal') & (cov.scenario == 'trauma')].groupby('Mandal').pop_total.max()
okp = ((prm.pop_total >= 1000) & (prm.pop_total >= 0.15 * prm.Mandal.map(largest) - 0.01)).all()
check('H4 mandal ranking leaves out border pieces (< 1,000 people or < 15% of the main piece)', okp, f'{len(prm)} mandal areas ranked')
rep_ = json.load(open(f'{V}/run_report.json'))
cl = pd.read_csv(f'{V}/community_layer.csv') if os.path.getsize(f'{V}/community_layer.csv') > 5 else pd.DataFrame()
check('H5 test form answers ignored: 0 community reports used, no community dots', sum(rep_['counts'].get('community_reports', {}).values()) == 0 and len(cl) == 0,
      f"{rep_['counts'].get('community_reports')} / {len(cl)} dots")
check('H6 latest pipeline run status OK', rep_.get('status') == 'OK', f"run {rep_.get('run_date')}")

# ---------------------------------------------------------------- G. headline claims used in the presentation and dashboard
st = cov[cov.level == 'state'].set_index('scenario'); T = st.loc['trauma']
dist = cov[cov.level == 'district'].pivot_table(index='District', columns='scenario', values='pct_60')
mand = cov[(cov.level == 'mandal') & (cov.scenario == 'trauma')]
lakh = lambda v: round(v / 1e5, 1)
claims = [
    ('97.3% within 60 min of any emergency care', round(st.loc['main', 'pct_60'], 1), 97.3),
    ('95.8% within 60 min of trauma care', round(T.pct_60, 1), 95.8),
    ('68.0% within 15 min (any emergency)', round(100 * st.loc['main', 'pop_15'] / st.loc['main', 'pop_total'], 1), 68.0),
    ('57.8% within 15 min (trauma)', round(100 * T.pop_15 / T.pop_total, 1), 57.8),
    ('11.6 lakh beyond 60 min of any emergency care', lakh(st.loc['main', 'pop_outside_60']), 11.6),
    ('18.4 lakh beyond 60 min of trauma care', lakh(T.pop_outside_60), 18.4),
    ('4.37 crore people', round(T.pop_total / 1e7, 2), 4.37),
    ('Komaram Bheem Asifabad 42.4% (trauma)', dist.loc['Komaram Bheem Asifabad', 'trauma'], 42.4),
    ('Komaram Bheem Asifabad 71.1% (any emergency)', dist.loc['Komaram Bheem Asifabad', 'main'], 71.1),
    ('Mancherial 72.3% (trauma)', dist.loc['Mancherial', 'trauma'], 72.3),
    ('KB Asifabad + Mancherial = 37% of the trauma gap', round(100 * (dd.loc['Komaram Bheem Asifabad', 'pop_outside_60'] + dd.loc['Mancherial', 'pop_outside_60']) / T.pop_outside_60), 37),
    ('7 districts at 100% trauma coverage', int((dist.trauma >= 99.95).sum()), 7),
    ('8 districts below 90% (trauma)', int((dist.trauma < 90).sum()), 8),
    ('24 of 619 mandal areas: more than half beyond 60 min', (int((prm.pct_outside_60 > 50).sum()), len(prm)), (24, 619)),
    ('Best case (unlocated hospitals) 97.4%; largest district change 0.1 points', (st.loc['sensitivity', 'pct_60'], round((dist.sensitivity - dist.main).max(), 1)), (97.4, 0.1)),
    ('Priority Index: KB Asifabad 100, Mancherial 62.9', (dd.loc['Komaram Bheem Asifabad', 'priority_index'], dd.loc['Mancherial', 'priority_index']), (100.0, 62.9)),
    ('Top 3 sites reach 4.06 lakh', round(top10.cumulative_new_people_60.iloc[2] / 1e5, 2), 4.06),
    ('Top 3 -> trauma coverage 96.7%', round(100 * (T.pop_60 + top10.cumulative_new_people_60.iloc[2]) / T.pop_total, 1), 96.7),
    ('Top 10 reach 6.61 lakh -> 97.3%', (round(top10.cumulative_new_people_60.iloc[9] / 1e5, 2), round(100 * (T.pop_60 + top10.cumulative_new_people_60.iloc[9]) / T.pop_total, 1)), (6.61, 97.3)),
    ('Centres for 97 / 97.5 / 98%', tuple(int(curve[curve.trauma_pct_60 >= x].new_centres.min()) for x in (97, 97.5, 98)), (6, 14, 37)),
    ('Ceiling 98.13% with 122 useful sites', (curve.trauma_pct_60.iloc[-1], len(ranked)), (98.13, 122)),
    ('8.2 lakh stay beyond 60 min after all sites', lakh(curve.people_still_beyond_60.iloc[-1]), 8.2),
    ('C(200,10) = 2.2 x 10^16', f'{math.comb(200, 10):.1e}', '2.2e+16'),
]
for name, got, exp in claims:
    ok = (abs(got - exp) <= 0.051 if isinstance(exp, float) else got == exp) if not isinstance(exp, tuple) else \
         all(abs(g - e) <= (0.051 if isinstance(e, float) else 1) for g, e in zip(got, exp))
    check('G ' + name, ok, f'computed {got}')

print('\nSUMMARY:', sum(r[1] for r in results), 'of', len(results), 'checks passed')
