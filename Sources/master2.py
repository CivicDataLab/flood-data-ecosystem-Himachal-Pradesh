import pandas as pd
import os
import glob
import datetime
import geopandas as gpd
import warnings
warnings.filterwarnings("ignore")

variables_data_path = os.getcwd() + r'/Sources/master/'
print(variables_data_path)
HP_sd = gpd.read_file(os.getcwd()+ r'/Maps/hp_tehsil_final.geojson')
#HP_sd['object_id'] = HP_sd['object_id'].astype(int)

date_range = pd.date_range(start="2021-04-01", end="2026-10-31", freq='MS')
# Format the date values as "YYYY_MM" strings
formatted_dates = [date.strftime('%Y_%m') for date in date_range]

# Create a Pandas DataFrame with the values
dfs = []
for year_month in formatted_dates:
    df = HP_sd[['TEHSIL', 'object_id', 'dtcode11','tehsil_area','District']]
    df.columns = ['TEHSIL', 'object_id','dtcode11', 'tehsil_area','district']
    df['timeperiod'] = year_month
    dfs.append(df)
master_df = pd.concat(dfs).reset_index(drop = True)
master_df['district_obj'] = master_df['object_id'].str.rsplit(pat='-', n=1).str[0]

# Geography labels, seeded above from hp_tehsil_final.geojson and static by
# construction. Several variable files (rainfall.csv, runoff.csv, ...) carry
# stray copies; those must be dropped before each merge, or the collision
# renames both sides to TEHSIL_x/TEHSIL_y, the _x/_y cleanup at the end drops
# them, and the label survives only in the months the variable file happens
# to cover.
static_geography_cols = ['TEHSIL']
#df = pd.DataFrame({'timeperiod': formatted_dates})

# Tender variables are keyed at TEHSIL level as of 2026-08-07 (transformer.py resolves
# the tehsil from the tender text, falling back to the Pincode), so they merge straight
# onto object_id. Only relief_and_mitigation_sanction_value is still district-level.
tender_variables = ['total_tender_awarded_value',
                    'sdrf_tenders_awarded_value',
                    'restoration_measures_tenders_awarded_value',
                    'others_tenders_awarded_value',
                    'immediate_measures_tenders_awarded_value',
                    'preparedness_measures_tenders_awarded_value',
                    ]
# Per-fund breakdown from the tender Scheme column. A different cut from the response
# variables above, overlapping them, so the two groups must not be added together.
# Level values only - the data dictionary asks for _fy_cumsum on the tender variables,
# not on the funds.
fund_variables = ['lwss_tenders_awarded_value',
                  'wss_tenders_awarded_value',
                  'ridf_tenders_awarded_value',
                  'ndrf_tenders_awarded_value',
                  'sdmf_tenders_awarded_value',
                  ]
district_level_variables = {'relief_and_mitigation_sanction_value'}

# Variables for model input
monthly_variables = [*tender_variables, *fund_variables,
                      #'Total_Animal_Washed_Away', 'Total_Animal_Affected',
                      #'Population_affected_Total', 'Crop_Area',
                      #'Male_Camp', 'Female_Camp', 'Children_Camp',
                     #'Total_House_Fully_Damaged',
                     #'Human_Live_Lost_Children', 'Human_Live_Lost_Female', 'Human_Live_Lost_Male',
                     #'Embankments affected', 'Roads', 'Bridge', 'Embankment breached',
                     'rainfall','runoff',
                     #'ndvi_subdis', 'ndbi_subdis',
                     'inundation', #'riverlevel'
                     'structure_lost',
                     'health_centres_lost','health_amount',
                     'internalwatersupply','electricwires','Electricpoles','Roadlength','streetlights',
                     'person_dead','person_major_injury',
                     'schools_damaged','economic_loss',
                     'total_livestock_loss',
                     'relief_and_mitigation_sanction_value'
                     ]



for variable in monthly_variables:
    # A fund with no awarded tender anywhere in the record produces no monthly CSV at
    # all, so master.py never writes its master file. Carry it as an all-zero column
    # rather than crashing, so the schema stays stable as the data grows.
    if not os.path.exists(variables_data_path + variable + '.csv'):
        print('no data for {} - filling with 0'.format(variable))
        master_df[variable] = 0
        continue
    variable_df = pd.read_csv(variables_data_path + variable + '.csv')
    #print(variable_df)
    if variable in district_level_variables:
        # these are at district level → rename their key to district_obj
        variable_df = variable_df.rename(columns={'object_id': 'district_obj'})
        # dedupe in case there are multiple entries per district/time
        variable_df = variable_df.drop_duplicates(subset=['district_obj','timeperiod'])
        # merge on district_obj so each tehsil in that district gets the same value
        master_df = master_df.merge(
            variable_df[['district_obj','timeperiod', variable]],
            on=['district_obj','timeperiod'],
            how='left'
        )
    elif variable in set(tender_variables) | set(fund_variables):
        # Tehsil-keyed tender variables. Take only the value column: these files also
        # carry tender_value_source / tehsil_source provenance flags, which would
        # otherwise collide across all 11 tender variables in the merge.
        master_df = master_df.merge(
            variable_df.drop_duplicates(subset=['object_id','timeperiod'])[
                ['object_id','timeperiod', variable]],
            on=['object_id','timeperiod'],
            how='left'
        )
    else:
        # your normal object_id-level merge (rainfall/runoff/etc. carry several
        # value columns, so these are merged whole)
        variable_df = variable_df.drop(columns=static_geography_cols, errors='ignore')
        master_df = master_df.merge(
            variable_df.drop_duplicates(subset=['object_id','timeperiod']),
            on=['object_id','timeperiod'],
            how='left'
        )
#master_df.to_csv(os.getcwd() + r'/Sources/MASTER_VARIABLES_test.csv', index=False)

# Financial-year cumulative spend (FY runs April -> March).
# Built here on the full tehsil x month grid rather than in the transformers,
# because the per-month variable CSVs are sparse: a month with no tender simply
# has no row, so a cumsum taken there would skip months instead of carrying the
# running total forward.
cumsum_variables = [*tender_variables, 'relief_and_mitigation_sanction_value']
master_df[cumsum_variables] = master_df[cumsum_variables].fillna(0)

timeperiod_year = master_df['timeperiod'].str[:4].astype(int)
timeperiod_month = master_df['timeperiod'].str[5:7].astype(int)
master_df['financial_year'] = timeperiod_year.where(timeperiod_month >= 4, timeperiod_year - 1)

# Sort only to make the cumsum well-defined; the assignment realigns on the index,
# so master_df keeps its original row order.
chronological = master_df.sort_values(['object_id', 'timeperiod'])
for variable in cumsum_variables:
    master_df[variable + '_fy_cumsum'] = (
        chronological.groupby(['object_id', 'financial_year'])[variable].cumsum()
    )
master_df = master_df.drop(columns=['financial_year'])

#Annual variables
master_df['year'] = master_df['timeperiod'].str[:4].astype(int)
annual_variables = ['mean_sex_ratio', 'sum_aged_population', 'sum_young_population', 'sum_population']#,
                    #'final_lu']

for variable in annual_variables:
    variable_df = pd.read_csv(variables_data_path + variable + '.csv')
    variable_df = variable_df.rename(columns = {'timeperiod': 'year'})
    master_df = master_df.merge(variable_df,
                                on = ['object_id', 'year'],
                                how='left')

zero_counts = master_df.apply(lambda x: (x == 0).sum())

print(zero_counts)
#print(master_df)



# one-time variables
# --- One-time variables (STATIC) ---
onetime_variables = [
    'Schools', 'RailLengths', 'RoadLengths',
    'slope_elevation', 'antyodaya_variables',
    'drainage_density','distance_from_river','rural_vul'
]
master_df['year'] = ''
print(master_df)
#master_df.to_csv(r'diagnostic.csv')

for variable in onetime_variables:
    print(variable)
    variable_df = pd.read_csv(variables_data_path + variable + '.csv')
    variable_df = variable_df.rename(columns = {'timeperiod': 'year'})
    variable_df['year'] = ''
    print(f"master_df shape: {master_df.shape}")
    print(f"variable_df shape: {variable_df.shape}")
    # Drop overlapping columns except merge keys to avoid duplicate columns after merge
    overlap_cols = [col for col in variable_df.columns if col in master_df.columns and col not in ['object_id', 'year']]
    variable_df = variable_df.drop(columns=overlap_cols)
    master_df = master_df.merge(variable_df,
                                on = ['object_id', 'year'],
                                how='left')


master_df = master_df.drop([#'year', #'count_gcn250_pixels',
                            'count_bhuvan_pixels', 'count_inundated_pixels'], axis=1)

#master_df['year'] = master_df['timeperiod'].str[:4]
#master_df['month'] = master_df['timeperiod'].str[-2:]

#mean of sd
master_df['max_rain'] = master_df['max_rain'].fillna(master_df.groupby(['object_id'])['max_rain'].transform('mean'))
master_df['mean_rain'] = master_df['mean_rain'].fillna(master_df.groupby(['object_id'])['mean_rain'].transform('mean'))
master_df['sum_rain'] = master_df['sum_rain'].fillna(master_df.groupby(['object_id'])['sum_rain'].transform('mean'))

master_df['Sum_Runoff'] = master_df['Sum_Runoff'].fillna(master_df.groupby(['object_id'])['Sum_Runoff'].transform('mean'))
master_df['Peak_Runoff'] = master_df['Peak_Runoff'].fillna(master_df.groupby(['object_id'])['Peak_Runoff'].transform('mean'))
master_df['Mean_Daily_Runoff'] = master_df['Mean_Daily_Runoff'].fillna(master_df.groupby(['object_id'])['Mean_Daily_Runoff'].transform('mean'))


# Impute missing ANTYODAYA vars
master_df['block_nosanitation_hhds_pct'] = master_df['block_nosanitation_hhds_pct'].fillna(master_df.groupby(['district'])['block_nosanitation_hhds_pct'].transform('mean'))
master_df['block_piped_hhds_pct'] = master_df['block_piped_hhds_pct'].fillna(master_df.groupby(['district'])['block_piped_hhds_pct'].transform('mean'))
master_df['avg_tele'] = master_df['avg_tele'].fillna(master_df.groupby(['district'])['avg_tele'].transform('median')) #median
master_df['avg_electricity'] = master_df['avg_electricity'].fillna(master_df.groupby(['district'])['avg_electricity'].transform('mean'))
master_df['net_sown_area_in_hac'] = master_df['net_sown_area_in_hac'].fillna(master_df.groupby(['district'])['net_sown_area_in_hac'].transform('mean'))
'''
# Impute missing NDVI and NDBI
master_df = master_df.sort_values(by=['object_id', 'timeperiod'])
master_df['mean_ndvi'] = master_df['mean_ndvi'].ffill()
master_df['mean_ndbi'] = master_df['mean_ndbi'].ffill()
'''
master_df = master_df.drop(columns=['district_obj'])

# Impute all other vars with 0. Labels are excluded: zero-filling them is what
# turned missing tehsil names into a literal '0' instead of surfacing the gap.
value_cols = [c for c in master_df.columns if c not in static_geography_cols]
master_df[value_cols] = master_df[value_cols].fillna(0)
# Drop columns with suffixes "_x" and "_y"
master_df = master_df.loc[:, ~master_df.columns.str.endswith('_x') & ~master_df.columns.str.endswith('_y')]

master_df.to_csv(os.getcwd() + r'/Sources/MASTER_VARIABLES.csv', index=False)
#master_df[master_df.duplicated(subset= ['object_id', 'timeperiod'])].to_csv('MASTER_VARIABLES.csv', index=False)

print(master_df.shape)