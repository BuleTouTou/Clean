"""Inspect XLSX metadata without materialising cells or shared strings."""
from __future__ import annotations

import posixpath
from pathlib import Path
from collections.abc import Callable
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from openpyxl.styles.numbers import BUILTIN_FORMATS, is_date_format, is_timedelta_format
from openpyxl.utils.datetime import CALENDAR_MAC_1904, CALENDAR_WINDOWS_1900, from_excel

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


def inspect_xlsx(path: Path, detect_header, progress: Callable[[str], None] | None = None) -> list[dict]:
    sheets = []
    with ZipFile(path) as archive:
        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        properties = workbook.find(f"{NS}workbookPr")
        epoch = CALENDAR_MAC_1904 if properties is not None and properties.attrib.get("date1904") in {"1", "true"} else CALENDAR_WINDOWS_1900
        date_styles = {}
        if "xl/styles.xml" in archive.namelist():
            styles = ET.fromstring(archive.read("xl/styles.xml"))
            formats = dict(BUILTIN_FORMATS)
            formats.update({int(item.attrib["numFmtId"]): item.attrib["formatCode"] for item in styles.findall(f"{NS}numFmts/{NS}numFmt")})
            for index, item in enumerate(styles.findall(f"{NS}cellXfs/{NS}xf")):
                number_format = formats.get(int(item.attrib.get("numFmtId", 0)), "")
                if is_date_format(number_format):
                    date_styles[index] = is_timedelta_format(number_format)
        relationships = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
        targets = {
            item.attrib["Id"]: posixpath.normpath(
                item.attrib["Target"].lstrip("/")
                if item.attrib["Target"].startswith("/")
                else "xl/" + item.attrib["Target"]
            )
            for item in relationships
        }
        shared_ids: set[int] = set()
        workbook_sheets = workbook.findall(f"{NS}sheets/{NS}sheet")
        for sheet_index, sheet in enumerate(workbook_sheets, 1):
            if progress:
                progress(f"正在读取工作表预览 {sheet_index}/{len(workbook_sheets)}：{sheet.attrib['name']}")
            sample: list[list] = []
            merged = []
            last_value_row = 0
            max_column = 0
            preview_limited = False
            previous_row = 0
            with archive.open(targets[sheet.attrib[f"{REL}id"]]) as source:
                # Remove processed nodes from parents, not merely clear them:
                # otherwise a large worksheet retains millions of empty nodes.
                stack = []
                for event, element in ET.iterparse(source, events=("start", "end")):
                    if event == "start":
                        # Stop before decoding cells from a row beyond the preview,
                        # including a distant row containing formatting only.
                        if element.tag == f"{NS}row":
                            previous_row = int(element.attrib.get("r", previous_row + 1))
                            if previous_row > 30:
                                preview_limited = True
                                break
                        stack.append(element)
                        continue
                    if element.tag == f"{NS}row":
                        row_number = previous_row
                        values: list = []
                        has_value = False
                        for cell in element.findall(f"{NS}c"):
                            address = cell.attrib.get("r", "A1")
                            column = 0
                            for letter in address:
                                if not letter.isalpha():
                                    break
                                column = column * 26 + ord(letter.upper()) - 64
                            max_column = max(max_column, column)
                            value_node = cell.find(f"{NS}v")
                            value = value_node.text if value_node is not None else None
                            cell_type = cell.attrib.get("t")
                            if cell_type == "inlineStr":
                                value = "".join(node.text or "" for node in cell.findall(f"{NS}is//{NS}t"))
                            has_value = has_value or value not in (None, "")
                            if 1 <= row_number <= 30 and 1 <= column <= 1024:
                                if cell_type == "s" and value is not None:
                                    value = ("shared", int(value))
                                    shared_ids.add(value[1])
                                elif cell_type == "b" and value is not None:
                                    value = bool(int(value))
                                elif cell_type in (None, "n") and value is not None:
                                    value = float(value) if any(char in value for char in ".Ee") else int(value)
                                    style = int(cell.attrib.get("s", 0))
                                    if style in date_styles:
                                        value = from_excel(value, epoch, timedelta=date_styles[style])
                                while len(values) < column:
                                    values.append(None)
                                values[column - 1] = value
                        if has_value:
                            last_value_row = max(last_value_row, row_number)
                        if 1 <= row_number <= 30:
                            while len(sample) < row_number:
                                sample.append([])
                            sample[row_number - 1] = values
                        if len(stack) > 1:
                            stack[-2].remove(element)
                        element.clear()
                        if row_number >= 30:
                            preview_limited = True
                            break
                    elif element.tag == f"{NS}mergeCell":
                        if len(merged) < 50:
                            merged.append(element.attrib["ref"])
                        if len(stack) > 1:
                            stack[-2].remove(element)
                        element.clear()
                    stack.pop()
            sheets.append({
                "name": sheet.attrib["name"],
                "hidden": sheet.attrib.get("state", "visible") != "visible",
                "sample": sample,
                "lastValueRow": last_value_row,
                "cols": max_column,
                "merged": merged,
                "previewLimited": preview_limited,
            })

        shared_values: dict[int, str] = {}
        if shared_ids and "xl/sharedStrings.xml" in archive.namelist():
            if progress:
                progress("正在读取预览所需文本")
            with archive.open("xl/sharedStrings.xml") as source:
                root = None
                index = 0
                for event, element in ET.iterparse(source, events=("start", "end")):
                    if root is None:
                        root = element
                    if event == "end" and element.tag == f"{NS}si":
                        if index in shared_ids:
                            shared_values[index] = "".join(node.text or "" for node in element.iter(f"{NS}t"))
                        root.remove(element)
                        element.clear()
                        index += 1
                        if len(shared_values) == len(shared_ids):
                            break

        for sheet in sheets:
            sample = sheet.pop("sample")
            for row in sample:
                for index, value in enumerate(row):
                    if isinstance(value, tuple):
                        row[index] = shared_values.get(value[1], "")
            header_index = detect_header(sample)
            sheet["headerRow"] = header_index + 1
            last_value_row = sheet.pop("lastValueRow")
            sheet["rows"] = None if sheet["previewLimited"] else max(0, last_value_row - header_index - 1)
            sheet["preview"] = [["" if value is None else str(value) for value in row[:20]] for row in sample[:5]]
    return sheets
