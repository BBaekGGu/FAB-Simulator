"""In-memory sheet fixtures exercise alternate SMT schemas without editing files."""
from datetime import datetime, timedelta
import pytest
from Data.data_loader import DataLoader


class Sheet:
    def __init__(self, title, headers, rows):
        self.title = title
        self.content = [headers, *rows]

    def reset_dimensions(self):
        pass

    def iter_rows(self, values_only=True):
        return iter(self.content)


class Workbook:
    def __init__(self, sheets):
        self.sheets = {s.title: s for s in sheets}
        self.sheetnames = list(self.sheets)

    def __getitem__(self, title):
        return self.sheets[title]

    def __iter__(self):
        return iter(self.sheets.values())


def workbook():
    tool_header = ['AREA', 'TOOLGROUP', 'NUMBER OF TOOLS', 'CASCADINGTOOL',
        'BATCHINGTOOL', 'BATCHCRITERION', 'BATCHING UNIT', 'LOADINGTIME', 'LT UNITS',
        'UNLOADINGTIME', 'ULT UNITS', 'TOOLGROUPLOCATION', 'DISPATCHING',
        'Ranking 1', 'Ranking 2', 'Ranking 3', 'TOOL WAKE UP Ranking']
    tool = ['A', 'G', 3, None, 'yes', 'same step, same product', 'Wafer', 1, 'min',
            2, 'sec', 'Fab', 'Setupavoidancerule', 'Highest Lotpriority', 'Least Setuptime', 'Critical Ratio', None]
    route_header = ['ROUTE', 'STEP', 'STEP DESCRIPTION', 'AREA', 'TOOLGROUP', 'PROCESSING UNIT',
        'PROCESSINGTIME DISTRIBUTION', 'MEAN', 'OFFSET', 'PT UNITS', 'CASCADING INTERVAL', 'C Units',
        'BATCH MINIMUM', 'BATCH MAXIMUM', 'SETUP', 'WHEN', 'SETUP DISTRIBUTION', 'SETUP TIME', 'OFFSET',
        'ST UNITS', 'STEP FOR LTL DEDICATION', 'REWORK PROBABILITY in %', 'R UNIT', 'STEP FOR REWORK',
        'PROCESSING PROBABILITY in % (Sampling)', 'STEP FOR CRITICAL QUEUE TIME', 'CQT', 'CQTUNITS']
    step = ['Route_Product_E3', '1', 'test', 'A', 'G', 'Batch', 'uniform', 5, 1, 'min', None, None,
            1, 150, 'S', 'always', 'uniform', 4, 2, 'sec', None, None, None, None, None, None, None, None]
    release_header = ['PRODUCT NAME', 'ROUTE NAME', 'LOT NAME/TYPE', 'PRIORITY', 'SUPERHOTLOT',
        'WAFERS PER LOT', 'START DATE', 'RELEASE DISTRIBUTION', 'RELEASE INTERVAL', 'R UNITS',
        'LOTS PER RELEASE', 'DUE DATE', 'Release Scenario']
    now = datetime(2020, 1, 1)
    regular = ['P', 'Route_Product_E3', 'regular', 10, 'no', 25, now, 'constant', 1, 'hr', 1,
               now + timedelta(days=1), None]
    engineering_header = ['PRODUCT NAME', 'ROUTE NAME', 'LOT NAME/TYPE', 'PRIORITY', 'WAFERS PER LOT',
                          'START DATE', 'DUE DATE', 'Release Scenario']
    engineer = ['E3', 'Route_Product_E3', 'engineering', 20, 3, now + timedelta(hours=2),
                now + timedelta(days=2), None]
    return Workbook([
        Sheet('Toolgroups', tool_header, [tool]), Sheet('Route_Product_E3', route_header, [step]),
        Sheet('Lotrelease', release_header, [regular]), Sheet('Lotrelease Engineering', engineering_header, [engineer]),
        Sheet('Setups', ['SETUP GROUP NAME', 'CURRENT SETUP', 'NEW SETUP', 'SETUP TIME', 'ST UNITS', 'MINIMAL NUMBER OF RUNS'],
              [['Implant_Gas', None, 'S', 1, 'min', 7]]),
        Sheet('PM', ['PM EVENT NAME'], []), Sheet('Breakdown', ['DOWN EVENT NAME'], []),
        Sheet('Transport', ['FROM LOCATION', 'TO LOCATION', 'TRANSPORTTIME DISTRIBUTION', 'MEAN', 'OFFSET', 'TT UNITS'],
              [['Fab', 'Fab', 'uniform', 7.5, 2.5, 'min']]),
    ])


def test_alias_columns_engineering_and_two_offsets():
    data = DataLoader('unused')._load(workbook())
    assert data.groups['G'].count == 3
    assert data.groups['G'].kind == 'batch'
    step = data.routes['Route_Product_E3'].steps[0]
    assert step.mean == 300 and step.offset == 60
    assert step.setup_time == 4 and step.setup_offset == 2
    assert data.setup_min_runs['S'] == 7
    assert len(data.releases) == 2
    assert data.releases[1].interval is None and data.releases[1].wafers == 3
    assert data.releases[0].interval == 3600


def test_invalid_route_group_rejected():
    w = workbook()
    w['Route_Product_E3'].content[1][4] = 'MISSING'
    with pytest.raises(ValueError, match='unknown toolgroup'):
        DataLoader('unused')._load(w)


def test_missing_variable_sheet_is_explicit():
    with pytest.raises(ValueError, match='Missing release sheet'):
        DataLoader('unused', release_mode='variable')._load(workbook())


def test_variable_release_retains_individual_due_dates_and_is_not_periodic():
    w = workbook()
    original = w['Lotrelease'].content
    later = list(original[1])
    later[11] += timedelta(days=2)
    variable = Sheet('Lotrelease - variable due dates', original[0], [original[1], later])
    w.sheets[variable.title] = variable
    w.sheetnames.append(variable.title)
    data = DataLoader('unused', release_mode='variable')._load(w)
    assert len(data.releases) == 3  # two variable-due-date records plus engineering
    assert all(spec.interval is None for spec in data.releases)
    assert (data.releases[1].due - data.releases[0].due) == timedelta(days=2)
