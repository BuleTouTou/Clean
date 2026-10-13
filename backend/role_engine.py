"""Pure role resolution: original assignment and final replacement run once each."""
from collections import defaultdict
from copy import deepcopy
import hashlib
import json

ROLES = ('录入', '维护', '完备', '价差', '图片', '视频', '全景', '钥匙')
RULE_VERSION = 'role-1.0'

def text(value):
    if value is None:
        return ''
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()

def numeric_id(value):
    value = text(value)
    if value.isascii() and value.isdigit() and len(value) <= 15 and not (len(value) > 1 and value[0] == '0'):
        return int(value)
    return value or None

def identity(person):
    return hashlib.sha256(json.dumps([person['name'], text(person['id']), person['dept']], ensure_ascii=False).encode()).hexdigest()[:24]

def field_groups(headers):
    fields = set(headers)
    result = {}
    for role in ROLES:
        candidates = {
            'name': [role+'人', role+'人姓名'],
            'id': [role+'人工号'],
            'dept': [role+'部门', role+'人部门'],
            'code': [role+'部门代码', role+'人部门代码'],
        }
        block = {}
        for key, names in candidates.items():
            matches = [name for name in names if name in fields]
            if len(matches) > 1:
                raise ValueError(f'{role}角色字段不唯一：{key}')
            block[key] = matches[0] if matches else None
        if block['name']:
            result[role] = block
    return result

def mapped_record(task, row, headers):
    record = {h: '' for h in headers}
    sources = defaultdict(list)
    for source, targets in task.get('mapping', {}).items():
        for target in targets if isinstance(targets, list) else [targets]:
            if target in record:
                sources[target].append(source)
    for target, names in sources.items():
        values = [row.get(n) for n in names if row.get(n) not in (None, '')]
        if values:
            record[target] = ' '.join(text(v) for v in values)
    return record

def analyze(task, headers, state=None):
    state = state or {}
    data = state.get('data', {})
    staff = defaultdict(list)
    for p in data.get('roster', []):
        staff[p['name']].append(p)
    codes = data.get('departments', {})
    rules = {**data.get('assignments', {}), **state.get('assignments', {})}
    aliases = data.get('aliases', {})
    confirmations = state.get('confirmations', {})
    blocks = field_groups(headers)
    originals = []
    source_ids = defaultdict(set)
    for row in task.get('rows', []):
        record = mapped_record(task, row, headers)
        for role, block in blocks.items():
            original = {k: text(record.get(v)) if v else '' for k, v in block.items()}
            if original['name'] and original['id']:
                source_ids[original['name']].add(original['id'])
            originals.append((row, record, role, block, original))
    records = []
    summaries = {}
    for row, mapped, role, block, original in originals:
        name = original['name']
        # Known distinct source IDs get separate identity-scoped choices.
        scoped = len(source_ids[name]) > 1
        group_key = json.dumps([name, original['id'] if scoped else ''], ensure_ascii=False, separators=(',', ':'))
        assignment = rules.get(group_key) or (None if scoped else rules.get(name))
        final = {k: (v or None) for k, v in original.items()}
        issues = []
        notices = []
        status = '无需修改'
        method = '源资料完整'
        assigned = name
        selected_id = original['id']
        selected_dept = ''
        human = False
        if not name:
            final = dict.fromkeys(('name', 'id', 'dept', 'code'))
            status, method = '空角色', '空姓名整组保持空白'
        else:
            if assignment and assignment.get('active', True):
                assigned = assignment['name']
                selected_id = text(assignment['id'])
                selected_dept = assignment.get('dept', '')
                human = True
            alias = aliases.get(assigned)
            if alias and alias.get('active', True):
                final_name = alias['name']
                selected_id, selected_dept = text(alias['id']), alias.get('dept', '')
                human = True
            else:
                final_name = assigned
            final['name'] = final_name
            candidates = staff.get(final_name, [])
            candidates = list({identity(p): p for p in candidates}.values())
            if selected_id:
                candidates = [p for p in candidates if text(p['id']) == selected_id]
            if selected_dept:
                candidates = [p for p in candidates if p['dept'] == selected_dept]
            replacement = bool(assignment and assignment.get('active', True)) or bool(alias and alias.get('active', True))
            if not data.get('rosterFile'):
                if not all(original.values()):
                    issues.append('缺少花名册，角色信息不完整')
                method = '未上传花名册，保留源资料'
            elif len(candidates) != 1:
                final.update(id=None, dept=None, code=None)
                issues.append('替换目标失效或身份冲突' if replacement else '同名身份无法唯一确定' if staff.get(final_name) else '姓名未在花名册找到')
                method = '保留姓名，待人工核对'
            else:
                p = candidates[0]
                department_codes = set(codes.get(p['dept'], []))
                resolved = {'name': final_name, 'id': numeric_id(p['id']), 'dept': p['dept'] or None,
                            'code': next(iter(department_codes)) if len(department_codes) == 1 else None}
                conflict = any(original[k] and resolved[k] is not None and original[k] != text(resolved[k]) for k in ('id', 'dept', 'code'))
                if conflict and not replacement and group_key not in confirmations:
                    issues.append('源资料与花名册冲突，需确认采用花名册')
                    method = '保留源资料，等待冲突核对'
                else:
                    final = resolved
                    human = human or group_key in confirmations
                    status = '人工替换' if replacement else '自动补全' if any(text(final[k]) != original[k] for k in final) else '无需修改'
                    method = '人员分配后最终替换' if alias else '人员分配' if replacement else '人工确认采用花名册' if human else '花名册唯一身份'
                    for k, reason in [('id', '工号缺失'), ('dept', '部门缺失'), ('code', '部门代码缺失或不唯一')]:
                        if final[k] is None:
                            issues.append(reason)
                    if isinstance(final['id'], str):
                        notices.append('工号保留文本：前导零、非数字或超过15位')
            if issues:
                status = '待核对'
        entry = {'row': row['_row'], 'sheet': task.get('sheet', ''), 'houseId': text(mapped.get('房源编号')),
                 'estate': text(mapped.get('小区')), 'role': role, 'fields': block, 'original': original,
                 'assigned': assigned or None, 'final': final, 'status': status, 'method': method,
                 'issues': issues, 'notices': notices, 'groupKey': group_key,
                 'human': human, 'actor': (assignment or {}).get('actor') or confirmations.get(group_key, {}).get('actor'),
                 'confirmedAt': (assignment or {}).get('at') or confirmations.get(group_key, {}).get('at'),
                 'revision': state.get('revision'), 'ruleVersion': RULE_VERSION}
        records.append(entry)
        if name:
            group = summaries.setdefault(group_key, {'key': group_key, 'name': name, 'sourceId': original['id'] if scoped else '',
                'identityConflict': scoped, 'roles': set(), 'estates': set(), 'houses': set(), 'positions': 0,
                'issues': set(), 'records': [], 'target': None, 'statuses': set()})
            group['roles'].add(role); group['estates'].add(entry['estate'])
            group['houses'].add(entry['houseId'] or f"row:{entry['row']}")
            group['positions'] += 1; group['issues'].update(issues); group['statuses'].add(status)
            group['records'].append({k: entry[k] for k in ('row', 'sheet', 'houseId', 'estate', 'role', 'original', 'final', 'status', 'issues', 'method')})
            if replacement:
                group['target'] = final_name
    groups = []
    for group in summaries.values():
        group['houseCount'] = len(group.pop('houses')); group['estateCount'] = len(group.pop('estates'))
        for key in ('roles', 'issues', 'statuses'):
            group[key] = sorted(group[key])
        groups.append(group)
    groups.sort(key=lambda g: (not bool(g['issues']), g['name'], g['sourceId']))
    assignment_issues={'姓名未在花名册找到','同名身份无法唯一确定','替换目标失效或身份冲突','源资料与花名册冲突，需确认采用花名册'}
    for group in groups:
        group['needsAssignment']=bool(assignment_issues.intersection(group['issues']))
    counts = {'unassignedNames':sum(g['needsAssignment'] for g in groups), 'complete': sum(r['status'] in ('无需修改', '自动补全', '人工替换') for r in records),
        'completed': sum(r['status'] in ('自动补全', '人工替换') for r in records),
        'pending': sum(bool(r['issues']) for r in records), 'blank': sum(r['status']=='空角色' for r in records),
        'replaced': sum(text(r['final']['name']) != r['original']['name'] for r in records if r['original']['name']),
        'replacedNames': len({r['original']['name'] for r in records if r['original']['name'] and text(r['final']['name']) != r['original']['name']}),
        'affectedHouses': len({r['houseId'] or f"row:{r['row']}" for r in records if any(text(r['final'][k]) != r['original'][k] for k in r['final'])})}
    return {'records': records, 'groups': groups, 'counts': counts, 'ruleVersion': RULE_VERSION,
            'groupId': state.get('groupId'), 'groupName': state.get('groupName'), 'revision': state.get('revision'),
            'analysisVersion': state.get('analysisVersion', 0), 'files': deepcopy(data.get('files', {})),
            'missingRoster': not bool(data.get('rosterFile')), 'missingDepartments': not bool(data.get('departments'))}
