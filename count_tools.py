from pulsenet.tools import SPECS, MEMORY_TOOLS, MEMORY_THINK_TOOLS, WEB_TOOLS, IMAGE_TOOL, SKILL_TOOLS, NOTE_TOOLS, FILE_TOOLS, ATTACH_TOOLS, PLAN_TOOL, SUBAGENT_TOOL, SHELL_TOOL, RESULT_TOOL

print('=== LOCAL TOOLS COUNT ===')
print(f'SPECS keys: {len(SPECS)}')
print(f'MEMORY_TOOLS: {MEMORY_TOOLS}')
print(f'MEMORY_THINK_TOOLS: {MEMORY_THINK_TOOLS}')
print(f'WEB_TOOLS: {WEB_TOOLS}')
print(f'IMAGE_TOOL: {IMAGE_TOOL}')
print(f'SKILL_TOOLS: {SKILL_TOOLS}')
print(f'NOTE_TOOLS: {NOTE_TOOLS}')
print(f'FILE_TOOLS: {FILE_TOOLS}')
print(f'ATTACH_TOOLS: {ATTACH_TOOLS}')
print(f'PLAN_TOOL: {PLAN_TOOL}')
print(f'SUBAGENT_TOOL: {SUBAGENT_TOOL}')
print(f'SHELL_TOOL: {SHELL_TOOL}')
print(f'RESULT_TOOL: {RESULT_TOOL}')

# Count SPECS keys
spec_names = list(SPECS.keys())
print(f'\nSPECS names: {spec_names}')
print(f'Total SPECS: {len(spec_names)}')

# Count tool categories
local_tool_counts = {
    'memory': len(MEMORY_TOOLS),
    'memory_think': len(MEMORY_THINK_TOOLS),
    'web': len(WEB_TOOLS),
    'skills': len(SKILL_TOOLS),
    'notes': len(NOTE_TOOLS),
    'files': len(FILE_TOOLS),
    'attach': len(ATTACH_TOOLS),
    'plan': 1 if PLAN_TOOL else 0,
    'subagent': 1 if SUBAGENT_TOOL else 0,
    'shell': 1 if SHELL_TOOL else 0,
    'result': 1 if RESULT_TOOL else 0,
    'image': 1 if IMAGE_TOOL else 0,
}
print(f'\n=== TOOL CATEGORY COUNTS ===')
for cat, count in local_tool_counts.items():
    print(f'{cat}: {count}')
total_local = sum(local_tool_counts.values())
print(f'Total local tools (from SPECS): {len(spec_names)}')

# MCP tools that are triplex*
triplex_names = [n for n in spec_names if n.startswith('triplex_')]
print(f'\nTriplex tools: {triplex_names}')
print(f'Triplex count: {len(triplex_names)}')

# Web tools
web_tools = [n for n in spec_names if n in WEB_TOOLS]
print(f'Web tools: {web_tools}')

# All spec names sorted
print(f'\nAll SPECS sorted: {sorted(spec_names)}')
