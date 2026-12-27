import sys, os, asyncio
os.chdir('C:/Users/PC/Documents/GitHub/Phase3')
sys.path.insert(0, '.')

from pulsenet.unified_mcp.server import build_mcp, Settings
from mcp.server.fastmcp import FastMCP

async def test():
    cfg = Settings.from_env()
    mcp = build_mcp(cfg, None, None, None, None, image_cfg=None, tokens=None)
    tools = await mcp.list_tools()
    if isinstance(tools, list):
        tool_names = [t.get('name', '') if isinstance(t, dict) else str(t)[:50] for t in tools[:30]]
        print(f'Total tools: {len(tools)}')
        print(f'First 30 tool names: {tool_names}')
        
        new_tools = ['triplex_focused_response', 'triplex_self_correction']
        for nt in new_tools:
            found = any(nt in name for name in tool_names)
            print(f'  {nt}: {"FOUND" if found else "NOT FOUND"}')
    else:
        print(f'Unexpected tools type: {type(tools)}')

asyncio.run(test())
PYEOF