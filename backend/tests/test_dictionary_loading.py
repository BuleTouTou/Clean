import re
from zipfile import ZipFile

import openpyxl
import pytest

from backend import core


def workbook(path, rows, broken_dimension=False):
    wb=openpyxl.Workbook()
    for row in rows: wb.active.append(row)
    wb.save(path);wb.close()
    if broken_dimension:
        with ZipFile(path) as z: entries={name:z.read(name) for name in z.namelist()}
        entries['xl/worksheets/sheet1.xml']=re.sub(rb'<dimension ref="[^"]+"',b'<dimension ref="A1"',entries['xl/worksheets/sheet1.xml'])
        with ZipFile(path,'w') as z:
            for name,data in entries.items():z.writestr(name,data)
    return core.resource_signature(path)


@pytest.mark.parametrize('name_header',['楼盘','小区'])
@pytest.mark.parametrize('broken_dimension',[False,True])
def test_estate_headers_and_wps_dimension_keep_all_rows(tmp_path,name_header,broken_dimension):
    sig=workbook(tmp_path/'estate.xlsx',[
        ['行政区','商圈',name_header,'期名','别名'],
        ['示例区','示例商圈','示例楼盘','一期','别名'],
        [None],
        ['示例区','示例商圈','另一个楼盘'],
    ],broken_dimension)
    assert core._load_estate_rows(sig)==(
        ('示例楼盘','别名','示例区','示例商圈','一期'),
        ('另一个楼盘','','示例区','示例商圈',''),
    )


def test_unit_wps_dimension_and_empty_unit_preserve_buildings(tmp_path):
    sig=workbook(tmp_path/'units.xlsx',[
        ['楼盘','期名','座栋','单元'],
        ['示例楼盘','一期','1号楼','1单元'],
        [None],
        ['示例楼盘','一期','2号楼'],
    ],True)
    catalog=core._load_unit_catalog(sig)
    assert catalog['by_estate']['示例楼盘']=={'1号楼':{'1单元'},'2号楼':{''}}
    assert core.phase_building_index({'楼盘':'示例楼盘','期名':'一期'},catalog)==catalog['by_estate']['示例楼盘']


@pytest.mark.parametrize('kind,headers',[('estate',['楼盘','行政区']),('unit',['楼盘','单元'])])
def test_missing_required_headers_gives_clear_error(tmp_path,kind,headers):
    sig=workbook(tmp_path/f'{kind}.xlsx',[headers])
    fn=core._load_estate_rows if kind=='estate' else core._load_unit_catalog
    with pytest.raises(ValueError,match='缺少必要列'):fn(sig)
