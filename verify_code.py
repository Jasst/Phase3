import sys
import ast
import os
import importlib

sys.path.insert(0, '.')

# Verify memory.py syntax
print("=== Code Verification ===")
with open('pulsenet/triplex/memory.py', 'r', encoding='utf-8') as f:
    ast.parse(f.read())
print("memory.py syntax OK")

with open('pulsenet/unified_mcp/server.py', 'r', encoding='utf-8') as f:
    ast.parse(f.read())
print("server.py syntax OK")

# Check that new functions exist in memory
mem_module = importlib.import_module('pulsenet.triplex.memory')
td = hasattr(mem_module.TriplexMemory, 'think_with_focus')
sd = hasattr(mem_module.TriplexMemory, '_self_correction_cycle')
cd = hasattr(mem_module.TriplexMemory, '_compress_path_with_weights')
print(f"think_with_focus: {td}")
print(f"_self_correction_cycle: {sd}")
print(f"_compress_path_with_weights: {cd}")

# Check new tools via list_tools
from pulsenet.unified_mcp.server import build_mcp, Settings
import asyncio

async def check_tools():
    cfg = Settings.from_env()
    mcp = build_mcp(cfg, None, None, None, None, image_cfg=None, tokens=None)
    tools = await mcp.list_tools()
    if isinstance(tools, list):
        tool_names = [t.get('name', '') for t in tools if isinstance(t, dict)]
        new = ['triplex_focused_response', 'triplex_self_correction']
        for n in new:
            fn = any(n in name for name in tool_names)
            print(f"{n}: {'REGISTERED' if fn else 'NOT FOUND'}")
        print(f"Total: {len(tool_names)} tools")

asyncio.run(check_tools())

print("\nDone")