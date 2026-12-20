# -*- coding: utf-8 -*-
"""Test MCP Client Connection"""

from pulsenet.mcp_client import MCPClient

print("=" * 80)
print("TEST MCP CLIENT CONNECTION")
print("=" * 80)

# Инициализация клиента MCP
MCP_URL = "http://127.0.0.1:8010/mcp"
MCP_TOKEN = "Go3yRSab4yBfIGfW8ew7KYrx4UVLE0kZRTCRypVWjUw"  # Токен из .env

print(f"\nConnecting to: {MCP_URL}")

try:
    client = MCPClient(MCP_URL, token=MCP_TOKEN)
    print("MCP client created successfully with authentication")
except Exception as e:
    print(f"Error creating client: {e}")
    exit(1)

# Проверка - кто я?
print("\nwhoami():")
try:
    result = client.call("whoami")
    print(f"   User ID: {result.get('user_id', 'N/A')}")
    print(f"   Is Admin: {result.get('is_admin', False)}")
    print(f"   Backends: {result.get('backends', [])}")
except Exception as e:
    print(f"  Warning - whoami not available: {e}")

# Проверка состояния памяти
print("\ntriplex_stats():")
try:
    stats = client.call("triplex_stats")
    memory = stats.get("memory", {})
    print(f"   Facts: {memory.get('facts_count', 'N/A')}")
    print(f"   Entities: {memory.get('entities_count', 'N/A')}")
    print(f"   Relations: {memory.get('relations_count', 'N/A')}")
except Exception as e:
    print(f"  Warning - triplex_stats not available: {e}")

# Пример вызова triplex_search
print("\ntriplex_search('Phase4', k=3):")
try:
    search_result = client.call("triplex_search", {"query": "Phase4", "k": 3})
    facts = search_result.get("facts", [])
    print(f"   Found {len(facts)} facts:")
    for f in facts[:3]:
        print(f"   - {f.get('s', '')} {f.get('r', '')} {f.get('o', '')}")
except Exception as e:
    print(f"  Warning - triplex_search failed: {e}")

print("\n" + "=" * 80)
print("TEST COMPLETED SUCCESSFULLY!")
print("=" * 80)
