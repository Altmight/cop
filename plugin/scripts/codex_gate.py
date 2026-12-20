"""AGY-only entry point for the installed Codex MCP, leaving standalone Codex alone."""
from contextlib import closing
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parent))
import modes
from store import Store, Refused


def guard(server):
    handle = server.handle_message
    for tool in server.TOOLS:
        if tool['name'] in modes.CODEX:
            tool['inputSchema']['properties']['ticket'] = {
                'type':'string','description':'仅由 AGY 钩子注入，调用者省略'}

    def checked(client,message):
        params = message.get('params',{})
        name = params.get('name')
        if message.get('method')=='tools/call' and name in modes.CODEX:
            try:
                args = params['arguments']
                s = Store()
                with closing(s.db):
                    owner,grant = modes.consume(s,name,args,params.get('_meta',{}))
                    if name=='codex_start_task' and args.get('parent_conversation_id')!=owner:
                        raise Refused('派单会话不一致')
                    s.authorize(owner,'codex',grant)
            except Exception:
                return {'isError':True,'content':[{'type':'text','text':'COP 未核实本轮三方授权，未派发。'}]}
        return handle(client,message)

    server.handle_message = checked


if __name__=='__main__':
    entry = Path(sys.argv.pop(1)).resolve()
    sys.path.insert(0,str(entry.parent))
    import run_server
    guard(run_server)
    sys.exit(run_server.main())
