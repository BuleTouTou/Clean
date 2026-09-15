"""Position-based workbook parsing. The original workbook is never edited in place."""
import csv
import io
import re
import unicodedata
import zipfile
from copy import copy
from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import Workbook, load_workbook
from .phone_provider import STATUS_LABELS

MAX_BYTES = 20 * 1024 * 1024
MAX_ROWS = 50000
MAX_COLUMNS = 512


def workbook(data, name):
    if len(data) > MAX_BYTES:
        raise ValueError('文件不能超过 20MB')
    suffix = Path(name).suffix.lower()
    if suffix == '.csv':
        for encoding in ('utf-8-sig', 'gb18030'):
            try:
                content = data.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        else:
            raise ValueError('CSV 编码无法识别，请使用 UTF-8')
        wb = Workbook()
        for index, row in enumerate(csv.reader(io.StringIO(content)), 1):
            if index > MAX_ROWS + 100 or len(row) > MAX_COLUMNS:
                raise ValueError('文件行数或列数超过限制')
            # CSV is text, including strings starting with =.
            for col, value in enumerate(row, 1):
                if len(value) > 32767:
                    raise ValueError('CSV 单元格超过 Excel 文本上限，请拆分后上传')
                cell = wb.active.cell(index, col, value)
                cell.data_type = 's'
        return wb
    if suffix == '.xls':
        from .core import convert_xls
        with TemporaryDirectory(prefix='clean-phone-') as directory:
            source = Path(directory) / 'source.xls'
            source.write_bytes(data)
            converted = convert_xls(source)
            return workbook(Path(converted).read_bytes(), 'source.xlsx')
    if suffix != '.xlsx':
        raise ValueError('仅支持 xlsx、xls、csv')
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if sum(item.file_size for item in archive.infolist()) > 150 * 1024 * 1024:
                raise ValueError('解压后文件过大，请拆分文件')
        wb = load_workbook(io.BytesIO(data), data_only=False)
        if any(ws.max_row > MAX_ROWS + 100 or ws.max_column > MAX_COLUMNS for ws in wb):
            raise ValueError('文件最多支持 50000 条数据、512 列，请移除多余格式或拆分文件')
        return wb
    except ValueError:
        raise
    except Exception:
        raise ValueError('无法读取工作簿，请确认文件未损坏或加密') from None


def last_row(ws):
    width = ws.max_column
    return next((row for row in range(ws.max_row, 0, -1)
                 if any(ws.cell(row, col).value is not None for col in range(1, width + 1))), 1)


def text(value):
    return '' if value is None else str(value)


def masked(value):
    value = unicodedata.normalize('NFKC', text(value))
    value = re.sub(r'(?<!\d)(?:(?:\+86|0086)[ -]*)?1[ -]*[3-9](?:[ -]*\d){9}(?!\d)',
                   lambda match: re.sub(r'\D', '', match[0])[-11:-8] + '****' + re.sub(r'\D', '', match[0])[-4:], value)
    return re.sub(r'(?<!\d)\+?\d(?:[\s()\-]*\d){6,}', lambda match: re.sub(r'\D', '', match[0])[:3] + '****' + re.sub(r'\D', '', match[0])[-4:], value)[:150]


def inspect(data, name):
    wb = workbook(data, name)
    return [{'name': ws.title, 'rows': last_row(ws), 'columns': ws.max_column,
             'hidden': ws.sheet_state != 'visible',
             'preview': [[masked(cell.value) for cell in row] for row in ws.iter_rows(max_row=min(6, ws.max_row))]}
            for ws in wb]


def pieces(cell):
    value = cell.value
    if value is None or not str(value).strip():
        return [('', 'MISSING')]
    if cell.data_type == 'f':
        return [('', 'INVALID')]
    if isinstance(value, bool):
        return [('', 'INVALID')]
    if isinstance(value, (int, float)):
        if value != int(value) or abs(value) >= 10**15:
            return [('', 'INVALID')]
        value = str(int(value))
    value = unicodedata.normalize('NFKC', str(value)).strip()
    result = []
    for part in re.split(r'[,;\n\r/、|]+', value):
        # Split spaces only when every group is a complete mobile number.
        groups = part.split()
        parts = groups if len(groups) > 1 and all(re.fullmatch(r'(?:\+86|0086)?1\d{10}', p) for p in groups) else [part]
        for item in parts:
            item = re.sub(r'[\s\-]', '', item)
            item = re.sub(r'^(?:\+86|0086)', '', item)
            if not item:
                status = 'MISSING'
            elif '*' in item:
                status = 'INCOMPLETE'
            elif re.fullmatch(r'192\d{8}', item):
                status = 'UNSUPPORTED'
            elif re.fullmatch(r'1[3-9]\d{9}', item):
                status = ''
            elif re.fullmatch(r'(?:0\d{9,11}|\+\d{7,15}|0\d{9,11}(?:转|#)\d+)', item):
                status = 'UNSUPPORTED'
            else:
                status = 'INVALID'
            result.append((item if not status else masked(item), status))
    return result or [('', 'MISSING')]


def precheck(data, name, sheet, header, start, end, columns):
    wb = workbook(data, name)
    if sheet not in wb.sheetnames:
        raise ValueError('工作表不存在')
    ws = wb[sheet]
    width = ws.max_column
    end = min(end, last_row(ws))
    if not 1 <= header < start <= end or end - start + 1 > MAX_ROWS:
        raise ValueError('请检查标题行、起止行；数据最多 50000 行')
    if not columns or len(set(columns)) != len(columns) or any(c < 1 or c > width for c in columns):
        raise ValueError('请至少选择一个有效的业主电话列')
    columns = sorted(columns)
    headers = [text(ws.cell(header, col).value) for col in range(1, width + 1)]
    rows, numbers, local = [], set(), {}
    for row in range(start, end + 1):
        occurrences = []
        for col in columns:
            for ordinal, (phone, status) in enumerate(pieces(ws.cell(row, col)), 1):
                occurrences.append((col, ordinal, phone, status))
                if status:
                    local[status] = local.get(status, 0) + 1
                else:
                    numbers.add(phone)
        if len(occurrences) > 1 and sum(len(headers[col-1]) + len(str(ordinal)) + 10 for col, ordinal, _, _ in occurrences) > 32767:
            raise ValueError('单行号码状态会超过 Excel 文本上限，请拆分电话列或数据后上传')
        rows.append((row, [masked(ws.cell(row, col).value) for col in range(1, width + 1)], occurrences))
    if len(numbers) > MAX_ROWS:
        raise ValueError('有效去重号码超过 50000 个，请拆分任务')
    return headers, rows, numbers, local, end


def write_result(data, name, sheet, header, statuses, metadata, normal_rows):
    """Export one source sheet and two disjoint, ordered row partitions."""
    wb = workbook(data, name)
    ws = wb[sheet]
    # A snapshot must not recalculate formulas against removed sheets or shifted rows.
    cached = load_workbook(io.BytesIO(data), data_only=True)[sheet] if Path(name).suffix.lower() == '.xlsx' else None
    for row in ws:
        for cell in row:
            if cell.data_type == 'f':
                value = cached.cell(cell.row, cell.column).value if cached else None
                if value is not None:
                    cell.value = value
                else:
                    cell.data_type = 's'
    for other in list(wb):
        if other is not ws:
            wb.remove(other)
    if ws.title in {'号码异常', '号码正常'}:
        ws.title = '房源数据'
    ws.sheet_state = 'visible'
    wb.active = 0
    last = ws.max_column + 1
    names = {text(ws.cell(header, col).value) for col in range(1, last)}
    for col in range(1, last):
        if ws.cell(header, col).value == '号码状态':
            replacement, i = '号码状态（原文件）', 2
            while replacement in names:
                replacement = f'号码状态（原文件{i}）'
                i += 1
            ws.cell(header, col, replacement)
            names.add(replacement)
    ws.cell(header, last, '号码状态')
    ws.cell(header, last)._style = copy(ws.cell(header, max(1, last - 1))._style)
    ws.column_dimensions[ws.cell(header, last).column_letter].width = 45
    from openpyxl.comments import Comment
    from openpyxl.styles import Alignment
    ws.cell(header, last).comment = Comment('\n'.join(f'{key}：{value}' for key, value in metadata.items()), 'Clean')
    for row, label in statuses.items():
        cell = ws.cell(row, last, label)
        cell.data_type = 's'
        cell.alignment = Alignment(wrap_text=True, vertical='top')
    for title, selected_rows in [('号码异常', set(statuses) - set(normal_rows)), ('号码正常', set(normal_rows))]:
        target = wb.create_sheet(title)
        target.freeze_panes = 'A2'
        for col in range(1, last + 1):
            letter = ws.cell(header, col).column_letter
            target.column_dimensions[letter].width = ws.column_dimensions[letter].width
        for target_row, source_row in enumerate([header] + sorted(selected_rows), 1):
            target.row_dimensions[target_row].height = ws.row_dimensions[source_row].height
            for col in range(1, last + 1):
                src = ws.cell(source_row, col)
                dest = target.cell(target_row, col, src.value)
                dest.data_type = src.data_type
                dest._style = copy(src._style)
                if src.comment:
                    dest.comment = copy(src.comment)
                if src.hyperlink:
                    dest.hyperlink = copy(src.hyperlink)
        target.auto_filter.ref = target.dimensions
    output = io.BytesIO()
    wb.save(output)
    return output.getvalue()


def label_occurrences(headers, occurrences):
    labels = [f'{headers[col - 1] or "第" + str(col) + "列"}#{ordinal}：{STATUS_LABELS[status]}'
              for col, ordinal, status in occurrences]
    return STATUS_LABELS[occurrences[0][2]] if len(labels) == 1 else '；'.join(labels)
