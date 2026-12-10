"""Turn geotagged flood tenders into monthly per-tehsil variable CSVs.

Reads  : Sources/TENDERS/data/floodtenders_Tehsil-geotagged.csv  (geocode_sd.py output)
Writes : Sources/TENDERS/data/variables/<variable>/<variable>_<YYYY_MM>.csv

Aggregation is at TEHSIL level, keyed by the tehsil object_id ('02-030-02104'), so
master2.py merges these straight onto object_id with no broadcast.

A tender reaches a tehsil two ways, in this order:

 1. `tender_subdistrict` — the village/sub-district name geocode_sd.py regex-matched in
    the tender title and work description. Most precise, but only resolves ~51% of
    tenders by value: 9,199 tenders mention no village at all, and the two maps spell
    tehsils differently (Maps/hp_tehsil_final.geojson has 112 TEHSILs,
    Maps/HP_VILLAGES.csv 117 sdtnames, only 92 matching exactly) — hence TEHSIL_ALIAS.
 2. `Pincode` — fallback, via a majority-vote pincode -> tehsil map built from
    Sources/ANTYODAYA/data/HP_antyodaya_village_dataset_edited.csv. Pincode is
    populated on 100% of tenders, and its district agrees with the text-derived
    DISTRICT_FINALISED on 97.8% of the tenders where both resolve.

Together they place 89.4% of tender value into 110 of 112 tehsils, against 81.9% for
the district-level keying this replaced. `tehsil_source` records which route was used.

Caveat: a tender's Pincode may belong to the tendering division office rather than the
work site, so route-2 tehsils are best-available rather than ground truth.
"""

import os

import geopandas as gpd
import pandas as pd

ROOT = os.getcwd()
DATA_PATH = os.path.join(ROOT, 'Sources', 'TENDERS', 'data')
VARIABLES_PATH = os.path.join(DATA_PATH, 'variables')

# Variable name -> (column to filter on, accepted values). None = no filter (total).
TENDER_VARIABLES = {
    'total_tender_awarded_value': None,
    'restoration_measures_tenders_awarded_value': ('Response Type', ['Repair and Restoration']),
    'preparedness_measures_tenders_awarded_value': ('Response Type', ['Preparedness Measures']),
    'immediate_measures_tenders_awarded_value': ('Response Type', ['Immediate Measures']),
    'others_tenders_awarded_value': ('Response Type', ['Others']),
    # 'SDRF' as a Scheme string matches only 8 tenders statewide and none of them
    # is awarded, so the disaster-response funds are pooled into one variable.
    'sdrf_tenders_awarded_value': ('Scheme', ['SDRF', 'SDMF', 'NDRF']),
}

# Per-fund breakdown, from the Scheme column. These are a DIFFERENT cut from the
# Response Type variables above and overlap them, so the two groups must not be added
# together. Most tenders carry no scheme at all, so these sum to well under the total.
# sdrf_tenders_awarded_value above pools SDRF+SDMF+NDRF and therefore also overlaps
# the ndrf_ and sdmf_ entries here. There is no strict-SDRF variable: no tender in the
# record carries Scheme 'SDRF' with an awarded value, and it is recoverable anyway as
# sdrf_ minus ndrf_ minus sdmf_.
FUND_VARIABLES = {
    '{}_tenders_awarded_value'.format(fund.lower()): ('Scheme', [fund])
    for fund in ['LWSS', 'WSS', 'RIDF', 'NDRF', 'SDMF']
}


def parse_money(series):
    """Rupee strings -> float. Handles both grouping conventions in the data:
    'Awarded Value' is Western ('1,991,040'), 'Tender Value in Rs' is Indian
    lakh/crore ('93,56,272'), and some rows carry a stray currency glyph. Stripping
    everything that is not a digit or a decimal point covers all three."""
    return pd.to_numeric(
        series.astype(str).str.replace(r'[^\d.]', '', regex=True).replace('', None),
        errors='coerce')


# Maps/HP_VILLAGES.csv and Maps/ANTYODAYA spell tehsils differently from
# Maps/hp_tehsil_final.geojson. Left = as found in those sources, right = geojson TEHSIL.
# Fixing the source maps would be the durable answer; this keeps the join honest until then.
TEHSIL_ALIAS = {
    'CHURAH': 'CHAURAH', 'DHARMSALA': 'DHARMSHALA', 'DHARMPUR': 'DHARAMPUR',
    'KUMARSAIN': 'KUMHARSAIN', 'NIRMAND': 'NERMAND', 'NERWA': 'NERUA', 'POO': 'POOH',
    'JOGINDARNAGAR': 'JOGINDAR NAGAR', 'SUNDARNAGAR': 'SUNDAR NAGAR',
    'BILASPUR SADAR': 'BILASPUR', 'BHARMOUR': 'BRAHMAUR', 'JASWAN': 'JASWAN  KOTLA',
    'SHIMLA (URBAN)': 'SHIMLA', 'SHIMLA ( RURAL )': 'SHIMLA',
}
DISTRICT_ALIAS = {'LAHAUL AND SPITI': 'LAHAUL & SPITI'}


def norm(series):
    return series.astype(str).str.upper().str.strip()


def pincode_to_tehsil():
    """Majority-vote pincode -> (District, TEHSIL) from the ANTYODAYA village dataset.
    54% of pincodes span more than one tehsil, but the majority tehsil holds 97% of
    that pincode's villages at the median, so the vote is stable."""
    villages = pd.read_csv(
        os.path.join(ROOT, 'Sources', 'ANTYODAYA', 'data',
                     'HP_antyodaya_village_dataset_edited.csv'), low_memory=False)
    villages = villages.dropna(subset=['village_pin_code', 'sub_district_name'])
    villages = pd.DataFrame({
        'pincode': villages['village_pin_code'].astype(str).str.extract(r'(\d{6})')[0],
        'District': norm(villages['district_name']).replace(DISTRICT_ALIAS),
        'TEHSIL': norm(villages['sub_district_name']).replace(TEHSIL_ALIAS),
    }).dropna(subset=['pincode'])
    return (villages.groupby(['pincode', 'District', 'TEHSIL']).size().rename('n')
                    .reset_index()
                    .sort_values('n', ascending=False)
                    .drop_duplicates('pincode')
                    .set_index('pincode')[['District', 'TEHSIL']])


def load_tenders():
    hp = gpd.read_file(os.path.join(ROOT, 'Maps', 'hp_tehsil_final.geojson'))
    hp['District'] = norm(hp['District'])
    hp['TEHSIL'] = norm(hp['TEHSIL'])
    tehsil_ids = hp.set_index(['District', 'TEHSIL'])['object_id']

    tenders = pd.read_csv(os.path.join(DATA_PATH, 'floodtenders_Tehsil-geotagged.csv'),
                          low_memory=False)

    # Route 1: the village / sub-district name matched in the tender text.
    name_district = norm(tenders['DISTRICT_FINALISED']).replace(DISTRICT_ALIAS)
    name_tehsil = norm(tenders['tender_subdistrict']).replace(TEHSIL_ALIAS)
    by_name = pd.MultiIndex.from_arrays([name_district, name_tehsil]).map(tehsil_ids)

    # Route 2: fallback on Pincode for the tenders whose text names no place.
    pins = tenders['Pincode'].astype(str).str.extract(r'(\d{6})')[0]
    pin_map = pincode_to_tehsil()
    pin_district = pins.map(pin_map['District']).fillna('')
    pin_tehsil = pins.map(pin_map['TEHSIL']).fillna('')
    by_pincode = pd.MultiIndex.from_arrays([pin_district, pin_tehsil]).map(tehsil_ids)

    by_name = pd.Series(by_name, index=tenders.index)
    by_pincode = pd.Series(by_pincode, index=tenders.index)
    tenders['object_id'] = by_name.fillna(by_pincode)
    tenders['tehsil_source'] = by_name.notna().map({True: 'name', False: 'pincode'})
    tenders.loc[tenders['object_id'].isna(), 'tehsil_source'] = None

    # INTERIM: 'Awarded Value' only exists on the AOC stage-summary page, which the
    # scraper has been discarding since 483e1e06f, so it is empty from 2024_04 onward.
    # Fall back to 'Tender Value in Rs' (Tender Details page, captured throughout) so
    # the recent tail is not a hole. Tendered runs ~1.18x awarded on the last month
    # where both exist, and drifts by year, so it is an estimate - hence the
    # tender_value_source flag, which must stay visible to consumers.
    # Remove this fallback once the affected months are re-scraped.
    awarded = parse_money(tenders['Awarded Value'])
    tendered = parse_money(tenders['Tender Value in ₹'])
    tenders['tender_value'] = awarded.fillna(tendered)
    tenders['tender_value_source'] = awarded.notna().map({True: 'awarded', False: 'tendered'})

    # Drop tenders that reached no tehsil by either route, or carry no money at all.
    return tenders.dropna(subset=['tender_value', 'object_id'])


def write_variable(tenders, variable, selector):
    if selector is None:
        subset = tenders
    else:
        column, accepted = selector
        subset = tenders[tenders[column].isin(accepted)]

    # Flag, per tehsil-month, whether the money is real awarded value or the tendered
    # estimate, and whether the tehsil came from the text or from the pincode fallback.
    # Both seams stay visible to anyone reading the output.
    def source_of(values):
        distinct = set(values)
        return distinct.pop() if len(distinct) == 1 else 'mixed'

    variable_df = (subset.groupby(['month', 'object_id'])
                         .agg(**{variable: ('tender_value', 'sum'),
                                 'tender_value_source': ('tender_value_source', source_of),
                                 'tehsil_source': ('tehsil_source', source_of)})
                         .reset_index())

    # Clear the directory first. These files were district-keyed until 2026-08-07;
    # months this run does not emit would otherwise survive with the wrong key shape
    # and be silently dropped by the merge in master2.py.
    output_dir = os.path.join(VARIABLES_PATH, variable)
    if os.path.isdir(output_dir):
        for stale in os.listdir(output_dir):
            os.remove(os.path.join(output_dir, stale))
    os.makedirs(output_dir, exist_ok=True)

    for year_month in variable_df.month.unique():
        monthly = variable_df.loc[variable_df.month == year_month,
                                  ['object_id', variable, 'tender_value_source',
                                   'tehsil_source']]
        monthly.to_csv(os.path.join(output_dir, '{}_{}.csv'.format(variable, year_month)),
                       index=False)

    total = subset['tender_value'].sum()
    estimated = subset[subset.tender_value_source == 'tendered']['tender_value'].sum()
    print('{:<44} {:>5} tenders {:>3} months  Rs {:>15,.0f}  ({:.0f}% estimated)'.format(
        variable, len(subset), variable_df.month.nunique(), total,
        100 * estimated / total if total else 0))


if __name__ == '__main__':
    tenders = load_tenders()
    print('{:,} tehsil-tagged tenders with a value  Rs {:,.0f}  ({} - {})'.format(
        len(tenders), tenders['tender_value'].sum(),
        tenders.month.min(), tenders.month.max()))
    print('  tehsils reached: {} of 112'.format(tenders['object_id'].nunique()))
    for label, column in [('money', 'tender_value_source'), ('tehsil', 'tehsil_source')]:
        agg = tenders.groupby(column)['tender_value'].agg(['size', 'sum'])
        for source, row in agg.iterrows():
            print('  {} from {:<9} {:>6,} tenders  Rs {:>15,.0f}'.format(
                label, source, int(row['size']), row['sum']))
    print()

    for variable, selector in TENDER_VARIABLES.items():
        write_variable(tenders, variable, selector)

    print('\nper-fund breakdown (Scheme column):')
    for variable, selector in FUND_VARIABLES.items():
        write_variable(tenders, variable, selector)
