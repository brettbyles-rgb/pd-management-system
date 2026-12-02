"""Read-only activity workbooks for catalogue administration."""
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from .database import database_object_exists


def _sheet(workbook, name, headers, rows):
    sheet = workbook.create_sheet(name)
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
    for row in sheet:
        for cell in row:
            if isinstance(cell.value, str):
                cell.data_type = 's'  # PD numbers and user text must remain literal text.
    for cell in sheet[1]:
        cell.font = Font(bold=True, color='FFFFFF')
        cell.fill = PatternFill('solid', fgColor='173E56')
    sheet.freeze_panes = 'A2'
    sheet.auto_filter.ref = sheet.dimensions
    for index, column in enumerate(sheet.columns, 1):
        width = max(len(str(cell.value or '')) for cell in column) + 2
        sheet.column_dimensions[get_column_letter(index)].width = min(65, max(16, width))
    return sheet


def export_activity_workbook(connection, *, assignments=False):
    workbook = Workbook()
    workbook.remove(workbook.active)
    definitions = []
    if database_object_exists(connection, 'activity_definitions'):
        definitions = [dict(row) for row in connection.execute(
            'SELECT id,plain_label,match_label,cluster_id,discriminating '
            'FROM activity_definitions ORDER BY plain_label,id')]
    if not assignments:
        _sheet(workbook, 'Activity master',
               ['activity_id', 'activity_label', 'match_label', 'cluster_id',
                'discriminating', 'available_for_assignment'],
               [(r['id'], r['plain_label'], r['match_label'], r['cluster_id'],
                 bool(r['discriminating']), r['cluster_id'] is not None) for r in definitions])
    else:
        roles = [dict(row) for row in connection.execute(
            'SELECT id,position_description_no,role_title,classification_grade_band,record_status '
            'FROM position_descriptions ORDER BY position_description_no,id')]
        assigned = {}
        if database_object_exists(connection, 'position_description_activities'):
            for row in connection.execute(
                'SELECT position_description_id,activity_id,activity_rank,source '
                'FROM position_description_activities ORDER BY position_description_id,activity_rank,activity_id'):
                assigned.setdefault(row['position_description_id'], []).append(dict(row))
        labels = {row['id']: row['plain_label'] for row in definitions}
        reviewed = {}
        if database_object_exists(connection, 'pd_pathway_preparation'):
            reviewed = {r['position_description_id']: bool(r['activities_reviewed'])
                        for r in connection.execute('SELECT position_description_id,activities_reviewed FROM pd_pathway_preparation')}
        statuses = {'active': 'Published', 'draft': 'Draft', 'awaiting_publication': 'Awaiting publication',
                    'withdrawn': 'Withdrawn', 'archived': 'Archived'}
        summary, details = [], []
        for role in roles:
            items = assigned.get(role['id'], [])
            base = [role['position_description_no'], role['role_title'], role['classification_grade_band'],
                    statuses.get(role['record_status'], role['record_status']), role['id'],
                    reviewed.get(role['id'], False)]
            summary.append(base + [len(items), '\n'.join(item['activity_id'] for item in items),
                                   '\n'.join(labels.get(item['activity_id'], item['activity_id']) for item in items)])
            for item in items:
                details.append(base + [item['activity_rank'], item['activity_id'],
                                       labels.get(item['activity_id'], ''), item['source']])
        headers = ['pd_number', 'role_title', 'grade', 'catalogue_status', 'catalogue_record_id', 'activities_reviewed']
        _sheet(workbook, 'Roles', headers + ['activity_count', 'activity_ids', 'assigned_activities'], summary)
        _sheet(workbook, 'Role activity assignments', headers + ['activity_rank', 'activity_id', 'activity_label', 'assignment_source'], details)
    _sheet(workbook, 'README', ['Item', 'Description'], [
        ('Scope', 'All catalogue statuses, independent of screen filters.' if assignments else 'All activity definitions, including those not currently available for assignment.'),
        ('Format', 'Download for review and analysis; this file is not an import template.'),
        ('Roles', 'The Roles sheet includes records with no activities; assignment detail has one row per assigned activity.' if assignments else 'Only activities with a cluster are available in the guided assignment step.'),
        ('Identity', 'Full PD numbers are preserved. Catalogue record IDs distinguish any legacy duplicate records.'),
    ])
    output = BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()
