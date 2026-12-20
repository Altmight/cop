"""Decision policy. Human approvals never enter the reusable answer path."""
import os
import re
from pathlib import Path
from brief import short, summarize
from store import Refused, digest, encode

APPROVAL = re.compile(r'审批|批准|授权|权限|允许|确认删除|付费|密钥|凭据|密码|令牌|'
                      r'approve|approval|permit|permission|allow|password|secret|credential|sudo|token', re.I)
DANGER = re.compile(r'失败|未运行|未执行|未结束|越界|阻塞|风险|BLOCKED|PARTIAL|FAILED|NOT_RUN|CANCELLED', re.I)


def normalize(a):
    spec = dict(task=a['task'], goal=a['goal'], rev=a.get('rev',1), attempt=a.get('attempt',1),
                mode=a.get('mode','investigate'), authority=a.get('authority','仅查询'))
    if (not re.fullmatch(r'[\w.-]{1,70}',spec['task']) or not spec['goal'].strip()
            or not spec['authority'].strip() or len(spec['goal']) > 12000 or len(spec['authority']) > 1200
            or type(spec['rev']) is not int or not 1 <= spec['rev'] <= 10**8
            or type(spec['attempt']) is not int or not 1 <= spec['attempt'] <= 3):
        raise Refused('请检查任务、边界、版本与尝试次数')
    if spec['mode'] not in ('investigate','develop') or a.get('strict_readonly',False) is not False:
        raise Refused('未验证强制只读隔离，未派发。请本地自查或报告阻塞')
    if spec['goal'].lstrip().startswith('/goal'):
        raise Refused('COP 直派暂未接入 /goal，未改为普通任务')
    if spec['mode'] == 'develop' and (a.get('duo') is not True or spec['authority'] == '仅查询'):
        raise Refused('开发仅限明确的 AGY＋DSH 模式，必须给出已授权写入范围')
    root = Path(a['cwd'])
    if not root.is_absolute() or not root.is_dir():
        raise Refused('需要已存在的绝对项目根目录')
    spec['cwd'] = os.path.normcase(str(root.resolve()))
    return spec


def prompt(s):
    query = s['mode'] == 'investigate'
    tag = 'AG-QUERY' if query else 'AG-DIRECT'
    limits = ('只查项目事实。禁止写入、安装、构建、产生副作用的测试和工具。' if query else
              '仅在已授权范围内修改和验证，不扩大范围。')
    return (f"/codex-handoff-reply\n[任务 {tag}-{s['task']}/{s['rev']}/{s['attempt']}]\n"
            f"工作区 {s['cwd']}\n边界 {s['authority']}\n{limits}禁止下派，禁止自行批准权限。"
            "先自行查证，授权内可逆的工具选择、技术判断和纠错自己决定，不询问用户。"
            "确实无法决定时用 Harness 的提问工具向 AGY 提问，一次一个问题，"
            "写明已尝试、建议、影响和候选项。不要代替用户授权。工具不可用时简报标为 BLOCKED。"
            "只向 AGY 回传，500 字内给结论、关键证据、失败及未执行项和待决策项，省略日志与运行标识。"
            f"\n目标\n{s['goal']}")


def fingerprint(task, q):
    return digest([task['fingerprint'], task['id'], q['questions']])


def restricted(q):
    return not q or bool(APPROVAL.search(encode(q))) or any(
        i.get('answered') or not i.get('id') for i in q.get('questions', []))


def validate_answers(q, answers):
    if restricted(q) or not isinstance(answers,list) or len(answers) != len(q['questions']):
        raise Refused('审批、旧问题或不完整回答，不能代答')
    indexed = {a['id']: a for a in answers}
    for item in q['questions']:
        a = indexed.get(item['id'])
        if not a or set(a) - {'id','choose','text'}:
            raise Refused('题目编号不匹配')
        choices = a.get('choose',[])
        text = a.get('text','')
        if (not isinstance(choices,list) or not isinstance(text,str) or len(text)>1200
                or bool(choices) == bool(text.strip()) or (text and not item.get('free_text'))
                or (len(choices)>1 and not item.get('multi_select'))
                or any(type(n) is not int or n not in [o['number'] for o in item['options']] for n in choices)
                or len(set(choices)) != len(choices)):
            raise Refused('须按原选项编号或允许的自由文本作答')


def question_brief(q):
    if restricted(q):
        return '需要在 Harness 确认，禁止代答或自动批准。'
    return short(' '.join(f"{i['id']} {i['question']} {i.get('detail','')} " +
        ' '.join(f"{opt['number']}.{opt['label']}" for opt in i['options']) for i in q['questions']))


def report(task, data, flags):
    info = summarize(data, investigate=task['mode']=='investigate')
    text = str(data.get('final_text') or '')
    if data.get('error'):
        flags.append('执行失败')
    if data.get('card'):
        flags.append('Harness 有待检查卡片')
    lines = text.splitlines()
    risky = [line for line in lines if DANGER.search(line)]
    if not text.strip() and data.get('state')=='completed':
        flags.append('缺少交付正文')
    if data.get('stopped_by_user') or data['state'] in ('cancelled','interrupted'):
        kind = 'cancelled'
    elif data['state'] != 'completed' or data.get('error'):
        kind = 'failed'
    elif flags or risky or info['next_action']=='decision':
        kind = 'blocked'
    else:
        kind = 'completed'
    if len(text)>450 and risky:
        text = '\n'.join(dict.fromkeys(risky + lines))
    budget = 150 if kind == 'completed' and task['mode']=='develop' else 500
    detail = text or str(data.get('error') or '') or data['state']
    return kind, short(' '.join(flags + [detail]), budget)
