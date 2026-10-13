"""Personnel import, scoped durable rules and transient task analysis."""
from copy import deepcopy
from datetime import datetime, timezone, timedelta
import hashlib
import io
import json
import uuid
from pathlib import Path

import openpyxl
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from .db import Base, get_engine, get_session_factory
from .role_models import RoleGroup, RoleVersion, RoleUpload, RoleReceipt
from .role_engine import ROLES, analyze, identity, text

def analyze_input(task, state=None):
    return analyze(task.get("role_source", task), task_headers(task), state)

class RoleError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status

def now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')

def digest(body):
    return hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()

def init():
    # Containers run Alembic; SQLite tests and direct runs register new tables.
    if get_engine().dialect.name == 'sqlite':
        Base.metadata.create_all(get_engine(), tables=[m.__table__ for m in (RoleGroup, RoleVersion, RoleUpload, RoleReceipt)])

def owned(session, group_id, user_id):
    group = session.get(RoleGroup, group_id)
    if group is None or group.user_id != user_id:
        raise RoleError('人员资料组不存在', 404)
    return group

def serialize(group, include_data=False):
    result = {'id': group.id, 'name': group.name, 'source': group.source, 'revision': group.revision,
              'updatedAt': group.updated_at, 'files': group.data.get('files', {}), 'counts': group.data.get('counts', {})}
    if include_data:
        result['data'] = deepcopy(group.data)
    return result

def list_groups(user_id):
    init()
    with get_session_factory()() as session:
        return {'items': [serialize(g) for g in session.scalars(select(RoleGroup).where(RoleGroup.user_id==user_id).order_by(RoleGroup.updated_at.desc()))]}

def get_group(group_id, user_id):
    init()
    with get_session_factory()() as session:
        group = owned(session, group_id, user_id)
        result = serialize(group, True)
        result['history'] = [{'revision': v.revision, 'action': v.action, 'actor': v.actor_name, 'at': v.created_at}
            for v in session.scalars(select(RoleVersion).where(RoleVersion.group_id==group.id).order_by(RoleVersion.revision.desc()).limit(100))]
        return result

def create_group(user, name, source):
    init()
    if not text(name) or not text(source):
        raise RoleError('请填写资料组名称和公司或数据来源')
    with get_session_factory()() as session, session.begin():
        group = RoleGroup(id=uuid.uuid4().hex, user_id=user.id, name=text(name), source=text(source), revision=1,
            data={'roster': [], 'departments': {}, 'assignments': {}, 'aliases': {}, 'files': {}, 'counts': {}}, updated_at=now())
        session.add(group); session.flush()
        version(session, group, group.data, 'create', user, 1)
        return serialize(group)

def version(session, group, data, action, user, revision):
    session.add(RoleVersion(id=uuid.uuid4().hex, group_id=group.id, revision=revision, data=deepcopy(data),
        action=action, actor_id=user.id, actor_name=user.name, created_at=now()))

def book(payload):
    try:
        return openpyxl.load_workbook(io.BytesIO(payload), data_only=False)
    except Exception:
        raise RoleError('文件不是有效 XLSX，请另存为 XLSX 后重试') from None

def sheet_info(payload, sheet=None, header_row=1):
    wb = book(payload)
    try:
        if sheet and sheet not in wb.sheetnames:
            raise RoleError('工作表不存在')
        sheets = []
        for ws in wb.worksheets if not sheet else [wb[sheet]]:
            if header_row > ws.max_row:
                raise RoleError('表头行超出工作表范围')
            # Dimension metadata in WPS can be incorrect: normal mode reads actual cells.
            headers = [text(c.value) for c in ws[header_row]]
            if len(headers) > 512 or ws.max_row > 200_000:
                raise RoleError('人员资料超过允许行列范围，请拆分后上传')
            nonempty = [h for h in headers if h]
            if len(nonempty) != len(set(nonempty)):
                raise RoleError(f'{ws.title}存在重复表头，请调整表头行或源文件')
            sheets.append({'name': ws.title, 'headers': nonempty, 'rows': max(0, ws.max_row-header_row), 'hidden': ws.sheet_state!='visible'})
        return {'sheets': sheets, 'headerRow': header_row}
    finally:
        wb.close()

def upload(user_id, kind, filename, payload):
    init()
    metadata = sheet_info(payload)
    if not any(s['headers'] for s in metadata['sheets']):
        # Later header rows can be selected even if row 1 is a title.
        raise RoleError('首行无内容，请整理表头后上传')
    with get_session_factory()() as session, session.begin():
        cutoff = (datetime.now(timezone.utc)-timedelta(days=1)).isoformat(timespec='seconds').replace('+00:00', 'Z')
        session.query(RoleUpload).filter(RoleUpload.user_id==user_id, RoleUpload.created_at<cutoff).delete()
        row = RoleUpload(id=uuid.uuid4().hex, user_id=user_id, kind=kind, name=Path(filename.replace('\\','/')).name[:200],
            digest=hashlib.sha256(payload).hexdigest(), data=payload, created_at=now())
        session.add(row)
        return {'id': row.id, 'name': row.name, 'kind': kind, 'sha256': row.digest, **metadata}

def upload_info(upload_id, user_id, sheet=None, header_row=1):
    init()
    with get_session_factory()() as session:
        row = session.get(RoleUpload, upload_id)
        if row is None or row.user_id != user_id or row.data is None:
            raise RoleError('上传预览已过期或已保存，请重新上传', 404)
        return {'id': row.id, 'name': row.name, 'kind': row.kind, **sheet_info(row.data, sheet, header_row)}

def parse(payload, sheet, header_row, mapping, kind):
    wb = book(payload)
    try:
        if sheet not in wb.sheetnames:
            raise RoleError('请选择有效的工作表')
        ws = wb[sheet]
        if header_row > ws.max_row:
            raise RoleError('表头行超出工作表范围')
        headers = [text(c.value) for c in ws[header_row]]
        selected = [v for k, v in mapping.items() if v]
        if len(selected) != len(set(selected)):
            raise RoleError('每个来源列只能映射一次')
        for name in selected:
            if headers.count(name) != 1:
                raise RoleError(f'来源字段不存在或不唯一：{name}')
        required = ['name', 'id'] if kind=='roster' else ['dept', 'code']
        levels = [f'level{i}' for i in range(1, 7) if mapping.get(f'level{i}')]
        if kind=='roster' and not levels:
            required.append('dept')
        if any(not mapping.get(k) for k in required):
            raise RoleError('请映射姓名、工号和部门，或部门名称和代码')
        columns = {k: headers.index(v)+1 for k, v in mapping.items() if v}
        if any(m.max_row > header_row and any(m.min_col<=col<=m.max_col for col in columns.values()) for m in ws.merged_cells.ranges):
            raise RoleError('匹配字段存在合并单元格，请整理后重新上传')
        people, codes = {}, {}
        def value(cells, key):
            col = columns.get(key)
            if col is None:
                return ''
            cell = cells[col-1]
            if cell.data_type=='f':
                raise RoleError(f'第{cell.row}行匹配字段含公式，请提供已确认的值')
            return text(cell.value)
        for cells in ws.iter_rows(min_row=header_row+1):
            if kind=='roster':
                name = value(cells, 'name')
                if not name:
                    continue
                hierarchy = [value(cells,k) for k in levels]
                department = next((v for v in reversed(hierarchy) if v), '') if levels else value(cells, 'dept')
                person = {'name': name, 'id': value(cells,'id'), 'dept': department, 'row': cells[0].row, 'sheet': sheet}
                person['key'] = identity(person)
                people.setdefault(person['key'], person)
                code = value(cells, 'code')
                if department and code:
                    codes.setdefault(department,set()).add(code)
            else:
                department, code = value(cells,'dept'), value(cells,'code')
                if department and code:
                    codes.setdefault(department,set()).add(code)
        if kind=='roster' and not people:
            raise RoleError('所选工作表没有可识别的人员')
        if kind=='departments' and not codes:
            raise RoleError('所选工作表没有可识别的部门代码')
        return list(people.values()), {k: sorted(v) for k,v in codes.items()}
    finally:
        wb.close()

def statistics(data):
    persons = data.get('roster', [])
    names = {}
    for p in persons:
        names[p['name']] = names.get(p['name'], 0)+1
    return {'people': len(persons), 'duplicateNames': sum(v>1 for v in names.values()),
        'missingIds': sum(not p['id'] for p in persons), 'missingDepartments': sum(not p['dept'] for p in persons),
        'departmentConflicts': sum(len(v)>1 for v in data.get('departments',{}).values())}

def receipt(session, user_id, key, request):
    r = session.scalar(select(RoleReceipt).where(RoleReceipt.user_id==user_id, RoleReceipt.request_key==key))
    if r:
        if r.digest != digest(request):
            raise RoleError('请求标识已用于其他操作',409)
        return deepcopy(r.result)
    return None

def persist(session, group, expected, data, action, user, key, request):
    if group.revision != expected:
        raise RoleError('资料组已更新，请回读最新版本；当前草稿已保留',409)
    data['counts'] = statistics(data)
    revision = expected+1
    changed = session.execute(update(RoleGroup).where(RoleGroup.id==group.id, RoleGroup.revision==expected)
        .values(revision=revision, data=deepcopy(data), updated_at=now()))
    if changed.rowcount != 1:
        raise RoleError('资料组被并发更新，请重新核对',409)
    version(session, group, data, action, user, revision)
    session.refresh(group)
    result = serialize(group, True)
    session.add(RoleReceipt(id=uuid.uuid4().hex, user_id=user.id, request_key=key, digest=digest(request), result=deepcopy(result)))
    return result

def commit_upload(group_id, upload_id, expected, sheet, header_row, mapping, key, user):
    init()
    request = {'groupId':group_id,'uploadId':upload_id,'revision':expected,'sheet':sheet,'headerRow':header_row,'mapping':mapping,'action':'upload'}
    try:
        with get_session_factory()() as session, session.begin():
            group = owned(session,group_id,user.id)
            done = receipt(session,user.id,key,request)
            if done:
                return done
            row = session.get(RoleUpload,upload_id)
            if row is None or row.user_id!=user.id or row.data is None:
                raise RoleError('上传预览已过期或已保存',404)
            persons,codes = parse(row.data,sheet,header_row,mapping,row.kind)
            data = deepcopy(group.data)
            file = {'name':row.name,'sha256':row.digest,'sheet':sheet,'headerRow':header_row,'mapping':mapping,'at':now(),'actor':user.name}
            data['files'][row.kind]=file
            data[row.kind+'File']=file
            if row.kind=='roster':
                data['roster']=persons
                # Separate roster-embedded codes from external code table, so removing
                # an embedded mapping cannot silently reuse old roster codes.
                data['rosterCodes']=codes
            else:
                data['departmentCodes']=codes
            merged = deepcopy(data.get('departmentCodes',{}))
            for dept,values in data.get('rosterCodes',{}).items():
                merged[dept]=sorted(set(merged.get(dept,[]))|set(values))
            data['departments']=merged
            if data.get('rosterCodes'):
                data['departmentsFile']=data.get('departmentsFile') or file
            elif not data.get('departmentCodes'):
                data.pop('departmentsFile',None)
            result = persist(session,group,expected,data,'upload_'+row.kind,user,key,request)
            row.data=None  # Retain receipt/hash, discard unrelated personal columns.
            return result
    except IntegrityError:
        raise RoleError('资料组或请求已被并发修改，请回读保存状态',409) from None

def find_staff(group_id,user_id,q='',revision=None,page=1,page_size=20):
    group=get_group(group_id,user_id)
    data=group['data']
    if revision is not None and revision != group['revision']:
        with get_session_factory()() as session:
            version_row=session.scalar(select(RoleVersion).where(RoleVersion.group_id==group_id,RoleVersion.revision==revision))
            if version_row is None:
                raise RoleError('资料版本不存在',404)
            data=version_row.data
    candidates=[p for p in data.get('roster',[]) if not q or q in p['name'] or q in text(p['id']) or q in p['dept']]
    return {'items':candidates[(page-1)*page_size:page*page_size], 'total':len(candidates), 'revision':revision or group['revision']}

def save_rule(group_id,expected,stage,original,target_key,active,key,user):
    original=text(original)
    if not original:
        raise RoleError('原姓名不能为空，空角色不分配默认人员')
    request={'groupId':group_id,'revision':expected,'stage':stage,'original':original,'target':target_key,'active':active,'action':'rule'}
    try:
        with get_session_factory()() as session,session.begin():
            group=owned(session,group_id,user.id)
            done=receipt(session,user.id,key,request)
            if done:
                return done
            if group.revision != expected:
                raise RoleError('资料组已更新，请回读最新版本；当前草稿已保留',409)
            data=deepcopy(group.data)
            rules=data[stage]
            if active:
                target=next((p for p in data['roster'] if p['key']==target_key),None)
                if not target or not target['id']:
                    raise RoleError('请选择当前花名册中工号明确的人员')
                rules[original]={k:target[k] for k in ('name','id','dept','key')}
                rules[original].update(active=True,actor=user.name,at=now())
            else:
                if original not in rules:
                    raise RoleError('人员规则不存在',404)
                rules[original]={**rules[original],'active':False,'actor':user.name,'at':now()}
            return persist(session,group,expected,data,'rule_'+stage,user,key,request)
    except IntegrityError:
        raise RoleError('资料组或请求被并发修改，请回读保存状态',409) from None

def task_headers(task):
    if task.get('role_source'):
        return task['role_source']['headers']
    from . import core
    return core.template_info(task['kind'])['headers']

def invalidate_review(task, manual=False):
    for key in ('role_prepared','role_source','role_state','role_analysis','role_receipts','role_export','role_sources'):
        task.pop(key,None)
    if manual:
        task.pop('manual_review_complete',None)

def prepare_task(task,user):
    from . import core,unit_service
    if not task.get('role_prepared'):
        if task.get('last_export') and task.get('role_source'):
            return task_result(task)  # Retain existing completed results.
        if not task.get('manual_review_complete') or any(not item.get('confirmed') for item in task.get('building_reviews',[])):
            raise RoleError('请先完成数据清洗人工审核，再完善角色人信息',409)
        if unit_service.enabled(task) and not task.get('unit_analysis'):
            raise RoleError('请等待单元自动处理完成，再完善角色人信息',409)
        core.build_output(task,prepare_roles=True)
    if not task.get('role_analysis'):
        group=current_group(user)
        analyze_task(task,user,group['id'],group['revision'])
    return task_result(task)

def check_task(task):
    if not task.get('role_source') or not (task.get('role_prepared') or task.get('last_export')):
        raise RoleError('请先完成数据清洗人工审核，再完善角色人信息',409)

def analyze_task(task,user,group_id=None,expected=None):
    check_task(task)
    previous=task.get('role_state',{})
    if group_id:
        group=get_group(group_id,user.id)
        if expected is not None and group['revision'] != expected:
            raise RoleError('人员资料版本已更新，请重新选择',409)
        state={'groupId':group['id'],'groupName':group['name'],'source':group['source'],'revision':group['revision'],
            'data':deepcopy(group['data']), 'analysisVersion':previous.get('analysisVersion',0)+1, 'assignments':{},'confirmations':{}}
        if previous.get('groupId')==group['id'] and previous.get('revision')==group['revision']:
            state['assignments']=deepcopy(previous.get('assignments',{})); state['confirmations']=deepcopy(previous.get('confirmations',{}))
    else:
        state=deepcopy(previous)
        state['analysisVersion']=previous.get('analysisVersion',0)+1
    result=analyze_input(task,state)
    task['role_state']=state; task['role_analysis']=result
    task.pop('role_export',None)
    return result

def task_result(task,q='',pending=True,page=1,page_size=20,roles=None):
    check_task(task)
    role_filter=set(roles or [])
    if role_filter-set(ROLES):
        raise RoleError('存在不支持的角色类型')
    result=task.get('role_analysis')
    if result is None:
        result=analyze_input(task,task.get('role_state'))
    groups=[g for g in result['groups'] if (not q or q in g['name'])
            and (not pending or g.get('needsAction', bool(g['issues'])))
            and (not role_filter or role_filter.intersection(g['roles']))]
    return {**{k:v for k,v in result.items() if k not in ('records','groups')},
        'groups': [{**g,'records':g['records'][:5]} for g in groups[(page-1)*page_size:page*page_size]],
        'total':len(groups),'page':page,'pageSize':page_size,'export':task.get('role_export')}

def replace_task(task,user,group_key,target_key,analysis_version,group_revision,persist_rule,key,confirm=False):
    return replace_many(task,user,[group_key],target_key,analysis_version,group_revision,persist_rule,key,
                        confirm=confirm,allow_resolved=True)

def save_assignments(group_id,expected,group_keys,target_key,key,user):
    request={'groupId':group_id,'revision':expected,'groupKeys':group_keys,'target':target_key,'action':'batch_assignments'}
    try:
        with get_session_factory()() as session,session.begin():
            group=owned(session,group_id,user.id)
            done=receipt(session,user.id,key,request)
            if done:
                return done
            if group.revision != expected:
                raise RoleError('资料组已更新，请回读最新版本；当前草稿已保留',409)
            data=deepcopy(group.data)
            target=next((p for p in data['roster'] if p['key']==target_key),None)
            if not target or not target['id']:
                raise RoleError('请选择当前花名册中工号明确的人员')
            assignment={k:target[k] for k in ('name','id','dept','key')}
            assignment.update(active=True,actor=user.name,at=now())
            for group_key in group_keys:
                data['assignments'][group_key]=deepcopy(assignment)
            return persist(session,group,expected,data,'batch_assignments',user,key,request)
    except IntegrityError:
        raise RoleError('资料组或请求被并发修改，请回读保存状态',409) from None

def replace_many(task,user,group_keys,target_key,analysis_version,group_revision,persist_rule,key,
                 *,confirm=True,allow_resolved=False):
    check_task(task)
    group_keys=sorted(set(group_keys))
    if not group_keys or len(group_keys)>200 or any(not text(k) for k in group_keys):
        raise RoleError('请选择1至200个需要处理的人员分组')
    request={'groupKeys':group_keys,'targetKey':target_key,'analysisVersion':analysis_version,'revision':group_revision,'persist':persist_rule,'confirm':confirm,'allowResolved':allow_resolved}
    done=task.get('role_receipts',{}).get(key)
    if done:
        if done['digest'] != digest(request):
            raise RoleError('请求标识已用于其他修改',409)
        return deepcopy(done['result'])
    state=deepcopy(task.get('role_state',{}))
    if state.get('analysisVersion')!=analysis_version or state.get('revision')!=group_revision:
        raise RoleError('角色分析已更新，请回读当前结果；草稿已保留',409)
    result=task.get('role_analysis')
    by_key={g['key']:g for g in (result or {}).get('groups',[])}
    if any(k not in by_key for k in group_keys):
        raise RoleError('角色姓名分组不存在',404)
    groups=[by_key[k] for k in group_keys]
    if not allow_resolved and any(not g.get('needsAction', bool(g['issues'])) for g in groups):
        raise RoleError('所选人员已自动匹配，请刷新后仅选择需要处理的人员',409)
    if not state.get('groupId'):
        raise RoleError('请先选择花名册')
    if not persist_rule and not allow_resolved:
        current=get_group(state['groupId'],user.id)
        if current['revision'] != group_revision:
            raise RoleError('资料组已更新，请重新匹配最新花名册；当前选择已保留',409)
    target=next((p for p in state['data']['roster'] if p['key']==target_key),None)
    if not target or not target['id']:
        raise RoleError('请选择已确认工号的花名册身份')
    if not allow_resolved and not target['dept']:
        raise RoleError('请选择工号和部门完整的花名册人员')
    assignment={k:target[k] for k in ('name','id','dept','key')}
    assignment.update(active=True,actor=user.name,at=now())
    for group_key in group_keys:
        if confirm:
            state.setdefault('confirmations',{})[group_key]={'actor':user.name,'at':now()}
        state.setdefault('assignments',{})[group_key]=deepcopy(assignment)
    state['analysisVersion']+=1
    analyzed=analyze_input(task,state)  # Validate before durable mutation.
    if persist_rule:
        saved=save_assignments(state['groupId'],group_revision,group_keys,target_key,
            f"task:{task['id']}:{key}",user)
        state['data']=deepcopy(saved['data']); state['revision']=saved['revision']
        # Retain task-local choices while upgrading this task's fixed snapshot.
        analyzed=analyze_input(task,state)
    task['role_state']=state; task['role_analysis']=analyzed
    task.pop('role_export',None)
    houses={r['houseId'] or f"row:{r['row']}" for r in result['records'] if r['groupKey'] in group_keys}
    response={**task_result(task),'affectedHouses':len(houses),'affectedPositions':sum(g['positions'] for g in groups),'affectedNames':len(groups)}
    task.setdefault('role_receipts',{})[key]={'digest':digest(request),'result':deepcopy(response)}
    return response

def group_records(task,group_key,page=1,page_size=20):
    result=task.get('role_analysis') or analyze_input(task,task.get('role_state'))
    group=next((g for g in result['groups'] if g['key']==group_key),None)
    if group is None:
        raise RoleError('姓名分组不存在',404)
    return {'items':group['records'][(page-1)*page_size:page*page_size],'total':group['positions']}

def write_check(path,task,analysis,exported_rows):
    wb=openpyxl.Workbook(); ws=wb.active; ws.title='角色信息核对'
    ws.append(['任务','房源编号','来源工作表','原行号','角色','原姓名','分配姓名','最终姓名','工号','部门','部门代码','状态','匹配依据','异常原因','规则版本','资料版本','是否导出','确认人','确认时间','工号说明'])
    for r in analysis['records']:
        f=r['final']
        ws.append([task['id'],r['houseId'],r['sheet'],r['row'],r['role'],r['original']['name'],r['assigned'],f['name'],f['id'],f['dept'],f['code'],r['status'],r['method'],'；'.join(r['issues']),r['ruleVersion'],r['revision'],'是' if r['row'] in exported_rows else '否',r['actor'],r['confirmedAt'],'；'.join(r['notices'])])
        for col in (2,6,7,8,10,11,13,14,15,18,19,20):
            cell=ws.cell(ws.max_row,col)
            if isinstance(cell.value,str):
                cell.data_type='s'; cell.number_format='@'
        for cell in ws[ws.max_row]:
            if isinstance(cell.value,str):
                cell.data_type='s'
        ws.cell(ws.max_row,9).number_format='0' if isinstance(f['id'],int) else '@'
    ws.freeze_panes='A2'; ws.auto_filter.ref=ws.dimensions
    for col in ws.columns:
        ws.column_dimensions[col[0].column_letter].width=min(50,max(14,max(len(str(c.value or '')) for c in col)+2))
    wb.save(path)

def export_roles(task, analysis_version, clean_only, request_key):
    """Enrich a copy of a completed result and retain its independent report."""
    from . import core
    from .db import save_report
    from .storage import get_storage
    import shutil
    check_task(task)
    request={'analysisVersion':analysis_version,'cleanOnly':clean_only}
    done=task.setdefault('role_receipts',{}).get('export:'+request_key)
    if done:
        if done['digest']!=digest(request):
            raise RoleError('请求标识已用于其他导出',409)
        return deepcopy(done['result'])
    state=task.get('role_state',{})
    if state.get('analysisVersion')!=analysis_version:
        raise RoleError('角色分析已更新，请回读后重新导出',409)
    analysis=analyze_input(task,state)
    baseline=task.get('last_export') or task.get('role_prepared')
    storage=get_storage()
    if task.get('role_prepared') and not task.get('last_export'):
        if analysis['missingRoster'] and any(r['original']['name'] for r in analysis['records']):
            raise RoleError('请先上传花名册，按角色人匹配人员资料',409)
        if analysis['counts']['unassignedNames']:
            raise RoleError('请先为花名册中未找到或身份待确认的人员分配在册人员',409)
        payload=io.BytesIO(baseline['book'])
    elif baseline.get('ossObjectKey'):
        if storage is None:
            raise RoleError('文件存储暂不可用',503)
        payload=io.BytesIO(b''.join(storage.iter_object(baseline['ossObjectKey'])))
    else:
        original=(core.ROOT/str(baseline.get('file') or '')).resolve()
        if not baseline.get('file') or not core.is_managed_path(original) or not original.is_file():
            raise RoleError('原清洗结果文件不存在，请重新完成数据清洗',404)
        payload=original
    wb=openpyxl.load_workbook(payload); ws=wb['房源']
    headers=[c.value for c in ws[1]]
    source=task['role_source']
    if headers!=source['headers'] or ws.max_row-1!=len(source['rows']):
        wb.close()
        raise RoleError('清洗结果结构发生变化，请重新完成数据清洗',409)
    column={h:i for i,h in enumerate(headers,1)}
    by_row={}
    for r in analysis['records']:
        by_row.setdefault(r['row'],[]).append(r)
    kept=set(); exceptions=[]; audit=[]; delete=[]
    # Recompute only role reasons emitted by this feature. Other source
    # warnings, including arbitrary role-related notes, stay untouched.
    managed_issues=('缺少花名册，角色信息不完整','替换目标失效或身份冲突','同名身份无法唯一确定',
        '姓名未在花名册找到','源资料与花名册冲突，需确认采用花名册','工号缺失','部门缺失','部门代码缺失或不唯一')
    managed_reasons={f"{r['role']}人：{issue}" for r in analysis['records'] for issue in managed_issues}
    for ri,record in enumerate(source['rows'],2):
        role_issues=[]
        for r in by_row.get(record['_row'],[]):
            role_issues.extend(f"{r['role']}人：{issue}" for issue in r['issues'])
            for key,field in r['fields'].items():
                if not field:
                    continue
                value=r['final'][key]; cell=ws.cell(ri,column[field]); before=cell.value
                cell.value=value
                if isinstance(value,str):
                    cell.data_type='s'; cell.number_format='@'
                elif key=='id' and isinstance(value,int):
                    cell.number_format='0'
                if text(before)!=text(value):
                    audit.append({'原始行号':r['row'],'房源编号':r['houseId'],'字段名称':field,'原始值':before,
                        '最终值':value,'使用的规则':r['method'],'匹配依据':r['original']['name'],
                        '是否人工确认':r['human'],'确认人':r['actor'],'确认时间':r['confirmedAt'],
                        '操作时间':now(),'规则版本':r['ruleVersion'],'人员资料版本':r['revision']})
        reasons=list(dict.fromkeys([v for v in text(record.get('未匹配原因')).split('；') if v and v not in managed_reasons]+role_issues))
        ws.cell(ri,column['未匹配原因']).value='；'.join(reasons)
        if reasons:
            exceptions.append({'原始行号':record['_row'],'房源编号':record.get('房源编号',''),'异常':'；'.join(reasons)})
        if clean_only and reasons:
            delete.append(ri)
        else:
            kept.add(record['_row'])
    for ri in reversed(delete):
        ws.delete_rows(ri)
    token=uuid.uuid4().hex
    outdir=core.OUTPUTS/task['id']/'roles'/token;outdir.mkdir(parents=True,exist_ok=True)
    prefix='售房' if task['kind']=='sale' else '租房'
    outpath=outdir/f'{prefix}清洗结果-角色信息完善.xlsx'; checkpath=outdir/'角色信息核对.xlsx'
    wb.save(outpath);wb.close();write_check(checkpath,task,analysis,kept)
    report={**deepcopy(baseline['report']),'处理阶段':'角色人信息完善','原清洗结果':baseline.get('downloadUrl'),'接入流程':'人工审核后角色完善' if task.get('role_prepared') else '历史清洗结果角色完善',
        '本阶段输入记录数':len(source['rows']),'最终输出记录数':len(kept),'阻断异常数量':len(exceptions),
        '完成时间':now(),'审计记录数':len(audit),'审计记录':audit,'异常详情':exceptions,
        '角色信息统计':analysis['counts'],'角色核对文件':{'file':str(checkpath)},
        '角色信息规则':{'版本':analysis['ruleVersion'],'资料组':analysis['groupId'],'资料版本':analysis['revision'],
            '来源资料':analysis['files'],'规则快照':state.get('data',{}).get('assignments',{}),
            '最终替换':state.get('data',{}).get('aliases',{}),'本次替换':state.get('assignments',{})}}
    if task.get('role_prepared') and not task.get('last_export'):
        report['角色审计记录']=audit
        audit=deepcopy(baseline['report'].get('审计记录',[]))+audit
        report['审计记录']=audit; report['审计记录数']=len(audit)
    artifacts={}; output_url=None; object_key=None; output_file=str(outpath)
    if storage is not None:
        for path in (outpath,checkpath):
            artifacts[path.name]=storage.upload_file(path,f'{core.task_object_prefix(task)}/roles/{token}/{path.name}')
        output=artifacts[outpath.name];output_url=str(output['url']);object_key=str(output['objectKey']);output_file=None
        report['OSS文件']=artifacts
        report['角色核对文件']={'objectKey':artifacts[checkpath.name]['objectKey'],'name':checkpath.name}
    else:
        (outdir/'角色完善报告.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),'utf-8')
    report_id=save_report(int(task['user_id']),task['id'][:24]+'-roles-'+token[:24],task['kind'],report,output_file,len(audit),
        None,None,output_url,object_key)
    result={'file':output_file,'downloadUrl':f'/api/reports/{report_id}/download',
        'roleDownloadUrl':f'/api/reports/{report_id}/roles/download','ossUrl':output_url,'ossObjectKey':object_key,
        'artifacts':artifacts,'report':report,'audit':len(audit),'exceptions':exceptions}
    task['role_export']=result;task['role_analysis']=analysis
    task['role_receipts']['export:'+request_key]={'digest':digest(request),'result':deepcopy(result)}
    if storage is not None:
        shutil.rmtree(outdir)
    return result

def current_group(user):
    """Use the account's last saved roster for subsequent tasks and visits."""
    groups=list_groups(user.id)['items']
    if groups:
        uploaded=[g for g in groups if g.get('files',{}).get('roster')]
        selected=max(uploaded,key=lambda g:datetime.fromisoformat(g['files']['roster']['at'].replace('Z','+00:00'))) if uploaded else groups[0]
        return get_group(selected['id'],user.id)
    group=create_group(user,'人员花名册','当前账号')
    return get_group(group['id'],user.id)
