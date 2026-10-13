"""Pure role resolution: original assignment and final replacement run once each."""
from collections import defaultdict
from copy import deepcopy
import hashlib
import json

ROLES = ('录入', '维护', '完备', '价差', '图片', '视频', '全景', '钥匙')
RULE_VERSION = 'role-1.1'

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

def resolve_identity(original, scoped, staff, rules, aliases):
    name = original['name']
    group_key = json.dumps([name, original['id'] if scoped else ''], ensure_ascii=False, separators=(',', ':'))
    assignment = rules.get(group_key) or (None if scoped else rules.get(name))
    assignment = assignment if assignment and assignment.get('active', True) else None
    assigned = assignment['name'] if assignment else name
    alias = aliases.get(assigned)
    alias = alias if alias and alias.get('active', True) else None
    final_name = alias['name'] if alias else assigned
    candidates = list({identity(p): p for p in staff.get(final_name, [])}.values())
    explicit = alias or assignment
    if explicit:
        candidates = [p for p in candidates if text(p['id']) == text(explicit['id'])
                      and p['dept'] == explicit.get('dept', '')]
    elif len(candidates) > 1 or (scoped and original['id']):
        if original['id']:
            candidates = [p for p in candidates if text(p['id']) == original['id']]
        elif original['dept']:
            same_department = [p for p in candidates if p['dept'] == original['dept']]
            if same_department:
                candidates = same_department
    return {'groupKey': group_key, 'assignment': assignment, 'alias': alias,
            'assigned': assigned, 'finalName': final_name, 'candidates': candidates, 'departmentEvidence': None}

def prefer_batch_department(resolutions, roster_available):
    # Only independently resolved identities contribute evidence. Each person
    # counts once, regardless of their number of projects or role positions.
    anchors = {}
    if roster_available:
        for result in resolutions:
            if len(result['candidates']) == 1:
                person = result['candidates'][0]
                if text(person.get('id')) and person.get('dept'):
                    anchors[identity(person)] = person
    for result in resolutions:
        candidates = result['candidates']
        if len(candidates) < 2:
            continue
        support = defaultdict(set)
        for key, person in anchors.items():
            if person['name'] != result['finalName']:
                support[person['dept']].add(key)
        scores = [(len(support[p['dept']]), p) for p in candidates]
        highest = max(score for score, _ in scores)
        winners = [p for score, p in scores if score == highest]
        if highest and len(winners) == 1:
            result['candidates'] = winners
            result['departmentEvidence'] = {'department': winners[0]['dept'], 'people': highest}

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
    resolutions = [resolve_identity(original, len(source_ids[original['name']]) > 1, staff, rules, aliases)
                   for _, _, _, _, original in originals]
    prefer_batch_department(resolutions, bool(data.get('rosterFile')))
    records = []
    summaries = {}
    for (row, mapped, role, block, original), resolution in zip(originals, resolutions):
        name = original['name']
        # Known distinct source IDs get separate identity-scoped choices.
        scoped = len(source_ids[name]) > 1
        group_key = resolution['groupKey']
        assignment = resolution['assignment']
        final = {k: (v or None) for k, v in original.items()}
        issues = []
        notices = []
        status = '无需修改'
        method = '源资料完整'
        assigned = name
        human = False
        if not name:
            final = dict.fromkeys(('name', 'id', 'dept', 'code'))
            status, method = '空角色', '空姓名整组保持空白'
        else:
            if assignment and assignment.get('active', True):
                assigned = assignment['name']
                human = True
            alias = resolution['alias']
            if alias and alias.get('active', True):
                final_name = alias['name']
                human = True
            else:
                final_name = assigned
            final['name'] = final_name
            candidates = resolution['candidates']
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
                final = resolved
                human = human or group_key in confirmations
                status = '人工替换' if replacement else '自动补全' if any(text(final[k]) != original[k] for k in final) else '无需修改'
                method = '人员分配后最终替换' if alias else '人员分配' if replacement else '人工确认采用花名册' if human else '花名册唯一身份'
                if resolution['departmentEvidence'] and not human:
                    evidence = resolution['departmentEvidence']
                    method = f"本批次其他人员同部门优先（{evidence['department']}，{evidence['people']}位已确认人员）"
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
    assignment_issues={'姓名未在花名册找到','同名身份无法唯一确定','替换目标失效或身份冲突','工号缺失','部门缺失'}
    for group in groups:
        group['needsAssignment']=bool(assignment_issues.intersection(group['issues']))
        group['needsAction']=group['needsAssignment'] or '缺少花名册，角色信息不完整' in group['issues']
    department_gaps = sorted({r['final']['dept'] for r in records if r['final']['dept'] and '部门代码缺失或不唯一' in r['issues']})
    counts = {'unassignedNames':sum(g['needsAssignment'] for g in groups), 'manualNames':sum(g['needsAction'] for g in groups),
        'codeGaps':sum('部门代码缺失或不唯一' in r['issues'] for r in records), 'complete': sum(r['status'] in ('无需修改', '自动补全', '人工替换') for r in records),
        'completed': sum(r['status'] in ('自动补全', '人工替换') for r in records),
        'pending': sum(bool(r['issues']) for r in records), 'blank': sum(r['status']=='空角色' for r in records),
        'replaced': sum(text(r['final']['name']) != r['original']['name'] for r in records if r['original']['name']),
        'replacedNames': len({r['original']['name'] for r in records if r['original']['name'] and text(r['final']['name']) != r['original']['name']}),
        'affectedHouses': len({r['houseId'] or f"row:{r['row']}" for r in records if any(text(r['final'][k]) != r['original'][k] for k in r['final'])})}
    return {'records': records, 'groups': groups, 'counts': counts, 'ruleVersion': RULE_VERSION,
            'groupId': state.get('groupId'), 'groupName': state.get('groupName'), 'revision': state.get('revision'),
            'analysisVersion': state.get('analysisVersion', 0), 'files': deepcopy(data.get('files', {})),
            'missingRoster': not bool(data.get('rosterFile')), 'missingDepartments': not bool(data.get('departments')),
            'departmentGaps': department_gaps}
