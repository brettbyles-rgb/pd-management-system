"""Read and write the authored two-grid adjacency format.

Workbook cells blank/1/2 mean distant/adjacent/close. Database tiers retain
their historical 2/1/0 encoding, converted only at this boundary.
"""
from .job_family_import import _code
from .pathways.adjacency import AdjacencyResolver, automatic_match

BASELINE = "Family baseline"
LEAVES = "Leaf exceptions"


def parse_grids(workbook, framework):
    nodes = {row["code"]: row for row in framework}
    resolver = AdjacencyResolver(nodes, {})
    families = {code for code, row in nodes.items() if row["level"].lower() == "job family"}
    entries = {}
    for name in (BASELINE, LEAVES):
        if name not in workbook.sheetnames:
            raise ValueError(f"Missing adjacency sheet: {name}")
        rows = list(workbook[name].values)
        targets = [_code(v) for v in rows[0][2:]]
        sources = [_code(row[0]) for row in rows[2:] if row[0] is not None]
        if len(set(targets)) != len(targets) or set(sources) != set(targets) or len(sources) != len(targets):
            raise ValueError(f"{name}: row and column IDs must be unique and match")
        if not set(targets) <= nodes.keys():
            raise ValueError(f"{name}: unknown framework IDs: {sorted(set(targets) - nodes.keys())}")
        expected = families if name == BASELINE else {code for code in nodes if not resolver.children.get(code)}
        if set(targets) != expected:
            raise ValueError(f"{name}: IDs must match the framework's {'families' if name == BASELINE else 'leaf units'}")
        cells = {}
        for row in rows[2:]:
            if row[0] is None:
                continue
            source = _code(row[0])
            for target, value in zip(targets, row[2:]):
                if value is None or value == "":
                    continue
                if isinstance(value, bool) or value not in (1, 2):
                    raise ValueError(f"{name}: {source} / {target} must be blank, 1 or 2")
                if automatic_match(resolver.path(source), resolver.path(target)):
                    raise ValueError(f"{name}: identical units and shared sub-families are automatic: {source} / {target}")
                cells[source, target] = 2 - int(value)
        for (a, b), tier in cells.items():
            if (b, a) in cells and cells[b, a] != tier:
                raise ValueError(f"{name}: conflicting mirrored values for {a} / {b}")
            entries[a, b] = entries[b, a] = tier
    return [{"source_family_code": a, "target_family_code": b, "tier": tier,
             "rationale": "cascade-v1"} for (a, b), tier in sorted(entries.items())]


def append_grids(workbook, framework, adjacency):
    from openpyxl.styles import PatternFill, Font
    from openpyxl.worksheet.datavalidation import DataValidation
    nodes = {str(row["code"]): row for row in framework}
    resolver = AdjacencyResolver(nodes, adjacency)
    families = [code for code, row in nodes.items() if row["level"].lower() == "job family"]
    leaves = [code for code in nodes if not resolver.children.get(code)]
    for name, codes in ((BASELINE, families), (LEAVES, leaves)):
        sheet = workbook.create_sheet(name)
        sheet.append([None, "Code", *codes])
        sheet.append(["Code / Name", None, *[nodes[c]["name"] for c in codes]])
        for code in codes:
            sheet.append([code, nodes[code]["name"], *[None] * len(codes)])
        for i, a in enumerate(codes, 3):
            for j, b in enumerate(codes, 3):
                cell = sheet.cell(i, j)
                if automatic_match(resolver.path(a), resolver.path(b)):
                    cell.fill = PatternFill("solid", fgColor="D9D9D9")
                elif j > i:
                    tier = adjacency.get((a, b), adjacency.get((b, a), 2))
                    cell.value = {0: 2, 1: 1, 2: None}[tier]
                elif j < i:
                    cell.fill = PatternFill("solid", fgColor="EEEEEE")
        sheet.freeze_panes = "C3"
        sheet.column_dimensions["A"].width = 20
        sheet.column_dimensions["B"].width = 42
        sheet.row_dimensions[2].height = 90
        from openpyxl.styles import Alignment
        for cell in sheet[2][2:]:
            cell.alignment = Alignment(textRotation=90)
        for row in (sheet[1], sheet[2]):
            for cell in row:
                cell.font = Font(bold=True)
        if codes:
            validation = DataValidation(type="whole", operator="between", formula1=1, formula2=2, allow_blank=True)
            validation.showErrorMessage = True
            sheet.add_data_validation(validation)
            validation.add(f"C3:{sheet.cell(len(codes)+2, len(codes)+2).coordinate}")
    units = workbook.create_sheet("Units")
    units.append(["Code (ID)", "Level", "Job family", "Subfamily", "Specialisation", "Name"])
    for code in leaves:
        path = resolver.path(code)
        units.append([code, nodes[code]["level"], *[nodes[p]["name"] if p else None for p in path], nodes[code]["name"]])
    units.freeze_panes = "A2"
    for column in "ABCDEF":
        units.column_dimensions[column].width = 32
