import sys
sys.path.insert(0, '.')

import asyncio
from pulsenet.unified_mcp.server import build_mcp, Settings
from mcp.server.fastmcp import FastMCP

async def main():
    cfg = Settings.from_env()
    mcp = build_mcp(cfg, None, None, None, None, image_cfg=None, tokens=None)
    tools = await mcp.list_tools()
    
    if isinstance(tools, list):
        tool_names = [t.get('name', '') for t in tools if isinstance(t, dict)]
        print(f'Total tools: {len(tool_names)}')
        
        expected = [
            'triplex_ingest', 'triplex_search', 'triplex_brief', 'triplex_think',
            'triplex_feedback', 'triplex_query', 'triplex_assert', 'triplex_supersede',
            'triplex_facts', 'triplex_associations', 'triplex_link', 'triplex_retract',
            'triplex_confirm', 'triplex_define_relation', 'triplex_stats', 'triplex_check',
            'triplex_health', 'triplex_consolidate', 'triplex_distill',
            'mcp_issue_token', 'mcp_rotate_token', 'mcp_revoke_token', 'mcp_list_tokens',
            'identity_propose', 'identity_commit', 'identity_chain',
            'core_get', 'core_propose',
            'triplex_focused_response',
            'triplex_self_correction',
        ]
        
        print('\nChecking all tools:')
        all_present = True
        for tool in expected:
            found = tool in tool_names
            status = 'OK' if found else 'MISSING'
            if not found:
                all_present = False
            print(f'  [{status}] {tool}')
        
        print(f'\nAll tools present: {all_present}')
        
        # Show which new tools were added
        new_tools = [t for t in tool_names if t in ['triplex_focused_response', 'triplex_self_correction']]
        print(f'\nNew tools: {new_tools}')
        
        # List all tool names
        print(f'\nAll {len(tool_names)} tool names:')
        for i, name in enumerate(tool_names, 1):
            print(f'  {i:3d}. {name}')
    else:
        print(f'Unexpected tools type: {type(tools)}')
        print(tools)

if __name__ == '__main__':
    asyncio.run(main())