"""Synthetic AGY user submissions matching the local PreInvocation probe."""
from datetime import datetime, timezone
import json


def turn(root,owner,text,index=0,*,slash=True,source='USER_EXPLICIT',created=None,desktop=None,goal=False):
    directory = root/('antigravity' if desktop else 'antigravity-cli')/'brain'/owner
    path = directory/'.system_generated/logs/transcript_full.jsonl'
    path.parent.mkdir(parents=True,exist_ok=True)
    command = text.split()[1 if goal and text.startswith('/goal ') else 0]
    marker = '/goal is a [Slash Command]:\nThe user has marked this task with /goal, indicating a long task.\n'
    content = f'<USER_REQUEST>\n{text}\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\n'
    if goal and text.startswith('/goal '):
        content += marker
    if slash and desktop:
        content += (f'{command} is a [Slash Command]:\n<SKILL>The user requested you read and use the '
                    f'"{command[1:]}" skill. The path to the skill file is:\n{desktop}</SKILL>\n')
    elif slash:
        content += (f'{command} is a [Slash Command]:\n<SKILL>The user has explicitly invoked the '
                    f'({command[1:]}) skill. Test</SKILL>\n')
    if goal and not text.startswith('/goal '):
        content += marker
    step = dict(step_index=index,source=source,type='USER_INPUT',status='DONE',
                created_at=created or datetime.now(timezone.utc).isoformat(),
                content=content+'</ADDITIONAL_METADATA>')
    with path.open('a',encoding='utf8') as f:
        print(json.dumps(step),file=f)
    return dict(conversationId=owner,rootConversationId=owner,hookEventName='PreInvocation',
                initialNumSteps=index+1,invocationNum=0,lastUserInput=text,
                transcriptPath=str(path),artifactDirectoryPath=str(directory))


def checkpoint(root,owner,index,*,desktop=False,created=None):
    directory = root/('antigravity' if desktop else 'antigravity-cli')/'brain'/owner
    path = directory/'.system_generated/logs/transcript_full.jsonl'
    path.parent.mkdir(parents=True,exist_ok=True)
    step = dict(step_index=index,source='SYSTEM',type='CHECKPOINT',status='DONE',
                created_at=created or datetime.now(timezone.utc).isoformat(),
                content='# Resuming from a compaction\nSummary.')
    with path.open('a',encoding='utf8') as f:
        print(json.dumps(step),file=f)


def filler(root,owner,index,size,*,desktop=False):
    directory = root/('antigravity' if desktop else 'antigravity-cli')/'brain'/owner
    path = directory/'.system_generated/logs/transcript_full.jsonl'
    path.parent.mkdir(parents=True,exist_ok=True)
    step = dict(step_index=index,source='MODEL',type='GENERIC',status='DONE',
                created_at=datetime.now(timezone.utc).isoformat(),
                content='x'*size)
    with path.open('a',encoding='utf8') as f:
        print(json.dumps(step),file=f)


def tool(payload,name,args,wrapped=False):
    if wrapped:
        args = dict(Arguments=args,ServerName='codex' if name.startswith('codex') else 'cop',ToolName=name)
        name = 'call_mcp_tool'
    return dict(payload,hookEventName='PreToolUse',toolCall=dict(name=name,args=args))
