import io
from zipfile import ZipFile, ZipExtFile, ZIP_DEFLATED

import openpyxl
from fastapi.testclient import TestClient

from backend import core
from backend.app import app
from backend.tests.test_upload_reliability import login_task, post_upload


def make_book(path, rows=10000, shared=False):
    book = openpyxl.Workbook()
    hidden = book.create_sheet("隐藏空表")
    hidden.sheet_state = "hidden"
    seed = io.BytesIO()
    book.save(seed)
    with ZipFile(seed) as source, ZipFile(path, "w", ZIP_DEFLATED) as output:
        for name in source.namelist():
            if name != "xl/worksheets/sheet1.xml":
                output.writestr(name, source.read(name))
        # Omit dimension metadata: exact totals cannot be inferred from a preview.
        cells = ['<row r="1"><c r="A1" t="s"><v>1</v></c><c r="B1" t="inlineStr"><is><t>价格</t></is></c></row>' if shared else '<row r="1"><c r="A1" t="inlineStr"><is><t>楼盘</t></is></c><c r="B1" t="inlineStr"><is><t>价格</t></is></c></row>']
        cells.extend(f'<row r="{r}"><c r="A{r}" t="inlineStr"><is><t>虚构楼盘</t></is></c><c r="B{r}" t="n"><v>{r}</v></c></row>' for r in range(2, rows + 2))
        output.writestr("xl/worksheets/sheet1.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>' + ''.join(cells) + '</sheetData></worksheet>')
        if shared:
            output.writestr("xl/sharedStrings.xml", '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><si><t>unused</t></si><si><r><t>楼</t></r><r><t>盘</t></r></si>' + '<si><t>irrelevant trailing text</t></si>' * 100000 + '</sst>')


def test_preview_stops_reading_sheet_and_shared_string_tails(tmp_path, monkeypatch):
    source = tmp_path / "large.xlsx"
    make_book(source, shared=True)
    reads = {}
    original = ZipExtFile.read

    def track(self, *args, **kwargs):
        data = original(self, *args, **kwargs)
        reads[self.name] = reads.get(self.name, 0) + len(data)
        return data

    monkeypatch.setattr(ZipExtFile, "read", track)
    stages = []
    sheets = core.inspect_upload(source, stages.append)[1]
    for name in ("xl/worksheets/sheet1.xml", "xl/sharedStrings.xml"):
        # Allow parser read-ahead, but not a full parse of either XML member.
        assert reads[name] < 65536
    assert sheets[0]["rows"] is None
    assert sheets[0]["previewLimited"] is True
    assert sheets[0]["preview"][0] == ["楼盘", "价格"]
    assert sheets[1]["hidden"] is True and sheets[1]["rows"] == 0
    assert any("1/2" in stage for stage in stages)
    assert stages[-1] == "正在读取预览所需文本"


def test_short_sheet_keeps_exact_count(tmp_path):
    source = tmp_path / "small.xlsx"
    make_book(source, rows=3)
    sheet = core.inspect_upload(source)[1][0]
    assert sheet["rows"] == 3 and not sheet["previewLimited"]


def test_selected_sheet_reads_beyond_preview_and_reports_exact_count(tmp_path):
    source = tmp_path / "full.xlsx"
    make_book(source, rows=80)
    with TestClient(app) as client:
        task = login_task(client)
        uploaded = post_upload(client, task, source.read_bytes()).json()
        assert uploaded["sheets"][0]["rows"] is None
        selected = client.post("/api/select-sheet", json={"taskId": task, "sheet": "Sheet", "headerRow": 1})
        assert selected.status_code == 200
        assert selected.json()["rows"] == 80
        assert core.TASKS[task]["rows"][-1]["价格"] == 81


def test_preview_resolves_high_shared_string_index(tmp_path):
    source = tmp_path / "late-text.xlsx"
    make_book(source, rows=2, shared=True)
    # A header may reference a late shared string; do not substitute its index
    # or stop at an arbitrary number of strings before finding the real text.
    with ZipFile(source) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    entries["xl/worksheets/sheet1.xml"] = entries["xl/worksheets/sheet1.xml"].replace(b'<v>1</v>', b'<v>100001</v>')
    with ZipFile(source, "w", ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    assert core.inspect_upload(source)[1][0]["preview"][0][0] == "irrelevant trailing text"
