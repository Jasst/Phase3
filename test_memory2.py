import sys
import asyncio
import os
sys.path.insert(0, '.')

# Set required environment variables
os.environ['PULSENET_MCP_TOKEN'] = 'XoOkZKR3NBc0R9zP0p66e0HrQlPAek6UgZ3ok84p-2Q'
os.environ['PULSENET_MEMORY'] = 'mcp'
os.environ['PULSENET_MCP_URL'] = 'http://127.0.0.1:8010/mcp'

from pulsenet.unified_mcp.server import build_mcp, Settings
from mcp.server.fastmcp import FastMCP

async def test_memory():
    cfg = Settings.from_env()
    mcp = build_mcp(cfg, None, None, None, None, image_cfg=None, tokens=None)
    
    # Test 1: Ingest text
    print("=== Test 1: triplex_ingest ===")
    result = await mcp.call_tool("triplex_ingest", {
        "text": "Вместо использования Firebase мы решили использовать PostgreSQL с расширением pgvector для векторного поиска. Это дало нам более гибкую фильтрацию и лучшую производительность при работе с векторными эмбеддингами.",
        "role": "user"
    })
    print(f"Result type: {type(result)}")
    if isinstance(result, tuple) and len(result) >= 2:
        r_dict = result[1].get("result", {}) if isinstance(result[1], dict) else {}
        print(f"Result dict: {r_dict}")
        doc_id = r_dict.get("doc_id", "")
        print(f"doc_id: {doc_id}")
    elif isinstance(result, dict):
        doc_id = result.get("doc_id", "")
        print(f"doc_id: {doc_id}")
    else:
        doc_id = ""
        print(f"Could not extract doc_id")
    
    # Test 2: Assert fact with source
    print("\n=== Test 2: triplex_assert с источником ===")
    if doc_id:
        result2 = await mcp.call_tool("triplex_assert", {
            "s": "система базы данных",
            "r": "выбрана",
            "o": "PostgreSQL",
            "doc_id": doc_id,
            "span": [10, 50],  # примерный span
            "confidence": 0.9
        })
        print(f"Assert result type: {type(result2)}")
        if isinstance(result2, tuple) and len(result2) >= 2:
            r2_dict = result2[1].get("result", {}) if isinstance(result2[1], dict) else {}
            print(f"Assert result dict: {r2_dict}")
            if r2_dict.get("status") == "ok":
                print("✓ FACT SUCCESSFULLY RECORDED IN MEMORY!")
            else:
                print(f"✗ Fact status: {r2_dict.get('status')}")
        elif isinstance(result2, dict):
            print(f"Assert result dict: {result2}")
    else:
        print("Skipping assert - no doc_id")
    
    # Test 3: Check facts
    print("\n=== Test 3: triplex_facts ===")
    result3 = await mcp.call_tool("triplex_facts", {"limit": 10})
    print(f"Facts count type: {type(result3)}")
    if isinstance(result3, tuple) and len(result3) >= 2:
        r3_dict = result3[1].get("result", {}) if isinstance(result3[1], dict) else {}
        print(f"Facts dict: {r3_dict}")
        count = r3_dict.get("count", 0) if r3_dict else 0
        print(f"Facts count: {count}")
        facts = r3_dict.get("facts", []) if r3_dict else []
        for i, f in enumerate(facts[:3]):
            print(f"  {i+1}. {f.get('fact_id')}: {f.get('text', '')[:80]} ... conf={f.get('confidence')}")
    elif isinstance(result3, dict):
        print(f"Facts dict: {result3}")
        print(f"Facts count: {result3.get('count', 0)}")
    
    # Test 4: Think
    print("\n=== Test 4: triplex_think ===")
    result4 = await mcp.call_tool("triplex_think", {
        "query": "Какие есть альтернативы PostgreSQL для вектора?",
        "goal": "найти сравнение баз данных для векторного поиска",
        "steps": 3
    })
    print(f"Think result type: {type(result4)}")
    if isinstance(result4, tuple) and len(result4) >= 2:
        r4_dict = result4[1].get("result", {}) if isinstance(result4[1], dict) else {}
        print(f"Think dict: {r4_dict}")
        thought = r4_dict.get("thought", {})
        print(f"Thought status: {thought.get('status')}")
        print(f"Thought ID: {thought.get('thought_id')}")
        print(f"Path length: {len(thought.get('path', []))}")
        print(f"Activation count: {len(thought.get('activation', {}))}")
    elif isinstance(result4, dict):
        thought = result4.get("thought", {})
        print(f"Thought status: {thought.get('status')}")
        print(f"Thought ID: {thought.get('thought_id')}")
    
    # Test 5: Self-correction
    print("\n=== Test 5: triplex_self_correction ===")
    thought_id = ""
    if isinstance(result4, tuple) and len(result4) >= 2:
        r4_dict = result4[1].get("result", {}) if isinstance(result4[1], dict) else {}
        thought_id = r4_dict.get("thought", {}).get("thought_id", "")
    elif isinstance(result4, dict):
        thought_id = result4.get("thought", {}).get("thought_id", "")
    
    if thought_id:
        result5 = await mcp.call_tool("triplex_self_correction", {
            "thought_id": thought_id,
            "query": "альтернативы postgresql",
            "goal": "сравнение баз данных"
        })
        print(f"Self-correction result type: {type(result5)}")
        if isinstance(result5, tuple) and len(result5) >= 2:
            r5_dict = result5[1].get("result", {}) if isinstance(result5[1], dict) else {}
            print(f"Self-correction dict: {r5_dict}")
            status = r5_dict.get("status", "unknown")
            print(f"  Status: {status}")
            if status == "corrected":
                print(f"  Issues found: {r5_dict.get('issues_found')}")
                print(f"  New thought: {r5_dict.get('new_thought_id')}")
            elif status == "ok":
                print("  ✓ Thought is consistent, no correction needed")
        elif isinstance(result5, dict):
            print(f"Self-correction dict: {result5}")
    else:
        print("No thought_id from test 4, skipping self-correction")
    
    # Test 6: Focused response
    print("\n=== Test 6: triplex_focused_response ===")
    result6 = await mcp.call_tool("triplex_focused_response", {
        "query": "optimize vector search",
        "goal": "find best approaches",
        "compression_ratio": 0.3
    })
    print(f"Focused result type: {type(result6)}")
    if isinstance(result6, tuple) and len(result6) >= 2:
        r6_dict = result6[1].get("result", {}) if isinstance(result6[1], dict) else {}
        print(f"Focused dict: {r6_dict}")
        print(f"  Focused result status: {r6_dict.get('status')}")
        print(f"  Focused text length: {len(r6_dict.get('focused_text', ''))}")
        print(f"  Compression meta: {r6_dict.get('compression_meta')}")
    elif isinstance(result6, dict):
        print(f"Focused dict: {result6}")
        print(f"  Focused result status: {result6.get('status')}")
    
    # Test 7: Brief with reflections
    print("\n=== Test 7: triplex_brief с reflections ===")
    result7 = await mcp.call_tool("triplex_brief", {
        "task": "optimize vector search",
        "goal": "find best approaches",
        "include_reflections": True
    })
    print(f"Brief result type: {type(result7)}")
    if isinstance(result7, tuple) and len(result7) >= 2:
        r7_dict = result7[1].get("result", {}) if isinstance(result7[1], dict) else {}
        print(f"Brief dict: {r7_dict}")
        print(f"  Brief result status: {r7_dict.get('status')}")
        print(f"  Has reflections: {r7_dict.get('reflections')}")
        print(f"  Path weight: {r7_dict.get('path_weight')}")
    elif isinstance(result7, dict):
        print(f"Brief dict: {result7}")
        print(f"  Has reflections: {result7.get('reflections')}")
        print(f"  Path weight: {result7.get('path_weight')}")
    
    print("\n\n=== All tests completed ===")

if __name__ == '__main__':
    asyncio.run(test_memory())
PYEOF